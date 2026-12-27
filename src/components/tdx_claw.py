"""本地通达信 (TDX) 二进制数据解析 —— 备用数据路径。

背景
----
系统主数据源为 TDX MCP 云服务（src/data/tdx_client.py，HTTP）。
本模块提供本地通达信 vipdoc 二进制文件（.day / .lc1 / .lc5）的备用读取能力，
用于云服务配额耗尽或断网时降级。

vipdoc 目录结构（通达信标准安装布局）
------------------------------------
    <root>/vipdoc/sh/lday/sh600000.day      日线
    <root>/vipdoc/sz/lday/sz000001.day      日线
    <root>/vipdoc/sh/fzline/sh600000.lc1    1分钟线
    <root>/vipdoc/sz/fzline/sz000001.lc1    1分钟线
    <root>/vipdoc/sh/minline/sh600000.lc5   5分钟线
    <root>/vipdoc/sz/minline/sz000001.lc5   5分钟线

.day 格式（32 字节/记录，小端，struct "<IIIIIfII"）
---------------------------------------------------
    偏移   字段      类型   说明
    0      date      u4     YYYYMMDD
    4      open      u4     价格（单位：分，即 ×100）
    8      high      u4     同上
    12     low       u4     同上
    16     close     u4     同上
    20     amount    f4     成交额（元，float32）
    24     volume    u4     成交量（惯例为股；若与云端数据恒差约100倍则为手，用时×100）
    28     reserved  u4     保留

    格式依据：公开偏移表（日期位于偏移 0-3）与字段口径（价格 uint32、单位分）
    交叉印证，且与通达信行情协议的 K 线 struct 一致。
    本模块对解析结果做运行时合理性校验（日期范围 / 价格非负 / OHLC 自洽），
    违例按 strict 参数处理：strict=True 抛 TdxFormatError；False 记 WARNING 继续。

.lc1 / .lc5 格式（32 字节/记录，小端）—— 未经实测校验！
-------------------------------------------------------
    !! 警告：以下字段布局为社区流传口径，本机无通达信安装，未对真实文件校验。!!
    偏移   字段        类型   假定口径
    0      time        u2     时间（编码运行时试判，见 _decode_lc_time）
    2      open        u2     价格 ×1000
    4      high        u2     同上
    6      low         u2     同上
    8      close       u2     同上
    10     amount_lo   u2     成交额低16位
    12     volume      u2     成交量（手）
    14     reserved    u2     保留
    16     amount_hi   u4     成交额高位（与 amount_lo 组合）
    20     date        u2     日期（编码运行时试判，见 _decode_lc_date）
    22-31  reserved

    防御策略：解析后强制校验（时间落在 A 股交易时段、日期合理、OHLC 自洽、
    价格为正）。校验失败时 strict=True 抛 TdxFormatError 并附首条记录原始字节，
    便于人工校准；可用 dump_records() 导出前 N 条记录做标定。
    注意：u2 价格 ×1000 对股价 > 65.53 元的标的会溢出，校验会捕获异常值。
"""
import datetime as _dt
import logging
import os
import struct

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 常量
DAY_RECORD_SIZE = 32
DAY_STRUCT = struct.Struct("<IIIIIfII")  # date,open,high,low,close,amount,volume,reserved
DEFAULT_PRICE_SCALE = 100.0              # .day 价格单位：分

LC_RECORD_SIZE = 32
LC_STRUCT = struct.Struct("<HHHHHHHHIH")  # 前 22 字节有效，22-31 保留
LC_PRICE_SCALE = 1000.0                  # lc 假定价格倍率

# A 股时段宽容窗口（分钟）：09:15 ~ 15:05
_LC_SESSION_MIN, _LC_SESSION_MAX = 9 * 60 + 15, 15 * 60 + 5

# 候选通达信安装目录（自动探测顺序）
_CANDIDATE_ROOTS = (
    r"C:\new_tdx", r"D:\new_tdx", r"G:\new_tdx",
    r"C:\zd_zsone", r"D:\zd_zsone", r"G:\zd_zsone",
)

_KIND_SUBDIR = {"day": "lday", "lc1": "fzline", "lc5": "minline"}


class TdxFormatError(ValueError):
    """二进制格式校验失败（布局不符 / 数据不自洽）"""


