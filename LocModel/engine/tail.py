# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 尾盘 14:30 选股引擎。

流程：
  1. 对比主系统同级“活跃股池” + 昨日涨停池，得到短线活跃候选（Z池）：
     - 近 30 日出现过涨停/炸板（主系统 active_stock_pool 或东财涨停池历史）
     - 当日仍在交易
  2. 硬门槛（一票否决）：主板、价格 4~15 元、非 ST/退市、非金融、未封涨停（买不进）、
     当日涨幅在区间、换手 1.2~22%、成交额 ≥ 3000 万
  3. 打分：趋势（MA5/10/20 多头）+ 量价 + 涨停基因 + 主线归属
  4. 取前 3 → 写台账 + JSON + 理由
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

from config import TAIL_DIR, LOG_DIR, MAIN_SYSTEM_POOL  # noqa: E402
from data import (  # noqa: E402
    fetch_em_zt_pool, is_trade_day, load_mainline_snapshot, prev_trade_day, ts_query,
)
from data.quotes import fetch_quotes  # noqa: E402
from core import ledger, scoring, reasons  # noqa: E402
from core.data_tushare import build_window, fetch_limit_cached  # noqa: E402
from config import rules as rules_mod  # noqa: E402
from engine.temperature import market_temperature, position_policy  # noqa: E402

SLOT = "tail_1430"


def _log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG_DIR / f"tail_{datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _is_mainboard(code: str, rules: Dict[str, Any]) -> bool:
    return code[:3] in tuple(rules.get("min_main_board") or ())


def _load_pool_codes() -> Dict[str, dict]:
    """主系统当前活跃股池（var/active_stock_pool/pool_*.json，只读）。返回 {code: profile}。"""
    out: Dict[str, dict] = {}
    if not MAIN_SYSTEM_POOL.exists():
        return out
    files = sorted(MAIN_SYSTEM_POOL.glob("pool_*.json"))
    if not files:
        return out
    try:
        d = json.loads(files[-1].read_text(encoding="utf-8"))
    except Exception:
        return out
    codes = d.get("codes") or []
    profiles = {str(p.get("code") or "")[:6]: p for p in (d.get("profiles") or [])
                if isinstance(p, dict)}
    for c in codes:
        c = str(c)[:6]
        out[c] = profiles.get(c) or {}
    for c, p in profiles.items():
        if c and c not in out:
            out[c] = p
    return out


def _active_codes(trade_date: str) -> Dict[str, dict]:
    """短线活跃股本：主系统活股池 ∪ 近 20 日涨停/炸板记录（东财涨停池回看）。"""
    pool = _load_pool_codes()
    # 补充：近 20 交易日涨停池中出现过的股票（确保覆盖主系统池未更新的情况）
    if not pool:
        for d in _last_n_dates(trade_date, 20):
            for r in fetch_em_zt_pool(d):
                pool.setdefault(r["code"], {}).setdefault("limit_dates", []).append(d)
    return pool


def _last_n_dates(end_date: str, n: int) -> List[str]:
    out = []
    d = end_date
    for _ in range(n):
        try:
            d = prev_trade_day(d)
        except Exception:
            break
        out.append(d)
    return out


def _build_window_df(end_date: str, window: int = 30):
    """全市场近 window 日线（Tushare 缓存缓存），返回 DataFrame[ts_code, trade_date, ...]。"""
    import pandas as pd
    days = _last_n_dates(end_date, window)
    frames = []
    for d in sorted(days):
        try:
            df = _cache_or_fetch(d)
            if not df.empty:
                frames.append(df)
        except Exception:
            pass
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out["ts_code6"] = out["ts_code"].astype(str).str[:6]
    return out


_CACHE = {}


def _cache_or_fetch(trade_date: str):
    import pandas as pd
    from core.data_tushare import fetch_daily_cached
    try:
        return fetch_daily_cached(trade_date)
    except Exception:
        return pd.DataFrame()


def _calc_ma(k: "pd.DataFrame") -> Dict[str, float]:
    closes = k["close"].astype(float).tolist()
    out = {}
    for n in (5, 10, 20):
        if len(closes) >= n:
            out[f"ma{n}"] = round(sum(closes[-n:]) / n, 2)
    return out


