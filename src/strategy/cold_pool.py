"""冷门低价股池与每日个股档案（只读研究层，不改 gain4_pick.py 选股核心）。

背景：系统既有 src/data/screening_filter.py 把「银行/证券/保险」列为冷门排除项。
本模块独立建立一个 4-15 元冷门池，逐交易日积累个股档案与次日表现，
用于一个月后实证检验「冷门排除」是否合理，以及冷门股是否存在独立规律。

数据来源与口径（全部可追溯，不臆造缺失字段）：
- 本地日线面板 var/factor_cache/raw/*.parquet（Tushare daily + daily_basic，2024-01 起）
- 本地股票基础 var/factor_cache/stock_basic.parquet（名称、行业、上市日）
- Tushare moneyflow（按交易日一次拉取，金额单位万元；资金口径与主选股情报层一致：
  main_net = 大单+超大单净额，不用 net_mf_amount 以避开符号口径差异）
- 本地 var/stock_news.json（个股利空避雷）
- 本地 var/mainline_intel/intel_<date>.json（当日大盘档位，只读引用）

不输出买卖指令，不参与次日 4% 自动出票排序。
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.factor.tushare_data import call_api

ROOT = Path(".")
CACHE_DIR = ROOT / "var" / "cold_pool"
DAILY_DIR = CACHE_DIR / "daily"
VERIFY_DIR = CACHE_DIR / "verify"
FUNDS_DIR = CACHE_DIR / "funds"
OUTPUT_DIR = ROOT / "output"

POOL_RULES: Dict[str, Any] = {
    "price_min": 4.0,
    "price_max": 15.0,
    "industries": ["银行", "证券", "保险", "多元金融"],
    "exclude_st": True,
    "min_bars": 60,
    "exclude_suspended": True,
    "fund_window_days": 15,
    "note": "对应 screening_filter 冷门排除的金融三板块，并纳入同属低关注度的多元金融；价格带按收盘价判定",
}

REQUIRED_ARCHIVE_FIELDS = (
    "主力净额", "净额占比", "超大单/大单", "主买净额",
    "5日/15日净流入", "连续净流入天数", "摘帽属性",
)
UNAVAILABLE_FIELDS = ("主买净额", "摘帽属性")  # 当前数据源无 L2 主买口径与摘帽标签
MONTHLY_MIN_SESSIONS = 20  # 约一个月交易日，达标才输出月度评估结论
DISCLAIMER = (
    "> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标"
    "独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。"
)

_PANEL_CACHE: Optional[pd.DataFrame] = None
_BASIC_CACHE: Optional[pd.DataFrame] = None


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def load_panel() -> pd.DataFrame:
    """加载本地全量日线面板（带模块级缓存，避免重复读盘）。"""
    global _PANEL_CACHE
    if _PANEL_CACHE is None:
        files = sorted((ROOT / "var" / "factor_cache" / "raw").glob("*.parquet"))
        if not files:
            raise FileNotFoundError("本地日线缓存为空：var/factor_cache/raw/*.parquet")
        _PANEL_CACHE = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
        _PANEL_CACHE = _PANEL_CACHE.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    return _PANEL_CACHE


def load_basic() -> pd.DataFrame:
    global _BASIC_CACHE
    if _BASIC_CACHE is None:
        _BASIC_CACHE = pd.read_parquet(ROOT / "var" / "factor_cache" / "stock_basic.parquet")
    return _BASIC_CACHE


def trade_dates(panel: pd.DataFrame) -> List[str]:
    return sorted(panel["trade_date"].astype(str).unique().tolist())


def resolve_as_of(panel: pd.DataFrame, as_of: Optional[str]) -> Tuple[str, str]:
    """返回 (请求日期, 实际有数据的交易日)；休市日顺延到最近交易日并显式标注。"""
    dates = trade_dates(panel)
    req = str(as_of or dates[-1])
    if req in dates:
        return req, req
    earlier = [d for d in dates if d <= req]
    actual = earlier[-1] if earlier else dates[0]
    return req, actual


def select_pool(panel: pd.DataFrame, basic: pd.DataFrame, as_of: str,
                rules: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """按价格带 + 冷门行业 + 非ST + 上市足够久 + 非停牌筛出当日股票池（纯函数）。"""
    r = rules or POOL_RULES
    day = panel[panel["trade_date"].astype(str) == as_of]
    if day.empty:
        return []
    bars = panel[panel["trade_date"].astype(str) <= as_of].groupby("ts_code").size()
    m = day.merge(basic[["ts_code", "name", "industry", "market", "list_date"]],
                  on="ts_code", how="left")
    name = m["name"].fillna("")
    industry = m["industry"].fillna("")
    ok = (m["close"].between(r["price_min"], r["price_max"])
          & industry.isin(r["industries"])
          & (bars.reindex(m["ts_code"]).fillna(0).values >= r["min_bars"]))
    if r["exclude_st"]:
        ok &= ~name.str.upper().str.contains("ST|退", regex=True)
    if r["exclude_suspended"]:
        ok &= m["vol"].fillna(0) > 0
    out = m.loc[ok, ["ts_code", "name", "industry", "market", "close", "pre_close",
                     "pct_chg", "vol", "amount", "turnover_rate", "pe_ttm", "pb",
                     "total_mv", "circ_mv"]].copy()
    out = out.sort_values(["industry", "ts_code"])
    return out.to_dict(orient="records")


def technical_snapshot(panel: pd.DataFrame, as_of: str, codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """从历史日线计算每只票的均线、区间涨跌、60日位置与量比（纯函数）。"""
    code6 = panel["ts_code"].str.split(".").str[0]
    sub = panel[(panel["trade_date"].astype(str) <= as_of) & code6.isin(set(codes))].copy()
    sub["code6"] = sub["ts_code"].str.split(".").str[0]
    out: Dict[str, Dict[str, Any]] = {}
    for code, g in sub.groupby("code6"):
        g = g.sort_values("trade_date")
        close = g["close"].astype(float).reset_index(drop=True)
        vol = g["vol"].astype(float).reset_index(drop=True)
        last = float(close.iloc[-1])
        info: Dict[str, Any] = {"bars": len(close)}
        for n in (5, 10, 20, 60):
            if len(close) >= n:
                info[f"ma{n}"] = round(float(close.tail(n).mean()), 3)
        for n in (5, 20, 60):
            if len(close) > n:
                base = float(close.iloc[-1 - n])
                info[f"chg_{n}d_pct"] = round((last - base) / base * 100, 2) if base else None
        if len(close) >= 60:
            hi, lo = float(close.tail(60).max()), float(close.tail(60).min())
            info["high_60d"] = round(hi, 3)
            info["low_60d"] = round(lo, 3)
            info["pos_in_60d"] = round((last - lo) / (hi - lo) * 100, 1) if hi > lo else None
        if len(vol) >= 21:
            avg20 = float(vol.iloc[-21:-1].mean())
            info["vol_ratio_20d"] = round(float(vol.iloc[-1]) / avg20, 2) if avg20 else None
        out[code] = info
    return out


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def fetch_funds(dates: List[str], codes: List[str], force: bool = False) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """按交易日拉取全市场 moneyflow，仅保留池内标的，并缓存到本地。

    金额统一换算为万元；main_net = (buy_lg + buy_elg) - (sell_lg + sell_elg)。
    与东方财富口径一致，避免 Tushare net_mf_amount 符号口径差异（详见主线情报层校验）。
    """
    code_set = set(codes)
    result: Dict[str, Dict[str, Dict[str, Any]]] = {}
    fields = ("ts_code,buy_sm_amount,sell_sm_amount,buy_md_amount,sell_md_amount,"
              "buy_lg_amount,sell_lg_amount,buy_elg_amount,sell_elg_amount")
    for d in dates:
        cache_path = FUNDS_DIR / f"{d}.json"
        cached = None if force else _read_json(cache_path, None)
        if cached is not None:
            result[d] = cached
            continue
        try:
            df = call_api("moneyflow", {"trade_date": d}, fields, retries=3)
        except Exception:
            result[d] = {}
            continue
        if df.empty:
            result[d] = {}
            _write_json(cache_path, {})
            continue
        df["code6"] = df["ts_code"].str.split(".").str[0]
        df = df[df["code6"].isin(code_set)]
        day_map: Dict[str, Dict[str, Any]] = {}
        for row in df.itertuples(index=False):
            elg = _num(row.buy_elg_amount) - _num(row.sell_elg_amount)
            lg = _num(row.buy_lg_amount) - _num(row.sell_lg_amount)
            day_map[row.code6] = {
                "elg_net_wan": round(elg, 2),
                "lg_net_wan": round(lg, 2),
                "main_net_wan": round(elg + lg, 2),
            }
        result[d] = day_map
        _write_json(cache_path, day_map)
    return result


def aggregate_funds(funds: Dict[str, Dict[str, Dict[str, Any]]], dates: List[str],
                    codes: List[str], amount_wan_by_code: Dict[str, float]) -> Dict[str, Dict[str, Any]]:
    """把逐日资金汇总成当日档案字段：5/15日净流入、连续净流入天数、净额占比。"""
    out: Dict[str, Dict[str, Any]] = {}
    seq_dates = [d for d in dates if d in funds]
    for code in codes:
        seq = [funds.get(d, {}).get(code, {}).get("main_net_wan", 0.0) for d in seq_dates]
        consec = 0
        for v in reversed(seq):
            if v > 0:
                consec += 1
            else:
                break
        last = funds.get(dates[-1], {}).get(code, {})
        amt = amount_wan_by_code.get(code) or 0.0
        out[code] = {
            "elg_net_wan": last.get("elg_net_wan"),
            "lg_net_wan": last.get("lg_net_wan"),
            "main_net_wan": last.get("main_net_wan"),
            "main_net_ratio": round(last["main_net_wan"] / amt * 100, 2)
            if (last.get("main_net_wan") is not None and amt > 0) else None,
            "net_5d_wan": round(sum(seq[-5:]), 2) if seq else None,
            "net_15d_wan": round(sum(seq[-15:]), 2) if seq else None,
            "consecutive_days": consec if seq else None,
            "main_buy_net_wan": None,  # L2 主买口径当前数据源不覆盖
        }
    return out


def load_negatives(as_of: str) -> List[Dict[str, Any]]:
    """从本地 stock_news.json 汇总截至 as_of 最近一份报告中的个股利空。"""
    news = _read_json(ROOT / "var" / "stock_news.json", []) or []
    if isinstance(news, dict):
        news = [news]
    items = [x for x in news if str(x.get("date", "")).replace("-", "") <= as_of]
    if not items:
        return []
    latest = items[-1]
    return [x for x in (latest.get("negatives") or []) if str(x.get("code"))]


def load_regime(as_of: str) -> Dict[str, Any]:
    """只读引用主线情报层的当日大盘档位缓存，不重算、不干预闸门。"""
    intel = _read_json(ROOT / "var" / "mainline_intel" / f"intel_{as_of}.json", {})
    return intel.get("regime") or {}


def build_daily_archive(as_of: str, with_funds: bool = True) -> Dict[str, Any]:
    """为当日冷门池逐只建立档案并落盘；返回档案汇总。"""
    panel = load_panel()
    basic = load_basic()
    req, actual = resolve_as_of(panel, as_of)
    dates = trade_dates(panel)
    idx = dates.index(actual)
    pool = select_pool(panel, basic, actual)
    codes = [r["ts_code"].split(".")[0] for r in pool]
    tech = technical_snapshot(panel, actual, codes)
    negatives = load_negatives(actual)
    neg_by_code: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for n in negatives:
        neg_by_code[str(n["code"])].append(n)

    funds: Dict[str, Dict[str, Dict[str, Any]]] = {}
    agg: Dict[str, Dict[str, Any]] = {}
    if with_funds and codes:
        win = dates[max(0, idx - POOL_RULES["fund_window_days"] + 1): idx + 1]
        funds = fetch_funds(win, codes)
        amount_wan = {r["ts_code"].split(".")[0]: _num(r["amount"]) / 10.0 for r in pool}
        agg = aggregate_funds(funds, win, codes, amount_wan)

    records: List[Dict[str, Any]] = []
    for r in pool:
        code = r["ts_code"].split(".")[0]
        f = agg.get(code, {})
        negs = neg_by_code.get(code, [])
        missing = [k for k in REQUIRED_ARCHIVE_FIELDS
                   if (k in UNAVAILABLE_FIELDS
                       or f.get("main_net_wan") is None
                       or f.get("main_net_ratio") is None)]
        records.append({
            "code": code,
            "ts_code": r["ts_code"],
            "name": r["name"],
            "industry": r["industry"],
            "quote": {
                "close": round(float(r["close"]), 3),
                "pre_close": round(float(r["pre_close"]), 3),
                "pct_chg": round(float(r["pct_chg"]), 2),
                "amount_wan": round(_num(r["amount"]) / 10.0, 2),
                "turnover_rate": round(float(r["turnover_rate"]), 3)
                if pd.notna(r["turnover_rate"]) else None,
            },
            "valuation": {
                "pe_ttm": round(float(r["pe_ttm"]), 2) if pd.notna(r["pe_ttm"]) else None,
                "pb": round(float(r["pb"]), 3) if pd.notna(r["pb"]) else None,
                "circ_mv_yi": round(_num(r["circ_mv"]) / 1e4, 2),
                "total_mv_yi": round(_num(r["total_mv"]) / 1e4, 2),
            },
            "technical": tech.get(code, {}),
            "funds": f,
            "events": {"negative_count": len(negs), "negatives": negs[:5]},
            "st_remove_tag": None,
            "missing_fields": missing,
        })

    archive = {
        "requested_as_of": req,
        "as_of": actual,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "rules": POOL_RULES,
        "market_regime": load_regime(actual),
        "pool_size": len(records),
        "sources": [
            "var/factor_cache/raw/*.parquet（Tushare daily/daily_basic 日线面板）",
            "var/factor_cache/stock_basic.parquet（股票名称/行业）",
            "Tushare moneyflow（大单+超大单净额）" if with_funds else "未调用资金接口",
            "var/stock_news.json（个股利空）",
            "var/mainline_intel/intel_<date>.json（大盘档位，只读）",
        ],
        "records": records,
    }
    _write_json(DAILY_DIR / f"{actual}.json", archive)
    return archive


def verify_pool_performance(panel: pd.DataFrame, as_of: str,
                            prev_archive: Dict[str, Any]) -> Dict[str, Any]:
    """用本地日线验证前一日档案池在 as_of 的次日表现（纯函数，不臆造竞价量）。"""
    dates = trade_dates(panel)
    if as_of not in dates:
        return {"as_of": as_of, "status": "非交易日", "items": []}
    idx = dates.index(as_of)
    prev_date = dates[idx - 1] if idx > 0 else None
    if prev_date != prev_archive.get("as_of"):
        return {"as_of": as_of, "status": "前一日档案不连续", "prev_archive_date": prev_archive.get("as_of"),
                "items": []}
    day = panel[panel["trade_date"].astype(str) == as_of].set_index("ts_code")
    items: List[Dict[str, Any]] = []
    for rec in prev_archive.get("records", []):
        ts = rec["ts_code"]
        if ts not in day.index:
            continue
        row = day.loc[ts]
        prev_close = float(rec["quote"]["close"])
        op, hi, cl = float(row["open"]), float(row["high"]), float(row["close"])
        items.append({
            "code": rec["code"], "name": rec["name"], "industry": rec["industry"],
            "open_gap_pct": round((op / prev_close - 1) * 100, 2) if prev_close else None,
            "high_pct": round((hi / prev_close - 1) * 100, 2) if prev_close else None,
            "close_pct": round((cl / prev_close - 1) * 100, 2) if prev_close else None,
            "reach_4pct": bool(prev_close and (hi / prev_close - 1) >= 0.04),
            "close_pos": bool(prev_close and cl >= prev_close),
            "main_net_wan": (rec.get("funds") or {}).get("main_net_wan"),
            "consecutive_days": (rec.get("funds") or {}).get("consecutive_days"),
        })
    hit = sum(1 for x in items if x["reach_4pct"])
    pos = sum(1 for x in items if x["close_pos"])
    return {
        "as_of": as_of, "prev_as_of": prev_date, "status": "verified", "size": len(items),
        "high_reach_4pct_count": hit,
        "high_reach_4pct_rate": round(hit / len(items) * 100, 2) if items else None,
        "close_not_negative_rate": round(pos / len(items) * 100, 2) if items else None,
        "avg_open_gap_pct": round(sum(x["open_gap_pct"] or 0 for x in items) / len(items), 2) if items else None,
        "avg_close_pct": round(sum(x["close_pct"] or 0 for x in items) / len(items), 2) if items else None,
        "auction_volume_note": "集合竞价成交量当前数据源不覆盖，不臆测爆量判定",
        "items": items,
    }


def build_baseline(panel: pd.DataFrame, basic: pd.DataFrame, as_of: str,
                   window: int = 20) -> Dict[str, Any]:
    """用历史同口径池统计近 window 个交易日的次日表现，作为一个月积累的对照基线。"""
    dates = trade_dates(panel)
    idx = dates.index(as_of)
    start = max(1, idx - window)
    sessions: List[Dict[str, Any]] = []
    for i in range(start, idx + 1):
        d, nxt = dates[i], dates[i + 1] if i + 1 < len(dates) else None
        pool = select_pool(panel, basic, d)
        if not pool or not nxt:
            continue
        day_next = panel[panel["trade_date"].astype(str) == nxt].set_index("ts_code")
        hits, pos, gaps, closes, by_ind = 0, 0, [], [], defaultdict(lambda: [0, 0])
        for r in pool:
            ts = r["ts_code"]
            if ts not in day_next.index:
                continue
            row = day_next.loc[ts]
            pc = float(r["close"])
            if pc <= 0:
                continue
            op, hi, cl = float(row["open"]), float(row["high"]), float(row["close"])
            gaps.append((op / pc - 1) * 100)
            closes.append((cl / pc - 1) * 100)
            hit = (hi / pc - 1) >= 0.04
            hits += int(hit)
            pos += int(cl >= pc)
            by_ind[r["industry"]][0] += int(hit)
            by_ind[r["industry"]][1] += 1
        sessions.append({
            "date": d, "next_date": nxt, "pool_size": len(pool),
            "high_reach_4pct_rate": round(hits / len(pool) * 100, 2),
            "close_not_negative_rate": round(pos / len(pool) * 100, 2),
            "avg_open_gap_pct": round(sum(gaps) / len(gaps), 2) if gaps else None,
            "avg_close_pct": round(sum(closes) / len(closes), 2) if closes else None,
        })
    n = len(sessions)
    tot = sum(s["pool_size"] for s in sessions)
    hit_tot = sum(s["high_reach_4pct_rate"] * s["pool_size"] / 100 for s in sessions)
    return {
        "as_of": as_of, "window_sessions": n, "total_stock_days": tot,
        "avg_high_reach_4pct_rate": round(hit_tot / tot * 100, 2) if tot else None,
        "avg_close_not_negative_rate": round(
            sum(s["close_not_negative_rate"] * s["pool_size"] for s in sessions) / tot, 2) if tot else None,
        "avg_open_gap_pct": round(sum(s["avg_open_gap_pct"] or 0 for s in sessions) / n, 2) if n else None,
        "avg_close_pct": round(sum(s["avg_close_pct"] or 0 for s in sessions) / n, 2) if n else None,
        "sessions": sessions,
        "note": "历史同口径基线：按当日收盘价入选的 4-15 元冷门金融池，统计次日最高价≥4%与收盘不亏比例；非预测",
    }


def update_ledger(archive: Dict[str, Any], verify: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """维护累计建档台账；仅记录证据，不自动改任何选股参数。"""
    path = CACHE_DIR / "ledger.json"
    ledger = _read_json(path, {"created_at": datetime.now().isoformat(timespec="seconds"),
                               "rules": POOL_RULES, "sessions": []})
    ledger["rules"] = POOL_RULES
    sessions = ledger.setdefault("sessions", [])
    d = archive["as_of"]
    entry = {
        "date": d, "pool_size": archive["pool_size"],
        "regime": (archive.get("market_regime") or {}).get("regime_label"),
        "missing_unavailable_fields": list(UNAVAILABLE_FIELDS),
        "negative_stocks": [r["code"] for r in archive["records"] if r["events"]["negative_count"] > 0],
        "verify_next_day": None,
    }
    sessions[:] = [s for s in sessions if s.get("date") != d]
    sessions.append(entry)
    sessions.sort(key=lambda x: x["date"])
    if verify and verify.get("status") == "verified":
        prev = [s for s in sessions if s.get("date") == verify.get("prev_as_of")]
        if prev:
            prev[0]["verify_next_day"] = {
                "size": verify["size"],
                "high_reach_4pct_rate": verify["high_reach_4pct_rate"],
                "close_not_negative_rate": verify["close_not_negative_rate"],
                "avg_open_gap_pct": verify["avg_open_gap_pct"],
                "avg_close_pct": verify["avg_close_pct"],
            }
    ledger["accumulated_sessions"] = len(sessions)
    ledger["monthly_ready"] = len(sessions) >= MONTHLY_MIN_SESSIONS
    ledger["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _write_json(path, ledger)
    return ledger


def monthly_assessment(ledger: Dict[str, Any], baseline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """积累满 MONTHLY_MIN_SESSIONS 个交易日后，汇总验证证据供系统完善参考。"""
    sessions = ledger.get("sessions", [])
    verified = [s for s in sessions if s.get("verify_next_day")]
    ready = len(sessions) >= MONTHLY_MIN_SESSIONS
    n = len(verified)
    tot = sum(v["verify_next_day"]["size"] for v in verified)
    hit = sum(v["verify_next_day"]["high_reach_4pct_rate"] * v["verify_next_day"]["size"] / 100
              for v in verified)
    pos = sum(v["verify_next_day"]["close_not_negative_rate"] * v["verify_next_day"]["size"] / 100
              for v in verified)
    return {
        "ready": ready,
        "accumulated_sessions": len(sessions),
        "required_sessions": MONTHLY_MIN_SESSIONS,
        "verified_sessions": n,
        "verified_stock_days": tot,
        "high_reach_4pct_rate": round(hit / tot * 100, 2) if tot else None,
        "close_not_negative_rate": round(pos / tot * 100, 2) if tot else None,
        "baseline_high_reach_4pct_rate": (baseline or {}).get("avg_high_reach_4pct_rate"),
        "conclusion": ("样本达标，可对照历史基线评估冷门排除规则" if ready
                       else f"样本不足：已积累 {len(sessions)}/{MONTHLY_MIN_SESSIONS} 个交易日，仅记录证据"),
    }


def render_daily_report(archive: Dict[str, Any], verify: Optional[Dict[str, Any]],
                        baseline: Optional[Dict[str, Any]],
                        assess: Optional[Dict[str, Any]]) -> str:
    d = archive["as_of"]
    recs = archive["records"]
    regime = archive.get("market_regime") or {}
    lines = [
        f"# 冷门池个股档案（{d}）",
        "",
        f"> 生成时间：{archive['generated_at']}｜角色：冷门池研究层（只读，不干预主选股）",
        f"> 来源：{'；'.join(archive['sources'])}",
        "",
        "## 一、池构建口径与大盘档位",
        "",
        f"- 价格带：{POOL_RULES['price_min']}~{POOL_RULES['price_max']} 元（收盘价）；"
        f"行业：{'、'.join(POOL_RULES['industries'])}；剔除 ST/退市、上市不足 {POOL_RULES['min_bars']} 交易日、停牌。",
        f"- 当日入选 **{archive['pool_size']} 只**；大盘档位：{regime.get('regime_label', '未取得档位缓存')}"
        + (f"（全A上涨占比 {regime['up_ratio']*100:.2f}%）" if regime.get("up_ratio") is not None else ""),
        "- 与主选股关系：本池对应 `screening_filter.py` 冷门排除范围，独立建档积累证据，不进入次日 4% 出票列表。",
        "",
    ]
    if verify:
        lines += [
            "## 二、前一日观察池次日验证",
            "",
        ]
        if verify.get("status") == "verified":
            lines += [
                f"- 验证 {verify['prev_as_of']} → {verify['as_of']}，样本 {verify['size']} 只："
                f"盘中最高≥4% 命中率 **{verify['high_reach_4pct_rate']}%**，"
                f"收盘不亏率 **{verify['close_not_negative_rate']}%**，"
                f"平均高开 {verify['avg_open_gap_pct']}%，平均收盘 {verify['avg_close_pct']}%。",
                f"- {verify['auction_volume_note']}。",
            ]
            top = sorted(verify["items"], key=lambda x: -(x["high_pct"] or -999))[:5]
            if top:
                lines.append("- 涨幅前 5：" + "、".join(
                    f"{x['code']} {x['name']}({x['industry']}) 最高{x['high_pct']:+.2f}%/收盘{x['close_pct']:+.2f}%"
                    for x in top))
        else:
            lines.append(f"- 未验证：{verify.get('status')}（{verify.get('prev_archive_date', '无前一日档案')}）。")
        lines.append("")

    lines += [
        "## 三、当日个股档案清单",
        "",
        "字段口径：资金为 Tushare `moneyflow` 大单+超大单净额（万元，与东方财富口径一致）；"
        "`amount` 已换算万元；估值与行情来自本地日线面板。",
        "",
        "| 代码 | 名称 | 行业 | 收盘 | 涨跌% | 换手% | PB | 流通市值(亿) | 主力净额(万) | 净额占比% | 5日净流入(万) | 连流天数 | 60日位置% | 利空 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in recs:
        f = r["funds"]
        t = r["technical"]
        lines.append(
            f"| {r['code']} | {r['name']} | {r['industry']} | {r['quote']['close']:.2f} | "
            f"{r['quote']['pct_chg']:+.2f} | {r['quote']['turnover_rate'] if r['quote']['turnover_rate'] is not None else '-'} | "
            f"{r['valuation']['pb'] if r['valuation']['pb'] is not None else '-'} | "
            f"{r['valuation']['circ_mv_yi']:.1f} | "
            f"{f.get('main_net_wan') if f.get('main_net_wan') is not None else '-'} | "
            f"{f.get('main_net_ratio') if f.get('main_net_ratio') is not None else '-'} | "
            f"{f.get('net_5d_wan') if f.get('net_5d_wan') is not None else '-'} | "
            f"{f.get('consecutive_days') if f.get('consecutive_days') is not None else '-'} | "
            f"{t.get('pos_in_60d') if t.get('pos_in_60d') is not None else '-'} | "
            f"{r['events']['negative_count']} |"
        )
    lines += [
        "",
        "## 四、档案字段完整性校验",
        "",
        f"- 已具备：主力净额、净额占比、超大单/大单拆分、5日/15日净流入、连续净流入天数、行情/估值/技术画像、利空计数。",
        f"- 缺失：**{'、'.join(UNAVAILABLE_FIELDS)}**（当前数据源无 L2 主买口径与摘帽标签，已置空并标注，待补采）。",
        "",
    ]
    if baseline:
        lines += [
            "## 五、历史同口径基线（近 20 交易日）",
            "",
            f"- {baseline['window_sessions']} 个交易日、{baseline['total_stock_days']} 个股票日："
            f"盘中最高≥4% 平均命中率 **{baseline['avg_high_reach_4pct_rate']}%**，"
            f"收盘不亏率 **{baseline['avg_close_not_negative_rate']}%**，"
            f"平均高开 {baseline['avg_open_gap_pct']}%，平均收盘 {baseline['avg_close_pct']}%。",
            "- 基线按当日收盘价入选、次日盘中最高/收盘口径计算，仅用于对照，不构成收益预测。",
            "",
        ]
    if assess:
        lines += [
            "## 六、一个月积累进度",
            "",
            f"- {assess['conclusion']}；已验证 {assess['verified_sessions']} 场、"
            f"{assess['verified_stock_days']} 个股票日"
            + (f"，累计盘中≥4% {assess['high_reach_4pct_rate']}%、收盘不亏 {assess['close_not_negative_rate']}%。"
               if assess["high_reach_4pct_rate"] is not None else "。"),
            "- 纪律：只记录证据，不自动调整 `screening_filter.py` 或 `gain4_pick.py` 任何参数。",
            "",
        ]
    lines += [DISCLAIMER, ""]
    return "\n".join(lines)


def run_daily(as_of: str, with_funds: bool = True) -> Dict[str, Any]:
    panel = load_panel()
    basic = load_basic()
    req, actual = resolve_as_of(panel, as_of)
    dates = trade_dates(panel)
    idx = dates.index(actual)
    archive = build_daily_archive(actual, with_funds=with_funds)
    prev = _read_json(DAILY_DIR / f"{dates[idx - 1]}.json", None) if idx > 0 else None
    verify = verify_pool_performance(panel, actual, prev) if prev else None
    if verify and verify.get("status") == "verified":
        _write_json(VERIFY_DIR / f"{actual}.json", verify)
    baseline = build_baseline(panel, basic, actual)
    _write_json(CACHE_DIR / "baseline.json", baseline)
    ledger = update_ledger(archive, verify)
    assess = monthly_assessment(ledger, baseline)
    report = render_daily_report(archive, verify, baseline, assess)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"冷门池个股档案_{actual}.md"
    path.write_text(report, encoding="utf-8")
    if assess["ready"]:
        assess_path = OUTPUT_DIR / f"冷门池月度评估_{actual}.md"
        assess_path.write_text(
            f"# 冷门池月度评估（{actual}）\n\n"
            + json.dumps(assess, ensure_ascii=False, indent=2)
            + f"\n\n{DISCLAIMER}\n", encoding="utf-8")
    return {"requested_as_of": req, "as_of": actual, "pool_size": archive["pool_size"],
            "verify": verify, "baseline": baseline, "assessment": assess, "report": str(path)}


def main() -> None:
    ap = argparse.ArgumentParser(description="冷门低价股池与每日个股档案（只读研究层）")
    ap.add_argument("--mode", choices=["daily", "baseline", "assess"], default="daily")
    ap.add_argument("--as-of", default="20261225")
    ap.add_argument("--no-funds", action="store_true", help="跳过 Tushare moneyflow 调用")
    args = ap.parse_args()
    if args.mode == "baseline":
        b = build_baseline(load_panel(), load_basic(), args.as_of)
        _write_json(CACHE_DIR / "baseline.json", b)
        print(f"基线 {b['window_sessions']} 场 / {b['total_stock_days']} 股票日 / "
              f"盘中≥4% {b['avg_high_reach_4pct_rate']}%")
        return
    if args.mode == "assess":
        a = monthly_assessment(_read_json(CACHE_DIR / "ledger.json", {"sessions": []}),
                               _read_json(CACHE_DIR / "baseline.json", None))
        print(json.dumps(a, ensure_ascii=False, indent=2))
        return
    res = run_daily(args.as_of, with_funds=not args.no_funds)
    print(f"报告：{res['report']}")
    print(f"池 {res['pool_size']} 只｜{res['assessment']['conclusion']}")


if __name__ == "__main__":
    main()