class TdxDataNotFoundError(FileNotFoundError):
    """未找到通达信安装目录或对应数据文件"""


# ---------------------------------------------------------------- 路径解析
def infer_market(code: str):
    """'sh600000'→'sh'；裸代码按首位推断（5/6/9→sh，0/1/2/3→sz，4/8→bj）。"""
    c = str(code).strip().lower()
    if c[:2] in ("sh", "sz", "bj") and c[2:3].isdigit():
        return c[:2]
    digits = "".join(ch for ch in c if ch.isdigit())
    if not digits:
        return None
    p = digits[0]
    if p in "569":
        return "sh"
    if p in "0123":
        return "sz"
    if p in "48":
        return "bj"
    return None


def find_tdx_root(explicit=None):
    """定位通达信安装根目录：显式参数 > 环境变量 TDX_ROOT > 候选目录探测。"""
    for cand in (explicit, os.environ.get("TDX_ROOT")):
        if cand and os.path.isdir(os.path.join(cand, "vipdoc")):
            return cand
    for cand in _CANDIDATE_ROOTS:
        if os.path.isdir(os.path.join(cand, "vipdoc")):
            return cand
    return None


def resolve_data_path(code: str, kind: str = "day", root: str = None):
    """解析数据文件绝对路径；文件不存在返回 None（不抛异常）。"""
    if kind not in _KIND_SUBDIR:
        raise ValueError(f"未知数据类型 {kind!r}（支持 day/lc1/lc5）")
    market = infer_market(code)
    if market is None:
        raise ValueError(f"无法识别市场前缀：{code!r}")
    r = root or find_tdx_root()
    if r is None:
        raise TdxDataNotFoundError(
            "未找到通达信安装目录（vipdoc）。请传入 root 参数或设置环境变量 TDX_ROOT")
    if market == "bj":
        raise TdxDataNotFoundError("北交所标的无本地 vipdoc 数据，请走云端通道")
    # 去掉市场前缀取裸代码
    low = str(code).strip().lower()
    plain = low[2:] if low[:2] in ("sh", "sz", "bj") else low
    path = os.path.join(r, "vipdoc", market, _KIND_SUBDIR[kind], f"{market}{plain}.{kind}")
    return path if os.path.exists(path) else None


# ---------------------------------------------------------------- .day 解析
def parse_day_file(path: str, price_scale: float = DEFAULT_PRICE_SCALE,
                   strict: bool = True, max_records: int = None) -> pd.DataFrame:
    """解析 .day 日线文件 → DataFrame。

    列契约与 tdx_client.TDXClient.kline() 一致：
    DatetimeIndex(date) + open/high/low/close/volume/amount，可直接互为备用。

    Args:
        path:        .day 文件路径
        price_scale: 价格倍率（默认 100，即存储值/100 = 元）
        strict:      校验失败是否抛 TdxFormatError（False 则 WARNING 后跳过违例记录）
        max_records: 仅解析最近 N 条（文件按时间升序，取尾部）；None=全部
    """
    size = os.path.getsize(path)
    if size == 0:
        logger.warning("空文件：%s", path)
        return _empty_day_frame()

    n = size // DAY_RECORD_SIZE
    if size % DAY_RECORD_SIZE:
        logger.warning("%s 文件大小 %d 非 32 的整数倍，尾部 %d 字节按截断处理",
                       path, size, size % DAY_RECORD_SIZE)
    if max_records is not None and n > max_records:
        n = max_records

    offset0 = (size // DAY_RECORD_SIZE - n) * DAY_RECORD_SIZE  # 取尾部 N 条
    with open(path, "rb") as f:
        f.seek(offset0)
        blob = f.read(n * DAY_RECORD_SIZE)

    rows, violations = [], []
    for i in range(n):
        date_raw, o, h, l, c, amount, vol, _res = DAY_STRUCT.unpack_from(blob, i * DAY_RECORD_SIZE)
        po, ph, pl, pc = o / price_scale, h / price_scale, l / price_scale, c / price_scale
        if not (19900101 <= date_raw <= 21001231):
            violations.append((i, f"日期异常 {date_raw}"))
            continue
        if po <= 0 or ph <= 0 or pl <= 0 or pc <= 0:
            violations.append((i, f"非正价格 o={po} h={ph} l={pl} c={pc}"))
            continue
        if ph < max(po, pc) or pl > min(po, pc):
            violations.append((i, f"OHLC 不自洽 o={po} h={ph} l={pl} c={pc}"))
            continue
        rows.append({
            "date": date_raw, "open": po, "high": ph, "low": pl, "close": pc,
            "volume": float(vol), "amount": float(amount),
        })

    if violations:
        sample = "；".join(f"#{i}:{msg}" for i, msg in violations[:5])
        msg = f"{path}: {len(violations)} 条记录未通过校验（前5条：{sample}）"
        if strict:
            raise TdxFormatError(msg)
        logger.warning("%s（strict=False，已跳过违例记录）", msg)

    df = pd.DataFrame(rows)
    if df.empty:
        return _empty_day_frame()
    df["date"] = pd.to_datetime(df["date"].astype(str), format="%Y%m%d", errors="coerce")
    df = df.dropna(subset=["date"])
    return df.set_index("date").sort_index()[["open", "high", "low", "close", "volume", "amount"]]


def _empty_day_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex([], name="date")
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in
                         ("open", "high", "low", "close", "volume", "amount")}, index=idx)


