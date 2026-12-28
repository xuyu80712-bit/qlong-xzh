"""「一进二」战法研究与逐日验证闭环（只读情报层，不改 gain4_pick.py 选股核心）。

按用户提供的实操指南逐条落地为可核验的确定性规则：
- 盘后五步剔除：流通市值>300亿 / 股价>30元 / 半年涨停<3次 / 无板块联动 / 一年内四连板
- 封板形态与筹码换手：排除一字板、封板时间、炸板次数、量能比、低开洗盘形态
- 次日集合竞价确认：一进二高开 2%~6%、竞价量占前日成交量 5%~10%、>20% 爆量放弃
- 连板晋级率与风控：晋级率<10% 时降低仓位乃至空仓；大盘档位与主线情报只作环境校验

数据源分级（所有结论标明覆盖与缺口，不臆测）：
- 涨停名单与一字板：Tushare daily_basic limit_status（官方口径）
- 首次封板时间/封单/炸板次数：东方财富妙想涨停专题（仅覆盖 17/29 只，缺口如实标注）
- 连续涨停天数：东方财富妙想逐只查询（25 只）+ 本地 ST 日线推算
- 历史涨停次数、一年四连板、量能比、板块联动：本地 Tushare 日线缓存 + 益盟板块成分
"""
from __future__ import annotations

import argparse
import glob
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "var" / "factor_cache" / "raw"
BASIC_PATH = PROJECT_ROOT / "var" / "factor_cache" / "stock_basic.parquet"
INTEL_DIR = PROJECT_ROOT / "var" / "one_into_two"
OUTPUT_DIR = PROJECT_ROOT / "output"

# 战法硬阈值（用户给定，不随行情调整）
MAX_FLOAT_MV_YI = 300.0
MAX_PRICE = 30.0
MIN_HALF_YEAR_LIMIT_UPS = 3
MIN_BOARD_RESONANCE = 2
MAX_YEAR_MAX_STREAK = 3

# 一进二竞价确认标准
BID_OPEN_MIN, BID_OPEN_MAX = 2.0, 6.0
BID_VOL_MIN, BID_VOL_MAX = 5.0, 10.0
BID_VOL_BLOWOFF = 20.0
PROMOTION_RISK_LINE = 0.10
MAX_SINGLE_POSITION = 0.30

# 封板换手进一步收敛阈值（定性剔除，非打分）
MIN_VOL_RATIO_1D = 0.80      # 首板量能低于前一日 0.8 倍 → 抛压未释放
MIN_TURNOVER = 3.0           # 换手低于 3% → 筹码未充分交换
MAX_OPEN_TIMES = 2           # 炸板 >= 3 次 → 分歧过大
MAX_FIRST_SEAL_TIME = "10:30:00"

# 研究台账与参数修正门槛（防过拟合：样本不足只记录，不改阈值）
LEDGER_PATH = INTEL_DIR / "research_ledger.json"
RULE_VERSION = "v1.0"
MIN_SAMPLES_FOR_REVISION = 20
MIN_SESSIONS_FOR_REVISION = 10

_EXCLUDE_CONCEPT_KW = (
    "中证", "中盘", "小盘", "大盘", "低价", "中价", "高价", "昨日",
    "融资融券", "深股通", "沪股通", "QFII", "机构", "基金", "社保", "保险",
    "送转", "高送转", "ST", "AH股", "B股", "次新", "解禁", "预增", "预减",
    "扭亏", "增持", "回购", "分红", "高股息",
)


def load_panel() -> Tuple[pd.DataFrame, pd.DataFrame]:
    frames = [pd.read_parquet(p) for p in sorted(RAW_DIR.glob("*.parquet"))]
    panel = pd.concat(frames, ignore_index=True).sort_values(["ts_code", "trade_date"])
    basic = pd.read_parquet(BASIC_PATH)
    panel = panel.merge(basic[["ts_code", "name", "industry", "list_date"]], on="ts_code", how="left")
    c = panel["ts_code"].str.split(".").str[0]
    thr = pd.Series(9.8, index=panel.index)
    thr[c.str.startswith(("300", "301", "688", "689"))] = 19.8
    thr[c.str.startswith(("4", "8", "920"))] = 29.8
    thr[panel["name"].fillna("").str.upper().str.contains("ST")] = 4.8
    panel["limit_thr"] = thr
    panel["is_limit"] = panel["pct_chg"] >= thr
    return panel, basic


def limit_up_history(panel: pd.DataFrame, as_of: str) -> Dict[str, Dict[str, Any]]:
    """每只股票近半年涨停次数、近一年最大连板、当日之前一日成交量与5日均量。"""
    dates = sorted(panel["trade_date"].unique())
    idx = dates.index(as_of) if as_of in dates else len(dates) - 1
    half = set(dates[max(0, idx - 119):idx + 1])
    year = set(dates[max(0, idx - 249):idx + 1])
    out: Dict[str, Dict[str, Any]] = {}
    for code, g in panel.groupby("ts_code"):
        g = g.reset_index(drop=True)
        half_n = int(g.loc[g["trade_date"].isin(half), "is_limit"].sum())
        y = g[g["trade_date"].isin(year)].reset_index(drop=True)
        best, cur = 0, 0
        for v in y["is_limit"]:
            cur = cur + 1 if v else 0
            best = max(best, cur)
        out[code] = {
            "half_limit_ups": half_n,
            "year_max_streak": best,
            "prev_vol": float(g["vol"].iloc[-2]) if len(g) >= 2 else None,
            "avg5_vol": float(g["vol"].iloc[-6:-1].mean()) if len(g) >= 6 else None,
        }
    return out


def concept_map() -> Dict[str, List[str]]:
    try:
        from src.data.em_stock_codes import build_concept_membership
        mem = build_concept_membership()
    except Exception:
        return {}
    out: Dict[str, List[str]] = defaultdict(list)
    for cat in ("概念板块", "二级概念"):
        for bname, codes in mem.get(cat, {}).items():
            if any(k in bname for k in _EXCLUDE_CONCEPT_KW) or len(codes) > 400:
                continue
            for c in codes:
                out[c].append(bname)
    return dict(out)


def board_resonance(day_limit_codes: List[str], cmap: Dict[str, List[str]]) -> Dict[str, Tuple[int, str]]:
    """统计当日涨停股在每个题材板块的涨停数，返回 {code -> (共振涨停数, 最强板块)}。"""
    cnt: Dict[str, int] = defaultdict(int)
    for c in set(day_limit_codes):
        for b in cmap.get(c, []):
            cnt[b] += 1
    out: Dict[str, Tuple[int, str]] = {}
    for c in set(day_limit_codes):
        cs = cmap.get(c, [])
        if not cs:
            out[c] = (0, "")
            continue
        best = max(cs, key=lambda b: cnt[b])
        out[c] = (cnt[best], best)
    return out