def run_tail(trade_date: str | None = None, *, dry_run: bool = False,
             override_quotes: Dict[str, dict] | None = None) -> Dict[str, Any]:
    trade_date = trade_date or datetime.now().strftime("%Y%m%d")
    if is_trade_day(trade_date) is False:
        _log(f"{trade_date} 非交易日，跳过")
        return {"status": "holiday", "trade_date": trade_date}
    rules = rules_mod.load_rules()
    snap = load_mainline_snapshot()
    _log(f"=== 尾盘 14:30 选股 {trade_date}（规则 {rules.get('version')}）===")

    # 0) 市场温度闸门
    #    东财涨停池 date 参数是"该日收盘后的涨停池"——今日（trade_date）收盘前恒为空。
    #    尾盘 14:30 今日 breadth 与涨停池都还不可得 → 用上一交易日（base_date）收盘数据近似，
    #    并标注；不拿"今日 0 家"误判成冰点。
    from engine.temperature import market_breadth
    try:
        base_date = prev_trade_day(trade_date)
    except Exception:
        base_date = trade_date
    try:
        y_zt = fetch_em_zt_pool(base_date)
    except Exception:
        y_zt = []
    breadth_date = base_date
    if market_breadth(breadth_date).get("up_ratio") is None:
        try:
            breadth_date = prev_trade_day(base_date)
        except Exception:
            pass
    try:
        temp = market_temperature(breadth_date, limit_today=len(y_zt) or None,
                                  survive_rate=0.5)
        temp["limit_date"] = base_date
        temp["breadth_date"] = breadth_date
        temp["survive_rate_assumed"] = True
        temp["limit_note"] = (f"涨停数取 {base_date} 收盘涨停池（{len(y_zt)} 家），"
                              f"涨跌家数取 {breadth_date} 收盘；今日盘前/盘中数据不可得，封住率按中性 0.5 占位")
    except Exception:
        temp = {"level": "unknown", "label": "未知", "score": 0.0}
    policy = position_policy(temp, rules)
    _log(f"市场温度 {temp.get('label')}（score {temp.get('score')}，up_ratio {temp.get('up_ratio')}）→ {policy['note']}")
    if policy["max_picks"] <= 0:
        _log(f"温度 {temp.get('label')} → 不出票（空仓观察）")
        return _finish(trade_date, [], {"note": f"温度{temp.get('label')}空仓",
                                        "temperature": temp, "policy": policy}, dry_run=dry_run)

    # 1) 活跃股池
    active = _active_codes(trade_date)
    _log(f"活跃股池: {len(active)} 只（主系统活股池只读）")
    if not active:
        _log("活跃股池为空 → 空仓")
        return _finish(trade_date, [], {"note": "活跃股池为空"}, dry_run=dry_run)

    # 2) 预筛：主板 + 名称
    tcfg = rules.get("tail") or {}
    pref = [c for c in active if _is_mainboard(c, rules)]
    _log(f"主板预筛: {len(pref)} 只")

    # 3) 实时行情
    quotes = override_quotes if override_quotes is not None else fetch_quotes(pref)
    _log(f"实时行情获取 {len(quotes)} 只")

    # 4) 均线窗口
    win = _build_window_df(trade_date, 30)
    kmap = {}
    if not win.empty:
        win["trade_date"] = win["trade_date"].astype(str)
        for code, g in win.groupby("ts_code6"):
            kmap[code] = g.sort_values("trade_date")

    # 涨停基因：近 30 日涨停天数（东财涨停池不完整 → 用本地 K 线+涨停价近似）
    scored: List[dict] = []
    for code in pref:
        q = quotes.get(code)
        if not q:
            continue
        price = float(q.get("price") or 0)
        if price <= 0 or not (rules["price_min"] <= price <= rules["price_max"]):
            continue
        name = q.get("name") or ""
        if any(k in name.upper() for k in (rules.get("exclude_name_keywords") or [])):
            continue
        chg = float(q.get("pct") or 0)
        if not (tcfg.get("min_change_pct", -6.0) <= chg <= tcfg.get("max_change_pct", 5.0)):
            continue
        if chg >= 9.5:  # 当日已涨停，买不进
            continue
        turnover = float(q.get("turnover") or 0)
        if turnover and not (tcfg.get("min_turnover", 1.0) <= turnover <= tcfg.get("max_turnover", 22.0)):
            continue
        amt = float(q.get("amount") or 0)
        if amt < float(tcfg.get("min_amount", 0)):
            continue
        k = kmap.get(code)
        ma = _calc_ma(k) if k is not None and len(k) >= 5 else {}
        # 涨停基因：近 30 日涨停次数（用日线是否涨停近似：pct_chg>=9.5 且主板）
        zt_recent = 0
        if k is not None and "pct_chg" in k.columns:
            zt_recent = int((k["pct_chg"].astype(float) >= 9.5).sum())
        cand = {
            "code": code, "name": name, "price": price, "pct": chg,
            "turnover": turnover, "amount": amt, "float_mv": float(q.get("float_mv") or 0),
            "ma5": ma.get("ma5", 0), "ma10": ma.get("ma10", 0), "ma20": ma.get("ma20", 0),
            "zt_recent_days": zt_recent, "streak": 0,
            "metrics": {"当日涨幅": round(chg, 2), "换手": round(turnover, 2),
                        "成交额万": round(amt / 1e4, 0),
                        "MA5": ma.get("ma5", 0), "MA10": ma.get("ma10", 0), "MA20": ma.get("ma20", 0),
                        "近30日涨停": zt_recent},
        }
        res = scoring.score_tail(cand, rules, snap)
        scored.append({**cand, "score": res["score"], "parts": res["parts"],
                       "reasons": res["reasons"], "risks": res["risks"]})

    scored.sort(key=lambda x: -x["score"])
    top = scored[: min(int(rules.get("top_n", 3)), policy["max_picks"])]
    try:
        from core import dsa_advice
        for item in top:
            dsa_advice.apply_to_candidate(item)
    except Exception:
        pass
    _log(f"通过过滤 {len(scored)} 只，取前 {len(top)}")
    return _finish(trade_date, top, {"scored_total": len(scored), "active_total": len(active),
                                     "temperature": temp, "policy": policy}, dry_run=dry_run)