# ---------------------------------------------------------------- .lc1 / .lc5 解析
def _decode_lc_date(d: int):
    """试判通达信分钟线日期编码。返回 datetime.date 或 None。"""
    if d == 0:
        return None
    for base in (2004, 2007):
        y = d // 2048 + base
        rest = d % 2048
        for m, dd in ((rest // 100, rest % 100), (rest // 32, rest % 32)):
            if 1990 <= y <= 2100 and 1 <= m <= 12 and 1 <= dd <= 31:
                try:
                    return _dt.date(y, m, dd)
                except ValueError:
                    continue
    return None


def _decode_lc_time(t: int):
    """试判通达信分钟线时间编码。返回 (hour, minute) 或 None。"""
    if t == 0:
        return None
    candidates = []
    h, m = divmod(t, 60)                      # 口径1：h*60+m
    if m < 60:
        candidates.append((h, m))
    h2, m2 = t >> 11, t & 0x7FF               # 口径2：h<<11 | m
    if m2 < 60:
        candidates.append((h2, m2))
    h3, m3 = divmod(t, 100)                   # 口径3：h*100+m
    if m3 < 60:
        candidates.append((h3, m3))
    for h_c, m_c in candidates:               # 优先取落在 A 股时段的口径
        if h_c <= 24 and _LC_SESSION_MIN <= h_c * 60 + m_c <= _LC_SESSION_MAX:
            return (h_c, m_c)
    return candidates[0] if candidates else None


def parse_lc_file(path: str, kind: str = "lc1", strict: bool = True,
                  max_records: int = None) -> pd.DataFrame:
    """解析 .lc1（1分钟）/ .lc5（5分钟）文件 → DataFrame。

    !! 字段布局未经真实通达信文件校验（见模块 docstring）。!!
    校验失败时 strict=True 抛 TdxFormatError（附首条原始字节），
    strict=False 则 WARNING 并跳过违例记录。

    返回：DatetimeIndex(datetime) + open/high/low/close/volume/amount
    """
    if kind not in ("lc1", "lc5"):
        raise ValueError(f"kind 仅支持 lc1/lc5，收到 {kind!r}")
    size = os.path.getsize(path)
    if size == 0:
        logger.warning("空文件：%s", path)
        return _empty_lc_frame()

    n = size // LC_RECORD_SIZE
    if size % LC_RECORD_SIZE:
        logger.warning("%s 文件大小 %d 非 32 的整数倍，尾部 %d 字节按截断处理",
                       path, size, size % LC_RECORD_SIZE)
    if max_records is not None and n > max_records:
        n = max_records

    offset0 = (size // LC_RECORD_SIZE - n) * LC_RECORD_SIZE
    with open(path, "rb") as f:
        f.seek(offset0)
        blob = f.read(n * LC_RECORD_SIZE)

    rows, violations = [], []
    first_raw = blob[:LC_RECORD_SIZE].hex()
    for i in range(n):
        t, o, h, l, c, alo, vol, _res, ahi, d = LC_STRUCT.unpack_from(blob, i * LC_RECORD_SIZE)
        amount = float((ahi << 16) | alo)
        dt = _decode_lc_date(d)
        tm = _decode_lc_time(t)
        po, ph, pl, pc = o / LC_PRICE_SCALE, h / LC_PRICE_SCALE, l / LC_PRICE_SCALE, c / LC_PRICE_SCALE

        if dt is None:
            violations.append((i, f"日期解码失败 raw={d}"))
            continue
        if tm is None or not (_LC_SESSION_MIN <= tm[0] * 60 + tm[1] <= _LC_SESSION_MAX):
            violations.append((i, f"时间超出交易时段 raw={t}"))
            continue
        if po <= 0 or ph <= 0 or pl <= 0 or pc <= 0:
            violations.append((i, f"非正价格 o={po} h={ph} l={pl} c={pc}"))
            continue
        if ph < max(po, pc) or pl > min(po, pc):
            violations.append((i, f"OHLC 不自洽 o={po} h={ph} l={pl} c={pc}"))
            continue
        rows.append({
            "datetime": _dt.datetime(dt.year, dt.month, dt.day, tm[0], tm[1]),
            "open": po, "high": ph, "low": pl, "close": pc,
            "volume": float(vol), "amount": amount,
        })

    if violations:
        sample = "；".join(f"#{i}:{msg}" for i, msg in violations[:5])
        msg = (f"{path}: {len(violations)} 条记录未通过校验（前5条：{sample}）。"
               f"首条记录原始字节(hex)：{first_raw}。"
               f"该布局未经实测校验，请用 dump_records() 标定后调整解析口径。")
        if strict:
            raise TdxFormatError(msg)
        logger.warning("%s（strict=False，已跳过违例记录）", msg)

    df = pd.DataFrame(rows)
    if df.empty:
        return _empty_lc_frame()
    df = df.set_index("datetime").sort_index()
    return df[["open", "high", "low", "close", "volume", "amount"]]


def _empty_lc_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex([], name="datetime")
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in
                         ("open", "high", "low", "close", "volume", "amount")}, index=idx)


def dump_records(path: str, n: int = 3) -> str:
    """导出前 n 条记录的 hex（标定 lc 布局用）。"""
    with open(path, "rb") as f:
        blob = f.read(n * LC_RECORD_SIZE)
    lines = []
    for i in range(len(blob) // LC_RECORD_SIZE):
        chunk = blob[i * LC_RECORD_SIZE:(i + 1) * LC_RECORD_SIZE]
        lines.append(f"#{i}: {chunk.hex()}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 统一入口
def read_daily(code: str, root: str = None, **kw) -> pd.DataFrame:
    """读取日线（首选入口）。列契约与 TDXClient.kline() 一致，可互为备用。"""
    path = resolve_data_path(code, "day", root)
    if path is None:
        raise TdxDataNotFoundError(f"未找到 {code} 的日线文件（kind=day）")
    return parse_day_file(path, **kw)


def read_minute(code: str, kind: str = "lc1", root: str = None, **kw) -> pd.DataFrame:
    """读取分钟线（lc1=1分钟 / lc5=5分钟）。"""
    path = resolve_data_path(code, kind, root)
    if path is None:
        raise TdxDataNotFoundError(f"未找到 {code} 的 {kind} 文件")
    return parse_lc_file(path, kind=kind, **kw)


class TdxClaw:
    """兼容旧接口的门面类（旧版为占位实现且存在语法错误，已重写）。"""

    def __init__(self, tdx_path: str = None):
        self.root = find_tdx_root(tdx_path)
        if self.root is None:
            logger.warning("TdxClaw: 未探测到通达信安装目录，调用时将按需报错")

    def parse_day_file(self, stock_code: str, **kw) -> pd.DataFrame:
        return read_daily(stock_code, root=self.root, **kw)

    def parse_lc1_file(self, stock_code: str, **kw) -> pd.DataFrame:
        return read_minute(stock_code, kind="lc1", root=self.root, **kw)

    def parse_lc5_file(self, stock_code: str, **kw) -> pd.DataFrame:
        return read_minute(stock_code, kind="lc5", root=self.root, **kw)
