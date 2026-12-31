"""独立选股系统 · 核心引擎

定位：与主系统并行运行的「自己的选股系统」。
- 独立规则、独立打分、独立台账，不修改主系统任何文件/阈值/排序。
- 复用主系统的数据基建：本地 Tushare 日线面板、交易日历、股票基础表。
- 实时行情：腾讯批量行情（已验证 3193 只主板 27 批约 10 秒）。
- 每个交易日两个时点：09:27 竞价、14:30 尾盘，各出 3 只。

关键设计（全部有回测依据，见 config/rules_v1.json 的 research 段）：
1. 市场宽度闸门：弱市下两套规则期望均为负，必须收紧出手。
2. 只使用「当时可见」的字段：09:27 绝不能用当日涨跌幅/收盘位置打分。
3. 打分方向来自 2024-2026 全样本五分档诊断，不拍脑袋。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent           # finance-select/
PROJECT_ROOT = BASE_DIR.parent                       # G:\qlong-xzh
PANEL_DIR = PROJECT_ROOT / "var" / "factor_cache" / "raw"
BASIC_PATH = PROJECT_ROOT / "var" / "factor_cache" / "stock_basic.parquet"
CALENDAR_PATH = PROJECT_ROOT / "var" / "trading_calendar.json"
CONFIG_PATH = BASE_DIR / "config" / "rules_v1.json"
DATA_DIR = BASE_DIR / "data"
PICKS_DIR = DATA_DIR / "picks"
REPORT_DIR = BASE_DIR / "reports"
CACHE_DIR = DATA_DIR / "cache"

DISCLAIMER = (
    "免责声明：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断。"
)

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
TENCENT_URL = "https://qt.gtimg.cn/q={syms}"


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def load_config() -> Dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def compact_day(d: Optional[str] = None) -> str:
    return (d or datetime.now().strftime("%Y%m%d")).replace("-", "")[:8]


def load_calendar() -> Dict[str, int]:
    cal = _read_json(CALENDAR_PATH, {}) or {}
    out: Dict[str, int] = {}
    for year in cal.values():
        if isinstance(year, dict):
            out.update({str(k): int(v) for k, v in year.items()})
    return out


def is_trading_day(day: Optional[str] = None) -> Optional[bool]:
    """返回 None 表示日历未覆盖（不臆测）。"""
    day = compact_day(day)
    cal = load_calendar()
    if day in cal:
        return cal[day] == 1
    if not cal:
        return None
    if day < min(cal) or day > max(cal):
        return None
    return day in cal


def prev_trading_day(day: Optional[str] = None) -> Optional[str]:
    day = compact_day(day)
    cal = load_calendar()
    days = sorted(d for d, v in cal.items() if v == 1 and d < day)
    if days:
        return days[-1]
    files = sorted(p.stem for p in PANEL_DIR.glob("*.parquet"))
    earlier = [f for f in files if f < day]
    return earlier[-1] if earlier else None


def next_trading_day(day: Optional[str] = None) -> Optional[str]:
    """下一个交易日（用于 14:30 票在次日 10:00 结算）。日历未覆盖时返回 None。"""
    day = compact_day(day)
    cal = load_calendar()
    days = sorted(d for d, v in cal.items() if v == 1 and d > day)
    return days[0] if days else None


def load_basic() -> pd.DataFrame:
    b = pd.read_parquet(BASIC_PATH)[["ts_code", "name", "industry", "market"]].copy()
    b["symbol"] = b["ts_code"].str[:6]
    b["is_st"] = (b["name"].str.upper().str.contains("ST")
                  | b["name"].str.contains("退")).fillna(False)
    return b


# --------------------------------------------------------------------------
# 实时行情（腾讯）
# --------------------------------------------------------------------------
_FIELD_MAP = {
    "name": 1, "code": 2, "price": 3, "pre_close": 4, "open": 5, "vol": 6,
    "time": 30, "pct_chg": 32, "high": 33, "low": 34, "amount_wan": 37,
    "turnover_rate": 38, "pe_ttm": 39, "amplitude": 43, "float_mv_yi": 44,
    "total_mv_yi": 45, "pb": 46, "limit_up": 47, "vol_ratio": 49, "avg_price": 51,
}


def _symbol_of(ts_code: str) -> str:
    num, _, mkt = ts_code.partition(".")
    return ("sh" if mkt.upper() == "SH" else "sz") + num


def fetch_quotes(ts_codes: List[str], batch: int = 120, retries: int = 2) -> Dict[str, Dict[str, Any]]:
    """批量取实时行情，返回 {ts_code: {...}}；缺失的标的不出现在结果里。"""
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(ts_codes), batch):
        part = ts_codes[i:i + batch]
        syms = ",".join(_symbol_of(c) for c in part)
        text = ""
        for _ in range(retries + 1):
            try:
                r = httpx.get(TENCENT_URL.format(syms=syms),
                              headers={"User-Agent": _UA}, timeout=20)
                text = r.text
                if "v_" in text:
                    break
            except Exception:
                pass
            time.sleep(0.6)
        for line in text.strip().split("\n"):
            if "~" not in line:
                continue
            body = line.split('"')
            if len(body) < 2:
                continue
            f = body[1].split("~")
            if len(f) < 52 or not f[2]:
                continue
            code = f[2]
            suffix = "SH" if code.startswith(("6", "9")) else "SZ"
            rec: Dict[str, Any] = {}
            for key, idx in _FIELD_MAP.items():
                v = f[idx] if idx < len(f) else ""
                if key == "name":
                    rec[key] = v
                else:
                    try:
                        rec[key] = float(v) if v not in ("", "-") else None
                    except ValueError:
                        rec[key] = None
            out[f"{code}.{suffix}"] = rec
    return out


# --------------------------------------------------------------------------
# 历史特征
# --------------------------------------------------------------------------
def load_history(end_date: str, days: int = 60) -> pd.DataFrame:
    """取 end_date 及之前 days 个交易日的面板（含派生特征）。"""
    files = sorted(p for p in PANEL_DIR.glob("*.parquet") if p.stem <= end_date)
    if not files:
        return pd.DataFrame()
    frames = []
    for f in files[-days:]:
        try:
            frames.append(pd.read_parquet(f))
        except Exception:
            continue
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
            "pct_chg", "vol", "amount", "turnover_rate", "pe_ttm", "pb",
            "total_mv", "circ_mv"]
    df = df[[c for c in cols if c in df.columns]].copy()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    g = df.groupby("ts_code", sort=False)

    df["ma5"] = g["close"].transform(lambda s: s.rolling(5, min_periods=5).mean())
    df["ma10"] = g["close"].transform(lambda s: s.rolling(10, min_periods=10).mean())
    df["ma20"] = g["close"].transform(lambda s: s.rolling(20, min_periods=20).mean())
    df["high20"] = g["high"].transform(lambda s: s.rolling(20, min_periods=20).max())
    df["low20"] = g["low"].transform(lambda s: s.rolling(20, min_periods=20).min())
    span = (df["high"] - df["low"]).replace(0, float("nan"))
    df["close_pos"] = (df["close"] - df["low"]) / span
    df["limit_up"] = df["pct_chg"] >= 9.8
    df["yizi"] = df["limit_up"] & (df["open"] == df["high"]) & (df["high"] == df["low"])
    df["vol_ma5_prev"] = g["vol"].transform(lambda s: s.shift(1).rolling(5, min_periods=5).mean())
    df["vol_ratio"] = df["vol"] / df["vol_ma5_prev"].replace(0, float("nan"))

    for c in ("pct_chg", "vol_ratio", "amount", "turnover_rate", "close_pos", "limit_up"):
        df["prev_" + c] = g[c].shift(1)
    return df


def day_snapshot(end_date: str) -> pd.DataFrame:
    """当日（end_date）面板 + 前一日特征，用于 14:30 与次日验证。"""
    hist = load_history(end_date)
    if hist.empty:
        return hist
    return hist[hist["trade_date"] == end_date].copy()


# --------------------------------------------------------------------------
# 市场宽度闸门
# --------------------------------------------------------------------------
def eod_breadth(day_df: pd.DataFrame) -> float:
    mb = day_df[day_df["mainboard"] & ~day_df["is_st"]]
    return float((mb["pct_chg"] > 0).mean()) if len(mb) else float("nan")


def open_breadth(quotes: Dict[str, Dict[str, Any]]) -> float:
    """竞价广度：开盘价 > 昨收 的占比（弱代理，与真实宽度相关性仅 0.368）。"""
    vals = []
    for q in quotes.values():
        pre, op = q.get("pre_close"), q.get("open")
        if pre and op and pre > 0 and op > 0:
            vals.append(1.0 if op > pre else 0.0)
    return float(sum(vals) / len(vals)) if vals else float("nan")


def live_breadth(quotes: Dict[str, Dict[str, Any]]) -> float:
    """实时宽度：当前价 > 昨收 的占比。

    14:30 盘中取数时用这个，而不是 open_breadth。
    原因：open_breadth 是「开盘那一刻」的快照，强势日大幅高开后盘中回踩，
    开盘广度会严重低估真实宽度（2026-12-31 实测：大盘 87% 上涨、open_breadth 仅 0.236）。
    """
    vals = []
    for q in quotes.values():
        pre, px = q.get("pre_close"), q.get("price")
        if pre and px and pre > 0 and px > 0:
            vals.append(1.0 if px > pre else 0.0)
    return float(sum(vals) / len(vals)) if vals else float("nan")


def regime_of(breadth: float, cfg: Dict[str, Any], mode: str,
              pool_size: Optional[int] = None) -> Dict[str, Any]:
    """出手闸门：宽度分档 × 候选池大小。

    候选池大小是市场强度的强代理（1430 池大小与当日真实上涨家数占比 corr 0.595），
    而且比宽度更能预测次日收益：0927 池≥80 的日子日等权 +0.34%，全池 -0.12%。
    因此池子大小决定档位，宽度只做辅助。
    """
    reg = cfg["regime"]
    floor = (reg.get("pool_size_floor") or {}).get(mode)
    tiers = (reg.get("tiers") or {}).get("continuous") or {}
    pool_min = tiers.get(f"{mode}_pool_min", floor)

    if breadth != breadth:      # NaN
        base = {"level": "未知", "max_picks": reg["normal_max_picks"],
                "note": "宽度不可用，按中性处理并标注"}
    else:
        strong = reg["intraday_open_breadth_strong"] if mode == "0927" else reg["eod_breadth_strong"]
        weak = reg["intraday_open_breadth_weak"] if mode == "0927" else reg["eod_breadth_weak"]
        if breadth >= strong:
            base = {"level": "强势", "max_picks": reg["strong_max_picks"]}
        elif breadth >= weak:
            base = {"level": "中性", "max_picks": reg["normal_max_picks"]}
        elif breadth >= 0.10:
            base = {"level": "弱势", "max_picks": reg["weak_max_picks"]}
        else:
            base = {"level": "极端弱势", "max_picks": reg["extreme_weak_max_picks"]}

    if pool_size is not None and pool_min:
        base["pool_size"] = pool_size
        base["pool_thin"] = pool_size < pool_min
        if pool_size < pool_min:
            base["max_picks"] = min(base["max_picks"], 1)
            base["note"] = (
                f"候选池 {pool_size} 只 < {pool_min}（市场偏弱），按 1 只出手。"
                f"实测此档日等权为负（1430 池<40 为 -0.27%），单票仓位 ≤5%，"
                f"或按稳健档直接空仓")
        else:
            base["note"] = (
                f"候选池 {pool_size} 只 ≥ {pool_min}（市场强度可用）。"
                f"注意：此档日等权 +0.32%，但 2026 年已转负（-0.16%），"
                f"本质是「大盘普涨日」的择时而非选股 alpha")
    return base