def _finish(trade_date: str, picks: List[dict], extra: dict, *, dry_run: bool = False) -> Dict[str, Any]:
    now = datetime.now()
    payload = {
        "trade_date": trade_date,
        "slot": SLOT,
        "generated_at": now.isoformat(timespec="seconds"),
        "source": "LocModel-independent v1.0 （腾讯实时行情 + 主系统活股池 + Tushare 日线窗口）",
        "picks": [],
        **extra,
    }
    for i, p in enumerate(picks, 1):
        payload["picks"].append({
            "rank": i, "code": p["code"], "name": p["name"], "score": p["score"],
            "ref_price": round(float(p["price"]), 2),
            "ref_basis": "14:30 实时价（腾讯 qt.gtimg.cn）",
            "reasons": p.get("reasons") or [],
            "risks": p.get("risks") or [],
            "metrics": p.get("metrics") or {},
            "parts": p.get("parts", ""),
        })
    fp = TAIL_DIR / f"{trade_date}_1430.json"
    fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if picks and not dry_run:
        recs = [{**p, "ref_price": round(float(p["price"]), 2),
                 "ref_basis": "14:30 实时价（腾讯 qt.gtimg.cn）"} for p in picks]
        ledger.record(trade_date, SLOT, recs,
                      notes=([extra["note"]] if extra.get("note") else None))
        _log(f"台账写入 {len(picks)} 条")
    _log(f"落盘 {fp.name}（{len(picks)} 只）")
    for i, p in enumerate(payload["picks"], 1):
        _log(f"  #{i} {p['code']} {p['name']} 评分{p['score']} 价位{p['ref_price']}")
    try:
        reasons.write_daily_docs(trade_date)
    except Exception:
        pass
    return payload


if __name__ == "__main__":
    args = sys.argv[1:]
    td = args[args.index("--date") + 1] if "--date" in args else None
    run_tail(td, dry_run="--dry-run" in args)
