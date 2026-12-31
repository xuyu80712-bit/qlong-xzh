# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 每日验证（T+1 10:00 卖出）+ 每日报告。

用户口径（2026-12-31）：
  出票日 trade_date 的推荐 → 次日（下一交易日）10:00 卖出。
  卖出价 = 次日 10:00 的实时价（腾讯 qt.gtimg.cn）；拿不到时退化为次日开盘价/收盘价，
  并在结果里标注 price_basis，绝不冒充 10:00 成交价。

  morning_927（9:27 出票）→ 次日 10:00 卖出
  tail_1430（14:30 出票）→ 次日 10:00 卖出

收益 = (卖出价 / 参考价 - 1) * 100
分类：hit(>=3%) / partial(0~3%) / miss(<0%)（阈值来自 rules.verify）
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from config import DAILY_DIR, VERIFY_DIR
from core import ledger
from data import next_trade_day, prev_trade_day, ts_query

SELL_TIME = "10:00"


def _daily_map(close_date: str) -> Dict[str, dict]:
    from core.data_tushare import fetch_daily_cached
    try:
        df = fetch_daily_cached(close_date)
    except Exception:
        return {}
    if df is None or getattr(df, "empty", True):
        return {}
    out = {}
    for _, r in df.iterrows():
        out[str(r["ts_code"])[:6]] = r.to_dict()
    return out


def _classify(ret: float, rules: Dict[str, Any]) -> str:
    v = (rules or {}).get("verify") or {}
    hit = float(v.get("hit_pct", 3.0))
    partial = float(v.get("partial_pct", 0.0))
    if ret >= hit:
        return "hit"
    if ret >= partial:
        return "partial"
    return "miss"


def _next_trade(td: str) -> Optional[str]:
    try:
        nd = next_trade_day(td)
        if nd:
            return nd
    except Exception:
        pass
    try:
        rows = ts_query("trade_cal", {"exchange": "SSE", "start_date": td,
                                      "end_date": "20271231", "is_open": "1"})
        cand = sorted(str(r["cal_date"]) for r in rows if str(r["cal_date"]) > td)
        return cand[0] if cand else None
    except Exception:
        return None


def _is_after_sell_time(verify_date: str) -> bool:
    """验证日是否已经过了 10:00（当天 10:00 之前不能验证，等 10:00 之后）。"""
    now = datetime.now()
    if now.strftime("%Y%m%d") != verify_date:
        return True
    return now.strftime("%H:%M") >= SELL_TIME


def _sell_price(code: str, verify_date: str, day_row: Optional[dict]) -> Dict[str, Any]:
    """次日 10:00 卖出价。优先腾讯实时（当日 10:00 之后），否则退化为日线收盘/开盘。"""
    from data.quotes import fetch_qt_quotes
    out: Dict[str, Any] = {"price": None, "basis": ""}
    if _is_after_sell_time(verify_date):
        try:
            q = fetch_qt_quotes([code]).get(code)
            if q and float(q.get("price") or 0) > 0 and str(q.get("name") or ""):
                out["price"] = float(q["price"])
                out["basis"] = f"腾讯实时价（{SELL_TIME} 后抓取）"
                return out
        except Exception:
            pass
    if day_row:
        close = float(day_row.get("close") or 0)
        openp = float(day_row.get("open") or 0)
        if close > 0:
            out["price"] = close
            out["basis"] = f"次日收盘价（{SELL_TIME} 实时价不可得，退化）"
            return out
        if openp > 0:
            out["price"] = openp
            out["basis"] = f"次日开盘价（{SELL_TIME} 实时价不可得，退化）"
    return out


def verify_pending(only_trade_date: Optional[str] = None,
                   allow_before_sell_time: bool = False) -> Dict[str, Any]:
    """验证 pending 记录（只处理已有次日数据的）。"""
    from config import rules as rules_mod
    rules = rules_mod.load_rules()
    pend = ledger.pending_codes()
    if only_trade_date:
        pend = [r for r in pend if r.get("trade_date") == only_trade_date]
    if not pend:
        return {"verified": 0, "batches": []}

    by_date: Dict[str, List[dict]] = {}
    for r in pend:
        by_date.setdefault(r["trade_date"], []).append(r)

    batches = []
    for td in sorted(by_date):
        recs = by_date[td]
        nd = _next_trade(td)
        if not nd:
            batches.append({"trade_date": td, "verify_date": None, "status": "no_next_day"})
            continue
        if not _is_after_sell_time(nd) and not allow_before_sell_time:
            batches.append({"trade_date": td, "verify_date": nd, "status": "awaiting",
                            "note": f"等待 {nd} {SELL_TIME} 卖出后验证"})
            continue
        day_map = _daily_map(nd)
        results = []
        for r in recs:
            row = day_map.get(r["code"])
            ref = float(r.get("ref_price") or 0)
            if ref <= 0:
                continue
            sp = _sell_price(r["code"], nd, row)
            if sp["price"] is None:
                continue
            sell = float(sp["price"])
            ret = (sell / ref - 1) * 100.0
            v = {
                "verify_date": nd,
                "sell_time": SELL_TIME,
                "sell_price": sell,
                "price_basis": sp["basis"],
                "next_close": float(row.get("close") or 0) if row else None,
                "next_open": float(row.get("open") or 0) if row else None,
                "next_high": float(row.get("high") or 0) if row else None,
                "next_low": float(row.get("low") or 0) if row else None,
                "ret_pct": round(ret, 2),
                "ret_close_pct": round(ret, 2),  # 兼容旧字段
                "result": _classify(ret, rules),
                "verified_at": datetime.now().isoformat(timespec="seconds"),
            }
            ledger.mark_verified(r["id"], v)
            results.append({"code": r["code"], "name": r.get("name"), "slot": r.get("slot"),
                            "ref_price": ref, **v})
        batches.append({"trade_date": td, "verify_date": nd, "results": results})
    return {"verified": sum(len(b.get("results") or []) for b in batches), "batches": batches}


def write_verify_report(batches: List[dict], day: Optional[str] = None) -> str:
    day = day or datetime.now().strftime("%Y%m%d")
    lines = [f"# LocModel 验证报告 {day}（次日 {SELL_TIME} 卖出）", ""]
    for b in batches:
        lines.append(f"## 出票日 {b['trade_date']} → 验证日 {b.get('verify_date')}")
        if b.get("status") in ("awaiting", "no_next_day"):
            lines.append(f"- {b.get('note') or '无下一交易日'}")
            continue
        res = b.get("results") or []
        if not res:
            lines.append("- 无有效验证样本（行情缺失）")
            continue
        lines += ["| 槽位 | 代码 | 名称 | 参考价 | 卖出价 | 价格口径 | 收益% | 结果 |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in res:
            lines.append(f"| {r.get('slot')} | {r.get('code')} | {r.get('name')} | {r.get('ref_price')} | "
                         f"{r.get('sell_price')} | {r.get('price_basis')} | {r.get('ret_pct'):+.2f} | {r.get('result')} |")
        lines.append("")
    text = "\n".join(lines)
    (VERIFY_DIR / f"verify_{day}.md").write_text(text, encoding="utf-8")
    (DAILY_DIR / f"verify_{day}.md").write_text(text, encoding="utf-8")
    return str(VERIFY_DIR / f"verify_{day}.md")