def five_step_filter(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """盘后五步硬性剔除，返回逐条核验结果（pass/fail + 实测值 + 阈值）。"""
    return [
        {"step": 1, "name": "剔除大市值", "pass": row["float_mv_yi"] <= MAX_FLOAT_MV_YI,
         "value": f"{row['float_mv_yi']:.1f}亿", "threshold": f"<= {MAX_FLOAT_MV_YI:.0f}亿"},
        {"step": 2, "name": "剔除高股价", "pass": row["close"] <= MAX_PRICE,
         "value": f"{row['close']:.2f}元", "threshold": f"<= {MAX_PRICE:.0f}元"},
        {"step": 3, "name": "剔除无涨停基因", "pass": row["half_limit_ups"] >= MIN_HALF_YEAR_LIMIT_UPS,
         "value": f"{row['half_limit_ups']}次", "threshold": f">= {MIN_HALF_YEAR_LIMIT_UPS}次"},
        {"step": 4, "name": "剔除无板块效应", "pass": row["resonance"] >= MIN_BOARD_RESONANCE,
         "value": f"{row['resonance']}只({row['hot_board'] or '无'})",
         "threshold": f">= {MIN_BOARD_RESONANCE}只"},
        {"step": 5, "name": "剔除前期套牢盘", "pass": row["year_max_streak"] <= MAX_YEAR_MAX_STREAK,
         "value": f"最高{row['year_max_streak']}连板",
         "threshold": f"<= {MAX_YEAR_MAX_STREAK}连板"},
    ]


def seal_and_turnover(row: Dict[str, Any]) -> Dict[str, Any]:
    """封板形态与筹码换手评估（盘口字段仅对覆盖者给出结论，其余标未覆盖）。"""
    pk = row.get("pankou") or {}
    first_time = pk.get("first_time")
    if first_time and first_time <= "10:30:00":
        seal_time_note = "主动进攻（10:30前首封）"
    elif first_time and first_time >= "14:30:00":
        seal_time_note = "尾盘被动防守（14:30后首封）"
    elif first_time:
        seal_time_note = "盘中封板（10:30~14:30）"
    else:
        seal_time_note = "盘口未覆盖（首封时间缺失）"

    vol = row["vol"]
    v1 = vol / row["prev_vol"] if row.get("prev_vol") else None
    v5 = vol / row["avg5_vol"] if row.get("avg5_vol") else None
    is_wash = (row["open"] < row["pre_close"]) and ((row["high"] - row["low"]) / row["pre_close"] >= 0.05)
    return {
        "is_yizi": row["is_yizi"],
        "seal_proxy": round(row["low"] / row["close"], 4),
        "first_time": first_time or "未覆盖",
        "open_times": pk.get("open_times"),
        "fd_amount": pk.get("fd_amount") or "未覆盖",
        "seal_time_note": seal_time_note,
        "vol_ratio_1d": round(v1, 2) if v1 else None,
        "vol_ratio_5d": round(v5, 2) if v5 else None,
        "wash": is_wash,
        "low": round(row["low"], 2),
        "open": round(row["open"], 2),
        "pre_close": round(row["pre_close"], 2),
    }


def seal_turnover_refine(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """封板形态与筹码换手二次收敛：返回 (保留, 剔除及原因)。"""
    keep, drop = [], []
    for r in rows:
        s, pk = r["seal"], (r.get("pankou") or {})
        reasons: List[str] = []
        if s["is_yizi"]:
            reasons.append("一字板买不进")
        ft = pk.get("first_time")
        if not ft:
            reasons.append("首封时间未覆盖，无法确认10:30前主动进攻")
        elif ft > MAX_FIRST_SEAL_TIME:
            reasons.append(f"首封{ft}晚于10:30")
        if pk.get("open_times") is not None and pk["open_times"] > MAX_OPEN_TIMES:
            reasons.append(f"炸板{pk['open_times']}次分歧过大")
        if s["vol_ratio_1d"] is not None and s["vol_ratio_1d"] < MIN_VOL_RATIO_1D:
            reasons.append(f"首板量能仅为前日{s['vol_ratio_1d']}倍，抛压未释放")
        if r["turnover"] < MIN_TURNOVER:
            reasons.append(f"换手{r['turnover']:.2f}%<{MIN_TURNOVER:.0f}%，筹码未充分交换")
        if reasons:
            drop.append({"code": r["code"], "name": r["name"], "reasons": reasons})
        else:
            keep.append(r)
    keep.sort(key=lambda x: (0 if x["seal"]["wash"] else 1, x["seal"]["vol_ratio_1d"] or 99))
    return keep, drop


def promotion_rate(panel: pd.DataFrame, as_of: str, window: int = 20,
                   today_limit_codes: Optional[set] = None) -> Dict[str, Any]:
    """连板晋级率：当日连板数 / 前一交易日涨停数（同口径本地日线）。"""
    dates = sorted(panel["trade_date"].unique())
    idx = dates.index(as_of) if as_of in dates else len(dates) - 1
    d = panel[panel["trade_date"] == as_of]
    prev_d = panel[panel["trade_date"] == dates[idx - 1]]
    prev_limit = set(prev_d.loc[prev_d["is_limit"], "ts_code"])
    today_limit = d[d["is_limit"]] if today_limit_codes is None else d[d["ts_code"].isin(today_limit_codes)]
    promo = today_limit[today_limit["ts_code"].isin(prev_limit) & ~today_limit["name"].fillna("").str.upper().str.contains("ST")]
    rate = len(promo) / len(prev_limit) if prev_limit else None
    hist: List[float] = []
    for i in range(idx - window, idx):
        if i < 1:
            continue
        p = set(panel[(panel["trade_date"] == dates[i - 1]) & panel["is_limit"]]["ts_code"])
        t = set(panel[(panel["trade_date"] == dates[i]) & panel["is_limit"]]["ts_code"])
        if p:
            hist.append(len(p & t) / len(p))
    return {
        "prev_date": dates[idx - 1], "prev_limit_count": len(prev_limit),
        "today_limit_count": int(len(today_limit)), "promoted_count": len(promo),
        "rate": round(rate, 4) if rate is not None else None,
        "window20_avg": round(sum(hist) / len(hist), 4) if hist else None,
        "risk_line": PROMOTION_RISK_LINE,
        "risk_on": (rate is not None and rate < PROMOTION_RISK_LINE),
    }


def _parse_fd_wan(text: str) -> Optional[float]:
    """把封单额文本（如 1704.48万 / 1.70亿）转为万元。"""
    if not text or text == "未覆盖":
        return None
    try:
        if text.endswith("亿"):
            return float(text[:-1]) * 1e4
        if text.endswith("万"):
            return float(text[:-1])
    except ValueError:
        return None
    return None


def prev_trading_day(trade_date: str) -> Optional[str]:
    """按交易所交易日历取前一交易日（无权限时返回 None）。"""
    try:
        from src.factor.tushare_data import call_api
        df = call_api("trade_cal", {"start_date": trade_date, "end_date": trade_date},
                      "exchange,cal_date,is_open,pretrade_date", retries=2)
        if df.empty:
            return None
        v = df["pretrade_date"].iloc[0]
        return str(v) if v and not pd.isna(v) else None
    except Exception:
        return None


def next_trading_day(trade_date: str) -> str:
    """按交易所交易日历取下一交易日；不可用时按工作日顺延。"""
    try:
        from src.factor.tushare_data import call_api
        df = call_api("trade_cal", {"start_date": trade_date, "end_date": "20301231"},
                      "exchange,cal_date,is_open", retries=2)
        future = sorted(df.loc[(df["is_open"] == 1) & (df["cal_date"] > trade_date), "cal_date"])
        if future:
            return str(future[0])
    except Exception:
        pass
    nxt = pd.Timestamp(trade_date) + pd.Timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += pd.Timedelta(days=1)
    return nxt.strftime("%Y%m%d")


def ensure_limit_status(as_of: str) -> List[Dict[str, Any]]:
    """确保当日官方涨停状态文件存在；缺失时从 Tushare daily_basic 自动采集。"""
    path = INTEL_DIR / f"limit_status_{as_of}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["limit_status"]
    from src.factor.tushare_data import call_api
    df = call_api("daily_basic", {"trade_date": as_of},
                  "ts_code,trade_date,close,turnover_rate,volume_ratio,circ_mv,limit_status", retries=3)
    if df.empty:
        snap = load_snapshot(as_of)
        if snap and snap.get("limit_status"):
            return snap["limit_status"]
        raise RuntimeError(f"{as_of} 无 daily_basic 数据（可能尚未收盘或非交易日）")
    lu = df[df["limit_status"].isin([2, 3])][
        ["ts_code", "limit_status", "close", "turnover_rate", "volume_ratio", "circ_mv"]].copy()
    lu["circ_mv"] = lu["circ_mv"] / 1e4  # 万元 -> 亿元
    items = lu.to_dict(orient="records")
    INTEL_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": as_of, "source": "Tushare daily_basic.limit_status（自动采集）",
                                "limit_status": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    return items


# ------------------------------------------------------------------ T+0 妙想降级快照
# Tushare daily/daily_basic 通常在收盘后较晚入库；15:30 运行时用东方财富妙想
# 涨停专题 + 批量行情补齐 T+0 研究快照，仅写入 var/one_into_two/，不污染共享日线缓存。
def _dash_date(as_of: str) -> str:
    return f"{as_of[:4]}-{as_of[4:6]}-{as_of[6:]}"


def _mx_col_idx(cols: List[str], *keys: str) -> Optional[int]:
    hits = [i for i, c in enumerate(cols) if all(k in str(c) for k in keys)]
    return hits[0] if hits else None


def _parse_mx_sheet_rows(raw: Dict[str, Any], as_of: str) -> Dict[str, Dict[str, str]]:
    """解析妙想批量行情（日期在首列/字段在首列两种布局）→ {6位代码: {字段: 原始文本}}。"""
    token = _dash_date(as_of).replace("-", ".")
    compact = as_of
    out: Dict[str, Dict[str, str]] = {}
    for sheet in (raw or {}).get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        code_cols = {i: m.group(1) for i, c in enumerate(cols)
                     for m in [re.search(r"\((\d{6})\.(?:SZ|SH|BJ)\)", c)] if m}
        if code_cols:
            is_daily = token in str(cols[0]) or compact in str(cols[0]) or "(日)" in str(cols[0])
            for item in sheet.get("items") or []:
                if not item or len(item) < 2:
                    continue
                field = str(item[0]).strip()
                for i, code in code_cols.items():
                    if i < len(item) and item[i] not in (None, "-", ""):
                        bucket = out.setdefault(code, {})
                        if is_daily or field not in bucket:
                            bucket[field] = str(item[i])
        elif cols and len(cols) >= 2 and re.search(r"\d{4}[-./]\d{2}[-./]\d{2}", str(cols[1])):
            field = str(cols[0]).strip()
            date_cols = [i for i, c in enumerate(cols[1:], start=1)
                         if token in c or compact in c]
            vi = date_cols[0] if date_cols else 1
            for item in sheet.get("items") or []:
                if not item or len(item) <= vi:
                    continue
                m = re.search(r"\((\d{6})\.(?:SZ|SH|BJ)\)", str(item[0]))
                if m and item[vi] not in (None, "-", ""):
                    out.setdefault(m.group(1), {}).setdefault(field, str(item[vi]))
    return out


def collect_snapshot(as_of: str) -> Dict[str, Any]:
    """采集 T+0 妙想涨停专题盘口、批量行情与市场涨跌家数，落盘 pankou / limit_status / snapshot。"""
    from src.data.mx_client import MXClient, parse_number
    from src.strategy.limitup_heat_pick import _archive_query, parse_screener

    mx = MXClient()
    if not mx.configured:
        raise RuntimeError("未配置东方财富妙想 API Key，无法采集 T+0 快照")
    dash = _dash_date(as_of)
    token = dash.replace("-", ".")
    raw = mx.call_tool("mx_stocks_screener", _archive_query(dash))
    rows = parse_screener(raw, dash)
    if not rows:
        raise RuntimeError(f"妙想涨停专题未返回 {dash} 涨停股")

    # 从专题原始表提取封单额原始文本（保留「万/亿」格式）
    fd_text: Dict[str, str] = {}
    for sheet in raw.get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        ci = _mx_col_idx(cols, "代码")
        fi = _mx_col_idx(cols, "涨停封单额")
        if ci is None or fi is None:
            continue
        for item in sheet.get("items") or []:
            if len(item) > max(ci, fi) and item[fi] not in (None, "-", ""):
                fd_text[str(item[ci]).strip().zfill(6)] = str(item[fi]).strip()

    # 炸板次数专题：字段仅对有炸板记录（>=1次）的标的返回
    zhaban_q = (f"{dash} A股收盘涨停，包含股票代码、股票名称、涨停首次封板时间、涨停封单额、"
                "炸板次数、连续涨停天数、流通市值")
    zraw = mx.call_tool("mx_stocks_screener", zhaban_q)
    zhaban: Dict[str, Dict[str, Any]] = {}
    for sheet in zraw.get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        idx = {"code": _mx_col_idx(cols, "代码"), "open_times": _mx_col_idx(cols, "炸板次数"),
               "fd": _mx_col_idx(cols, "涨停封单额"), "first_time": _mx_col_idx(cols, "涨停首次封板时间"),
               "streak": _mx_col_idx(cols, "连续涨停天数"), "first_board": _mx_col_idx(cols, "首板")}
        if idx["code"] is None or idx["open_times"] is None:
            continue
        for item in sheet.get("items") or []:
            if len(item) <= idx["open_times"]:
                continue
            c6 = str(item[idx["code"]]).strip().zfill(6)
            def cell(k: str) -> Any:
                i = idx.get(k)
                return item[i] if i is not None and i < len(item) else None
            ot = parse_number(cell("open_times"))
            zhaban[c6] = {
                "open_times": int(ot) if ot is not None else None,
                "fd_amount": str(cell("fd") or "").strip() or None,
                "first_time": str(cell("first_time") or "").strip() or None,
                "limit_days": int(parse_number(cell("streak"))) if parse_number(cell("streak")) else None,
                "first_board": str(cell("first_board") or "").strip() == "首板",
            }

    # 批量日线行情：涨停股 + 前一日观察池（次日验证需要）
    prev = prev_trading_day(as_of)
    pool_codes: List[str] = []
    if prev:
        ana = INTEL_DIR / f"analysis_{prev}.json"
        if ana.exists():
            pool_codes = [str(x).split(" ", 1)[0].strip()
                          for x in json.loads(ana.read_text(encoding="utf-8")).get("refined_codes", [])]
    codes = sorted({r["code"] for r in rows} | set(pool_codes))
    mx_quotes: Dict[str, Dict[str, str]] = {}
    for start in range(0, len(codes), 10):
        batch = codes[start:start + 10]
        q = (f"{dash} " + "、".join(batch) +
             " 开盘价、最高价、最低价、收盘价、昨收价、涨跌幅、成交量、成交额、换手率、量比、流通市值")
        mx_quotes.update(_parse_mx_sheet_rows(mx.call(q), as_of))

    # 本地上一交易日收盘价作为精确昨收（与日线面板同口径）
    basic = pd.read_parquet(BASIC_PATH)
    code_to_ts = dict(zip(basic["ts_code"].str.split(".").str[0], basic["ts_code"]))
    prev_close_map: Dict[str, float] = {}
    if prev and (RAW_DIR / f"{prev}.parquet").exists():
        p = pd.read_parquet(RAW_DIR / f"{prev}.parquet")
        prev_close_map = dict(zip(p["ts_code"].str.split(".").str[0], p["close"]))

    quotes: List[Dict[str, Any]] = []
    for c6 in codes:
        q = mx_quotes.get(c6) or {}
        close = parse_number(q.get("收盘价"))
        if close is None:
            continue
        pc = parse_number(q.get("昨收价"))
        if pc is None:
            pc = prev_close_map.get(c6)
        vol_shares = parse_number(q.get("成交量"))
        amt_yuan = parse_number(q.get("成交额"))
        mv_yuan = parse_number(q.get("流通市值"))
        quotes.append({
            "ts_code": code_to_ts.get(c6, f"{c6}.SZ"),
            "code": c6, "trade_date": as_of,
            "open": parse_number(q.get("开盘价")), "high": parse_number(q.get("最高价")),
            "low": parse_number(q.get("最低价")), "close": close,
            "pre_close": pc, "pct_chg": parse_number(q.get("涨跌幅")),
            "vol": round(vol_shares / 100.0, 3) if vol_shares is not None else None,  # 股 -> 手
            "amount": round(amt_yuan / 1000.0, 3) if amt_yuan is not None else None,  # 元 -> 千元
            "turnover_rate": parse_number(q.get("换手率")),
            "volume_ratio": parse_number(q.get("量比")),
            "circ_mv": round(mv_yuan / 1e4, 4) if mv_yuan is not None else None,      # 元 -> 万元
        })
    quote_map = {q["code"]: q for q in quotes}

    # 全A涨跌家数（大盘档位口径）
    breadth: Dict[str, Any] = {"up": None, "down": None, "flat": None, "up_ratio": None}
    braw = mx.call(f"{dash} A股上涨家数、下跌家数、平盘家数")
    for sheet in braw.get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        ai = next((i for i, c in enumerate(cols) if "东方财富全A" in c), None)
        if ai is None:
            continue
        for item in sheet.get("items") or []:
            if not item or len(item) <= ai:
                continue
            key = {"上涨家数": "up", "下跌家数": "down", "平盘家数": "flat"}.get(str(item[0]).strip())
            if key:
                v = parse_number(item[ai])
                if v is not None:
                    breadth[key] = int(v)
    if breadth["up"] is not None and breadth["down"] is not None:
        total = breadth["up"] + breadth["down"] + (breadth["flat"] or 0)
        breadth["up_ratio"] = round(breadth["up"] / total, 4) if total else None
    breadth["source"] = "东方财富妙想 mx_ashare_finance_data（东方财富全A(沪深京)涨跌家数）"

    items: List[Dict[str, Any]] = []
    limit_status: List[Dict[str, Any]] = []
    for r in rows:
        c6 = r["code"]
        z = zhaban.get(c6, {})
        ft = r.get("first_seal_time") or z.get("first_time")
        fd = fd_text.get(c6) or z.get("fd_amount")
        if not fd and r.get("seal_amount_yi") is not None:
            v = r["seal_amount_yi"]
            fd = f"{v:.2f}亿" if v >= 1 else f"{v * 1e4:.2f}万"
        ld = r.get("streak_days") or z.get("limit_days")
        fb = (ld == 1) if ld is not None else z.get("first_board", False)
        ot = z.get("open_times")
        items.append({
            "code": c6, "first_time": ft or "未覆盖", "fd_amount": fd or "未覆盖",
            "open_times": int(ot) if ot is not None else 0,
            "limit_days": int(ld) if ld is not None else 0,
            "first_board": bool(fb),
            "turnover": r.get("turnover_pct"), "volume_ratio": r.get("vol_ratio"),
        })
        q = quote_map.get(c6, {})
        close = q.get("close") if q.get("close") is not None else r.get("price")
        op, lo, hi = q.get("open"), q.get("low"), q.get("high")
        yizi = bool(op is not None and hi is not None and lo is not None and close is not None
                    and op >= hi - 1e-6 and lo >= hi - 1e-6)
        limit_status.append({
            "ts_code": code_to_ts.get(c6, f"{c6}.SZ"),
            "limit_status": 3 if yizi else 2,
            "close": close,
            "turnover_rate": r.get("turnover_pct"),
            "volume_ratio": r.get("vol_ratio"),
            "circ_mv": round(r["float_mv_yi"], 4) if r.get("float_mv_yi") is not None else None,
        })

    pankou = {
        "date": as_of,
        "source": (f"东方财富妙想 mx_stocks_screener 涨停专题（{dash}，覆盖 {len(items)} 只）；"
                   f"炸板次数字段仅对有炸板记录的 {len(zhaban)} 只返回值，其余 {len(items) - len(zhaban)} "
                   "只按无炸板记录记 0 次"),
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "items": items,
    }
    snapshot = {
        "as_of": as_of,
        "generated_at": pankou["generated_at"],
        "source": "东方财富妙想（Tushare 当日日线未入库时的 T+0 研究快照，仅用于只读研究层）",
        "market_breadth": breadth,
        "limit_status": limit_status,
        "quotes": quotes,
    }
    INTEL_DIR.mkdir(parents=True, exist_ok=True)
    (INTEL_DIR / f"pankou_{as_of}.json").write_text(
        json.dumps(pankou, ensure_ascii=False, indent=2), encoding="utf-8")
    (INTEL_DIR / f"limit_status_{as_of}.json").write_text(
        json.dumps({"date": as_of, "source": pankou["source"], "limit_status": limit_status},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    (INTEL_DIR / f"snapshot_{as_of}.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def load_snapshot(as_of: str) -> Optional[Dict[str, Any]]:
    p = INTEL_DIR / f"snapshot_{as_of}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def panel_with_snapshot(panel: pd.DataFrame, as_of: str,
                        snapshot: Optional[Dict[str, Any]]) -> pd.DataFrame:
    """仅当本地日线缓存缺少 as_of 时，将 T+0 妙想快照追加为面板末日（不写入共享缓存）。"""
    if as_of in set(panel["trade_date"]) or not snapshot:
        return panel
    quotes = snapshot.get("quotes") or []
    if not quotes:
        return panel
    cols = [c for c in panel.columns if c != "is_limit"]
    extra = pd.DataFrame([{c: q.get(c) for c in cols} for q in quotes])
    for c in ("open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount",
              "turnover_rate", "circ_mv"):
        if c in extra.columns:
            extra[c] = pd.to_numeric(extra[c], errors="coerce")
    extra["adj_factor"] = 1.0
    extra["trade_date"] = as_of
    merged = pd.concat([panel, extra[cols]], ignore_index=True).sort_values(["ts_code", "trade_date"])
    c6 = merged["ts_code"].str.split(".").str[0]
    thr = pd.Series(9.8, index=merged.index)
    thr[c6.str.startswith(("300", "301", "688", "689"))] = 19.8
    thr[c6.str.startswith(("4", "8", "920"))] = 29.8
    thr[merged["name"].fillna("").str.upper().str.contains("ST")] = 4.8
    merged["limit_thr"] = thr
    merged["is_limit"] = merged["pct_chg"] >= thr
    return merged


def verify_pool(pick_date: str, verify_date: str) -> Dict[str, Any]:
    """用次日真实日线验证前一日观察池：高开区间、晋级、收盘/最高涨幅、低开止损触发。"""
    panel, basic = load_panel()
    panel = panel_with_snapshot(panel, verify_date, load_snapshot(verify_date))
    day = panel[panel["trade_date"] == verify_date].set_index("ts_code")
    prev = panel[panel["trade_date"] == pick_date].set_index("ts_code")
    ana_path = INTEL_DIR / f"analysis_{pick_date}.json"
    ana = json.loads(ana_path.read_text(encoding="utf-8"))
    code_to_ts = dict(zip(basic["ts_code"].str.split(".").str[0], basic["ts_code"]))
    results: List[Dict[str, Any]] = []
    for label in ana.get("refined_codes", []):
        parts = str(label).split(" ", 1)
        c6, name = parts[0], (parts[1] if len(parts) > 1 else "")
        ts = code_to_ts.get(c6)
        if not ts or ts not in day.index or ts not in prev.index:
            results.append({"code": c6, "name": name, "status": "次日无日线数据"})
            continue
        d, p = day.loc[ts], prev.loc[ts]
        pc = float(p["close"])
        op = float(d["open"])
        gap = (op / pc - 1) * 100
        high_gain = (float(d["high"]) / pc - 1) * 100
        close_gain = (float(d["close"]) / pc - 1) * 100
        promoted = bool(d["is_limit"])
        results.append({
            "code": c6, "name": name, "status": "ok",
            "prev_close": round(pc, 2), "open": round(op, 2),
            "high": round(float(d["high"]), 2), "close": round(float(d["close"]), 2),
            "open_gap_pct": round(gap, 2),
            "in_open_range": BID_OPEN_MIN <= gap <= BID_OPEN_MAX,
            "high_gain_pct": round(high_gain, 2),
            "close_gain_pct": round(close_gain, 2),
            "high_ge_4pct": high_gain >= 4.0,
            "close_ge_4pct": close_gain >= 4.0,
            "promoted": promoted,
            "low_open_stop": gap < 0,
            "bid_vol_ratio_pct": None,  # 集合竞价成交量日线不覆盖
        })
    ok = [r for r in results if r["status"] == "ok"]
    n = len(ok)
    metrics = {
        "pool_size": len(results), "verified_size": n,
        "promoted_count": sum(r["promoted"] for r in ok),
        "promotion_rate": round(sum(r["promoted"] for r in ok) / n, 4) if n else None,
        "in_open_range_count": sum(r["in_open_range"] for r in ok),
        "in_open_range_rate": round(sum(r["in_open_range"] for r in ok) / n, 4) if n else None,
        "avg_close_gain": round(sum(r["close_gain_pct"] for r in ok) / n, 2) if n else None,
        "median_close_gain": round(float(pd.Series([r["close_gain_pct"] for r in ok]).median()), 2) if n else None,
        "close_ge_4pct_count": sum(r["close_ge_4pct"] for r in ok),
        "high_ge_4pct_count": sum(r["high_ge_4pct"] for r in ok),
        "low_open_stop_count": sum(r["low_open_stop"] for r in ok),
        "bid_vol_coverage": 0.0,
    }
    # 全市场同期连板晋级率作为对照基准
    dates = sorted(panel["trade_date"].unique())
    if pick_date in dates and verify_date in dates:
        p = set(panel[(panel["trade_date"] == pick_date) & panel["is_limit"]]["ts_code"])
        t = set(panel[(panel["trade_date"] == verify_date) & panel["is_limit"]]["ts_code"])
        metrics["market_promotion_rate"] = round(len(p & t) / len(p), 4) if p else None
    snap = load_snapshot(verify_date)
    day_src = (f"东方财富妙想 T+0 行情快照（Tushare 当日日线未入库，采集于 {snap['generated_at']}）"
               if snap else "本地 Tushare 日线缓存")
    return {"pick_date": pick_date, "verify_date": verify_date,
            "rule_version": RULE_VERSION, "results": results, "metrics": metrics,
            "source": f"{day_src}（open/high/low/close/pct_chg）+ 前一日观察池台账"}


def render_verification(v: Dict[str, Any]) -> str:
    m = v["metrics"]
    lines = [f"# 一进二战法·次日验证（{v['pick_date']} 观察池 → {v['verify_date']}）\n",
             f"> 规则版本：{v['rule_version']}｜数据源：{v['source']}\n",
             "## 一、逐只验证结果\n",
             "| 代码 | 名称 | 前收 | 今开 | 高开% | 落2~6%区间 | 最高涨幅% | 收盘涨幅% | 晋级二板 | 低开止损 | 竞价量占比 |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in v["results"]:
        if r["status"] != "ok":
            lines.append(f"| {r['code']} | {r['name']} | {r['status']} | - | - | - | - | - | - | - | - |")
            continue
        lines.append(f"| {r['code']} | {r['name']} | {r['prev_close']:.2f} | {r['open']:.2f} | "
                     f"{r['open_gap_pct']:.2f} | {'是' if r['in_open_range'] else '否'} | "
                     f"{r['high_gain_pct']:.2f} | {r['close_gain_pct']:.2f} | "
                     f"{'是' if r['promoted'] else '否'} | {'触发' if r['low_open_stop'] else '否'} | 未覆盖 |")
    lines.append("")
    lines.append("## 二、汇总指标\n")
    lines.append(f"- 观察池 {m['pool_size']} 只，有效验证 {m['verified_size']} 只；"
                 f"晋级二板 {m['promoted_count']} 只（{m['promotion_rate']*100:.2f}%），"
                 f"同期全市场连板晋级率 {m['market_promotion_rate']*100:.2f}%（{v['verify_date']}；数据源：{v['source']}）。")
    lines.append(f"- 高开落在 2%~6% 区间：{m['in_open_range_count']}/{m['verified_size']}"
                 f"（{m['in_open_range_rate']*100:.2f}%）；"
                 f"盘中最高≥4%：{m['high_ge_4pct_count']} 只；收盘≥4%：{m['close_ge_4pct_count']} 只；"
                 f"收盘涨幅均值 {m['avg_close_gain']}%、中位 {m['median_close_gain']}%；"
                 f"低开止损触发 {m['low_open_stop_count']} 只。")
    lines.append("- 竞价量占前日成交量 5%~10% / >20% 爆量判定：集合竞价成交量当前数据源未覆盖，"
                 "仅高开幅度可由次日开盘价精确核验，不臆测竞价量。")
    lines.append("- 以上为事后统计与纪律核查，不构成买卖指令。\n")
    return "\n".join(lines)


def build_revision(ledger: Dict[str, Any], verify: Dict[str, Any]) -> Dict[str, Any]:
    """样本达标才给调参建议；样本不足只记录证据，杜绝逐日过拟合。"""
    sessions = [s for s in ledger.get("sessions", []) if s.get("status") == "verified"]
    sample_total = sum(s.get("metrics", {}).get("verified_size", 0) for s in sessions)
    m = verify["metrics"]
    if sample_total < MIN_SAMPLES_FOR_REVISION or len(sessions) < MIN_SESSIONS_FOR_REVISION:
        return {
            "sample_total": sample_total, "session_count": len(sessions),
            "action": "仅记录，不调整阈值",
            "reason": f"累计样本 {sample_total} 只 / 验证场次 {len(sessions)} 场，"
                      f"未达 {MIN_SAMPLES_FOR_REVISION} 只且 {MIN_SESSIONS_FOR_REVISION} 场调参门槛",
        }
    notes = []
    if m.get("promotion_rate") is not None and m.get("market_promotion_rate"):
        if m["promotion_rate"] < m["market_promotion_rate"] * 0.8:
            notes.append("观察池晋级率显著低于全市场，复盘五步与封板收敛的区分度")
    if m.get("in_open_range_rate") is not None and m["in_open_range_rate"] < 0.30:
        notes.append("高开落在2%~6%比例偏低，复核高开区间适配性")
    if m.get("bid_vol_coverage", 0.0) < 0.5:
        notes.append("竞价成交量覆盖不足，优先补齐盘口/竞价数据源再评估调参")
    return {
        "sample_total": sample_total, "session_count": len(sessions),
        "action": "输出复盘建议（阈值未自动改动）" if notes else "维持现阈值",
        "reason": "; ".join(notes) if notes else "当前证据未显示规则失效",
    }


def update_ledger(pick_date: str, verify_date: Optional[str] = None,
                  verify: Optional[Dict[str, Any]] = None,
                  analysis_summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """研究台账：登记每日观察池、次日验证结果、修正记录与规则版本历史。"""
    if LEDGER_PATH.exists():
        ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    else:
        ledger = {
            "strategy": "一进二战法（用户实操指南）", "rule_version": RULE_VERSION,
            "created_at": pd.Timestamp.now().isoformat(timespec="seconds"),
            "thresholds": {
                "float_mv_yi_max": MAX_FLOAT_MV_YI, "price_max": MAX_PRICE,
                "half_limit_ups_min": MIN_HALF_YEAR_LIMIT_UPS,
                "board_resonance_min": MIN_BOARD_RESONANCE,
                "year_max_streak": MAX_YEAR_MAX_STREAK,
                "first_seal_time_max": MAX_FIRST_SEAL_TIME,
                "open_times_max": MAX_OPEN_TIMES,
                "vol_ratio_1d_min": MIN_VOL_RATIO_1D,
                "turnover_min": MIN_TURNOVER,
                "bid_open_pct": [BID_OPEN_MIN, BID_OPEN_MAX],
                "bid_vol_pct": [BID_VOL_MIN, BID_VOL_MAX],
                "bid_vol_blowoff_pct": BID_VOL_BLOWOFF,
                "promotion_risk_line": PROMOTION_RISK_LINE,
                "max_single_position": MAX_SINGLE_POSITION,
            },
            "revision_policy": {
                "min_samples": MIN_SAMPLES_FOR_REVISION,
                "min_sessions": MIN_SESSIONS_FOR_REVISION,
                "note": "样本不足只记录证据；样本达标后由复盘给出建议，脚本不自动改阈值，防止逐日过拟合",
            },
            "parameter_changes": [],
            "sessions": [],
        }
    sessions = ledger["sessions"]
    entry = next((s for s in sessions if s["pick_date"] == pick_date), None)
    if entry is None:
        entry = {"pick_date": pick_date, "verify_date": verify_date, "status": "awaiting_verification"}
        sessions.append(entry)
    if analysis_summary:
        entry["pool"] = analysis_summary.get("refined_codes", [])
        entry["five_step_pass"] = analysis_summary.get("five_step_pass_codes", [])
        entry["promotion_rate"] = (analysis_summary.get("promotion") or {}).get("rate")
        entry["market_regime"] = (analysis_summary.get("market_regime") or {}).get("regime_label")
    if verify and verify_date:
        entry["verify_date"] = verify_date
        entry["status"] = "verified"
        entry["metrics"] = verify["metrics"]
        entry["results"] = verify["results"]
        entry["revision"] = build_revision(ledger, verify)
    sessions.sort(key=lambda x: x["pick_date"])
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return ledger


def analyze(as_of: str = "20261225") -> Dict[str, Any]:
    panel, basic = load_panel()
    snap = load_snapshot(as_of)
    panel = panel_with_snapshot(panel, as_of, snap)
    hist = limit_up_history(panel, as_of)
    cmap = concept_map()
    day = panel[panel["trade_date"] == as_of].set_index("ts_code")

    ls_path = INTEL_DIR / f"limit_status_{as_of}.json"
    pk_path = INTEL_DIR / f"pankou_{as_of}.json"
    ld_path = INTEL_DIR / f"limit_days_{as_of}.json"
    limit_status = ensure_limit_status(as_of)
    pankou = ({x["code"]: x for x in json.loads(pk_path.read_text(encoding="utf-8"))["items"]}
              if pk_path.exists() else {})
    limit_days = (json.loads(ld_path.read_text(encoding="utf-8"))["limit_days"]
                  if ld_path.exists() else {})

    name_map = dict(zip(basic["ts_code"], basic["name"]))
    industry_map = dict(zip(basic["ts_code"], basic["industry"]))
    all_limit = [x["ts_code"] for x in limit_status]
    non_st_limit = [c.split(".")[0] for c in all_limit
                    if "ST" not in str(name_map.get(c, "")).upper()]
    res = board_resonance(non_st_limit, cmap)

    rows: List[Dict[str, Any]] = []
    for item in limit_status:
        code = item["ts_code"]
        c6 = code.split(".")[0]
        d = day.loc[code]
        name = str(name_map.get(code, ""))
        is_st = "ST" in name.upper()
        h = hist.get(code, {})
        pk = pankou.get(c6)
        ld = pk.get("limit_days") if pk and pk.get("limit_days") is not None else limit_days.get(c6)
        if ld is None:
            seq = panel.loc[(panel["ts_code"] == code) & (panel["trade_date"] <= as_of), "is_limit"].tolist()
            ld = 0
            for v in reversed(seq):
                if not v:
                    break
                ld += 1
            ld = min(ld, int(item["limit_status"] == 3) + 1) if is_st else ld
        ld = int(ld)
        yizi = int(item["limit_status"]) == 3 or (
            d["open"] >= d["close"] - 1e-6 and d["low"] >= d["close"] - 1e-6)
        rr, hot = res.get(c6, (0, ""))
        row = {
            "code": c6, "ts_code": code, "name": name, "is_st": is_st, "is_yizi": yizi,
            "limit_status": int(item["limit_status"]), "limit_days": ld, "first_board": ld == 1,
            "industry": industry_map.get(code, ""),
            "close": float(d["close"]), "pct_chg": float(d["pct_chg"]),
            "open": float(d["open"]), "high": float(d["high"]), "low": float(d["low"]),
            "pre_close": float(d["pre_close"]), "vol": float(d["vol"]), "amount": float(d["amount"]),
            "turnover": float(d["turnover_rate"]), "float_mv_yi": float(item["circ_mv"]),
            "half_limit_ups": h.get("half_limit_ups", 0),
            "year_max_streak": h.get("year_max_streak", 0),
            "prev_vol": h.get("prev_vol"), "avg5_vol": h.get("avg5_vol"),
            "resonance": rr, "hot_board": hot,
            "pankou": pk, "pankou_covered": pk is not None,
            "fd_wan": _parse_fd_wan(pk["fd_amount"]) if pk else None,
        }
        row["checks"] = five_step_filter(row)
        row["five_step_pass"] = all(c["pass"] for c in row["checks"])
        row["seal"] = seal_and_turnover(row)
        rows.append(row)

    first_board = [r for r in rows if r["first_board"] and not r["is_st"]]
    passed = [r for r in first_board if r["five_step_pass"] and not r["is_yizi"]]
    refined, refined_drop = seal_turnover_refine(passed)
    promo = promotion_rate(panel, as_of, today_limit_codes=set(all_limit))
    regime = None
    try:
        from src.strategy.gain4_pick import _market_regime
        breadth = (snap or {}).get("market_breadth") or {}
        if breadth.get("up_ratio") is not None:
            # 全A涨跌家数来自妙想，构造等比例涨跌序列复用 gain4_pick 的大盘档位阈值（不改阈值）
            up = int(breadth.get("up") or 0)
            down = int(breadth.get("down") or 0)
            flat = int(breadth.get("flat") or 0)
            synth = pd.DataFrame({"trade_date": [as_of] * (up + down + flat),
                                  "pct_chg": [1.0] * up + [-1.0] * down + [0.0] * flat})
            regime = _market_regime(synth, as_of)
            regime["source"] = breadth.get("source")
        else:
            regime = _market_regime(panel, as_of)
    except Exception:
        pass
    intel_path = PROJECT_ROOT / "var" / "mainline_intel" / f"intel_{as_of}.json"
    intel = json.loads(intel_path.read_text(encoding="utf-8")) if intel_path.exists() else None
    return {
        "as_of": as_of,         "rows": rows, "first_board": first_board,
        "passed": passed, "refined": refined, "refined_drop": refined_drop,
        "promotion": promo, "market_regime": regime,
        "mainline_intel": {
            "mainlines": len(intel.get("mainlines", [])) if intel else None,
            "counter_pool": len(intel.get("counter_pool", [])) if intel else None,
        } if intel else None,
        "sources": [ls_path.name, pk_path.name, ld_path.name, "本地日线缓存", "益盟板块成分"],
    }


def render_report(res: Dict[str, Any]) -> str:
    as_of = res["as_of"]
    rows = res["rows"]
    fb = res["first_board"]
    passed = res["passed"]
    promo = res["promotion"]
    regime = res["market_regime"] or {}
    ml = res["mainline_intel"]
    lines: List[str] = []
    lines.append(f"# 一进二战法复盘（{as_of}）\n")
    lines.append(f"> 生成时间：{pd.Timestamp.now():%Y-%m-%d %H:%M}｜角色：只读战法分析层（不改 gain4_pick.py 选股核心）\n")
    snap = load_snapshot(as_of)
    src_line = ("Tushare daily_basic(limit_status)、东方财富妙想涨停专题/连续涨停天数、本地日线缓存、益盟板块成分"
                if not snap else
                f"东方财富妙想涨停专题/批量行情 T+0 快照（采集于 {snap['generated_at']}，Tushare 当日日线未入库）、本地历史日线缓存、益盟板块成分")
    lines.append(f"> 数据源：{src_line}\n")

    lines.append("## 一、涨停全景与情绪档位\n")
    lu_cnt = len(rows)
    yizi_cnt = sum(r["is_yizi"] for r in rows)
    st_cnt = sum(r["is_st"] for r in rows)
    fb_cnt = len(fb)
    lian_cnt = len([r for r in rows if not r["is_st"] and not r["first_board"]])
    lines.append(f"- 官方涨停（limit_status=2/3）：**{lu_cnt} 只**；其中一字板 {yizi_cnt} 只、ST {st_cnt} 只、非ST首板 {fb_cnt} 只、非ST连板 {lian_cnt} 只。")
    lines.append(f"- 大盘档位：{regime.get('regime_label', '未知')}（全A上涨占比 {regime.get('up_ratio')}）"
                 f"；{regime.get('position_note', '')}。")
    lines.append(f"- 连板晋级率：{promo['prev_date']} 涨停 {promo['prev_limit_count']} 只 → {as_of} 晋级 "
                 f"{promo['promoted_count']} 只 = **{promo['rate']*100:.2f}%**（近20日均值 {promo['window20_avg']*100:.2f}%，"
                 f"风控线 {PROMOTION_RISK_LINE*100:.0f}%）；{'已触发降仓/空仓纪律' if promo['risk_on'] else '未触发'}。")
    if ml:
        lines.append(f"- 主线校验：有效主线 {ml['mainlines']} 条、逆势观察池 {ml['counter_pool']} 条（来源：短线主线情报复盘）。")
    lines.append("")

    lines.append("## 二、全量涨停清单（按连板天数、流通市值）\n")
    lines.append("| 代码 | 名称 | 板位 | 收盘 | 涨幅% | 流通市值(亿) | 换手% | 半年涨停 | 一年最高连板 | 共振板块(只) | 首封时间 | 封单 | 炸板 | 一字 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in sorted(rows, key=lambda x: (-x["limit_days"], x["float_mv_yi"])):
        pk = r["pankou"] or {}
        lines.append(
            f"| {r['code']} | {r['name']} | {r['limit_days']}板{'·首板' if r['first_board'] else ''} | "
            f"{r['close']:.2f} | {r['pct_chg']:.2f} | {r['float_mv_yi']:.1f} | {r['turnover']:.2f} | "
            f"{r['half_limit_ups']} | {r['year_max_streak']} | {r['resonance']}({r['hot_board'] or '-'}) | "
            f"{pk.get('first_time', '未覆盖')} | {pk.get('fd_amount', '未覆盖')} | "
            f"{pk.get('open_times', '未覆盖')} | {'是' if r['is_yizi'] else '否'} |")
    lines.append("")
    pk_cov = sum(1 for r in rows if r["pankou_covered"])
    pk_file = INTEL_DIR / f"pankou_{as_of}.json"
    pk_note = ""
    if pk_file.exists():
        pk_note = str(json.loads(pk_file.read_text(encoding="utf-8")).get("source") or "")
    lines.append(f"> 备注：{pk_cov}/{len(rows)} 只覆盖东方财富首封时间/封单/炸板次数；"
                 f"其余 {len(rows) - pk_cov} 只盘口三字段未接入，表内标「未覆盖」，不以日线反推。"
                 + (f"盘口来源：{pk_note}。" if pk_note else "") + "\n")

    lines.append(f"## 三、盘后五步筛选（仅首板非ST，起点 {len(fb)} 只）\n")
    lines.append("| 代码 | 名称 | ①市值≤300亿 | ②股价≤30元 | ③半年涨停≥3 | ④板块联动≥2 | ⑤一年无四连板 | 结论 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in fb:
        cells = [f"{'✓' if c['pass'] else '✗'} {c['value']}" for c in r["checks"]]
        lines.append(f"| {r['code']} | {r['name']} | " + " | ".join(cells) +
                     f" | {'**保留**' if r['five_step_pass'] else '剔除'} |")
    lines.append("")
    lines.append(f"五步全过：**{len(passed)} 只**"
                 + (f"（{'、'.join(r['code'] + ' ' + r['name'] for r in passed)}）" if passed else "（无）") + "。\n")

    lines.append("## 四、封板形态与筹码换手复核\n")
    lines.append("| 代码 | 名称 | 一字 | 首封时间/形态 | 炸板 | 封单 | 量比(1日/5日) | 换手% | 低开洗盘 | seal_proxy |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for r in fb:
        s = r["seal"]
        lines.append(
            f"| {r['code']} | {r['name']} | {'是' if s['is_yizi'] else '否'} | "
            f"{s['first_time']} · {s['seal_time_note']} | {s['open_times'] if s['open_times'] is not None else '未覆盖'} | "
            f"{s['fd_amount']} | {s['vol_ratio_1d']}/{s['vol_ratio_5d']} | {r['turnover']:.2f} | "
            f"{'是' if s['wash'] else '否'} | {s['seal_proxy']} |")
    lines.append("")
    lines.append("> 封单仅代表封板决心，量能与换手才是强弱分水岭；量比(1日)=当日成交量/前一日成交量，"
                 "量比(5日)=当日成交量/前5日均量。低开洗盘＝开盘低于昨收且日内振幅≥5%。\n")
    lines.append("### 封板换手二次收敛（五步保留 → 次日观察池）\n")
    lines.append(f"剔除标准：首封晚于10:30或未覆盖、炸板>{MAX_OPEN_TIMES}次、首板量能<前日{MIN_VOL_RATIO_1D}倍、"
                 f"换手<{MIN_TURNOVER:.0f}%。\n")
    lines.append("| 代码 | 名称 | 首封 | 炸板 | 量比(1日) | 换手% | 低开洗盘 | 归类 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in res["refined"]:
        s = r["seal"]
        lines.append(f"| {r['code']} | {r['name']} | {s['first_time']} | {s['open_times']} | "
                     f"{s['vol_ratio_1d']} | {r['turnover']:.2f} | {'是' if s['wash'] else '否'} | "
                     f"{'充分洗盘换手' if s['wash'] else '早盘快速封板'} |")
    lines.append("")
    for d in res["refined_drop"]:
        lines.append(f"- 剔除 {d['code']} {d['name']}：" + "；".join(d["reasons"]))
    lines.append("")
    lines.append(f"收敛后次日人工观察池：**{len(res['refined'])} 只**"
                 + (f"（{'、'.join(r['code'] + ' ' + r['name'] for r in res['refined'])}）"
                    if res["refined"] else "（无）") + "。\n")

    nxt_raw = next_trading_day(as_of)
    nxt = pd.Timestamp(nxt_raw)
    nxt_str = f"{nxt.year}-{nxt.month:02d}-{nxt.day:02d} 周{'一二三四五六日'[nxt.weekday()]}（交易日历）"
    lines.append(f"## 五、次日（{nxt_str}）集合竞价确认标准（待 09:25 实测）\n")
    lines.append(f"- 截至当前，{nxt_str} 集合竞价数据尚未产生，以下为待验证标准，不预判结果。")
    lines.append(f"- 一进二合理高开区间：**{BID_OPEN_MIN}%~{BID_OPEN_MAX}%**；"
                 f"竞价量占前一日成交量 **{BID_VOL_MIN}%~{BID_VOL_MAX}%** 为健康；"
                 f"**>{BID_VOL_BLOWOFF}% 属爆量，按规则直接放弃**。")
    lines.append("- 竞价阶段不直接满仓；须等开盘分时量能≥首板拉升量能，核心确认点在封死涨停瞬间；"
                 f"单票仓位上限 **{MAX_SINGLE_POSITION*100:.0f}%**。")
    lines.append("- 三种应对（规则复述，非买卖指令）：被动成交观察回封；大单砸开且全天无法回封→次日无条件止损；"
                 "次日直接低开→接力资金缺席，严格止损。\n")

    lines.append("## 六、风控与复盘小结\n")
    avg_txt = f"，近20日均值 {promo['window20_avg']*100:.2f}%" if promo.get("window20_avg") is not None else ""
    lines.append(f"- 连板晋级率 {promo['rate']*100:.2f}%（{promo['prev_date']} 涨停 {promo['prev_limit_count']} 只 → "
                 + f"{as_of} 晋级 {promo['promoted_count']} 只{avg_txt}，"
                 + ("低于 10% 风控线" if promo["risk_on"] else "未低于 10% 风控线")
                 + f"）；大盘 {regime.get('regime_label', '未知')} 档；有效主线 {ml['mainlines'] if ml else '未知'} 条。")
    hot_boards = sorted({r["hot_board"] for r in res["refined"] if r["hot_board"]})
    if ml:
        lines.append(f"- 主线交叉校验：观察池共振板块为 {'、'.join(hot_boards) if hot_boards else '无'}；"
                     f"当日主线情报有效主线 {ml['mainlines']} 条、逆势观察池 {ml['counter_pool']} 条"
                     f"（详见 `output/短线主线情报复盘_{as_of}.md`）。板块联动成立 ≠ 主线成立，"
                     "仅同时满足持续资金流入与公开催化的板块认定为有效主线。")
    else:
        lines.append(f"- 主线交叉校验：观察池共振板块为 {'、'.join(hot_boards) if hot_boards else '无'}；"
                     f"当日主线情报缓存 `var/mainline_intel/intel_{as_of}.json` 未生成，待补后交叉复核。")
    risk_text = ("连板晋级率低于 10% 风控线，按战法应全面降仓甚至空仓" if promo["risk_on"]
                 else "连板晋级率未低于 10% 风控线，但仍须结合大盘档位与主线有效性控制出手")
    lines.append(f"- 结论：{risk_text}；大盘 {regime.get('regime_label', '未知')} 档、"
                 f"有效主线 {ml['mainlines'] if ml else '未知'} 条，"
                 f"收敛后的 {len(res['refined'])} 只仅作盘后研究记录，不进入次日 4% 自动出票列表，不输出买卖指令。")
    missing_pk = sum(1 for r in rows if not r["pankou_covered"])
    lines.append(f"- 数据缺口：{missing_pk}/{len(rows)} 只涨停的首封时间/封单额/炸板次数在可用接口未覆盖；"
                 "已如实标注，待补 L2/盘口数据源后复核。")
    return "\n".join(lines) + "\n"


def run_analyze(as_of: str):
    """生成当日一进二复盘、观察池摘要，并登记研究台账。"""
    res = analyze(as_of)
    text = render_report(res)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"一进二复盘_{as_of}.md"
    path.write_text(text, encoding="utf-8")
    summary = {k: v for k, v in res.items()
               if k not in ("rows", "first_board", "passed", "refined", "refined_drop")}
    summary["first_board_count"] = len(res["first_board"])
    summary["five_step_pass_codes"] = [r["code"] + " " + r["name"] for r in res["passed"]]
    summary["refined_codes"] = [r["code"] + " " + r["name"] for r in res["refined"]]
    (INTEL_DIR / f"analysis_{as_of}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    update_ledger(pick_date=as_of, analysis_summary=summary)
    return res, summary, path


def run_verify(verify_date: str, pick_date: Optional[str] = None):
    """验证前一日观察池在 verify_date 的实际表现，并写入台账修正记录。"""
    prev = pick_date or prev_trading_day(verify_date)
    if not prev or not (INTEL_DIR / f"analysis_{prev}.json").exists():
        print(f"跳过验证：{verify_date} 的前一交易日观察池不存在（prev={prev}）")
        return None
    v = verify_pool(prev, verify_date)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / f"一进二验证_{verify_date}.md").write_text(render_verification(v), encoding="utf-8")
    (INTEL_DIR / f"verification_{verify_date}.json").write_text(
        json.dumps(v, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    ledger = update_ledger(pick_date=prev, verify_date=verify_date, verify=v)
    rev = next((s.get("revision") for s in ledger["sessions"] if s["pick_date"] == prev), {})
    m = v["metrics"]
    print(f"验证 {prev} 观察池 {m['pool_size']} 只 → {verify_date}：晋级 {m['promoted_count']}、"
          f"高开区间命中 {m['in_open_range_rate']}、收盘均值 {m['avg_close_gain']}%｜"
          f"修正：{rev.get('action')}（累计样本 {rev.get('sample_total')}）")
    return v


def main() -> None:
    ap = argparse.ArgumentParser(description="一进二战法研究与逐日验证（只读）")
    ap.add_argument("--mode", choices=["analyze", "verify", "daily", "snapshot"], default="daily")
    ap.add_argument("--as-of", default=None, help="交易日 YYYYMMDD；daily/verify 默认为最新交易日")
    args = ap.parse_args()

    if args.mode == "snapshot":
        as_of = args.as_of or max(p.stem for p in RAW_DIR.glob("*.parquet"))
        snap = collect_snapshot(as_of)
        pk = json.loads((INTEL_DIR / f"pankou_{as_of}.json").read_text(encoding="utf-8"))
        print(f"盘口快照：{as_of}｜涨停 {len(snap['limit_status'])}｜盘口覆盖 {len(pk['items'])}｜"
              f"炸板记录 {sum(1 for x in pk['items'] if x['open_times'] > 0)}｜"
              f"全A上涨占比 {snap['market_breadth'].get('up_ratio')}")
        return

    if args.mode == "daily":
        as_of = args.as_of or max(p.stem for p in RAW_DIR.glob("*.parquet"))
        if not (RAW_DIR / f"{as_of}.parquet").exists() and load_snapshot(as_of) is None:
            collect_snapshot(as_of)
        run_verify(as_of)
        res, _, path = run_analyze(as_of)
        print(f"当日复盘：{path}｜涨停 {len(res['rows'])}｜首板非ST {len(res['first_board'])}｜"
              f"五步通过 {len(res['passed'])}｜观察池 {len(res['refined'])}｜"
              f"晋级率 {res['promotion']['rate']}｜大盘 "
              f"{res['market_regime'].get('regime_label') if res['market_regime'] else '未知'}")
        return

    as_of = args.as_of or "20261225"
    if args.mode == "verify":
        run_verify(as_of)
        return

    _, _, path = run_analyze(as_of)
    print(path)


if __name__ == "__main__":
    main()
