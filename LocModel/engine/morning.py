# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 早盘 9:27 选股引擎（v1.1，带市场温度闸门）。

出票 = 过滤（硬门槛）+ 打分（gap/量/连板/主线）+ 温度仓位政策（hot/normal/cold/freeze）。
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

from config import PICKS_DIR, LOG_DIR  # noqa: E402
from data import (  # noqa: E402
    fetch_em_zt_pool, is_trade_day, load_mainline_snapshot, prev_trade_day,
    ts_daily, ts_limit,
)
from data.quotes import fetch_quotes  # noqa: E402
from core import ledger, scoring, reasons  # noqa: E402
from config import rules as rules_mod  # noqa: E402
from engine.temperature import market_temperature, position_policy  # noqa: E402

SLOT = "morning_927"
LOG_DIR.mkdir(parents=True, exist_ok=True)


def _log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG_DIR / f"morning_{datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _is_mainboard(code: str, rules: Dict[str, Any]) -> bool:
    return code[:3] in tuple(rules.get("min_main_board") or ())


def _excluded(code: str, name: str, industry: str, rules: Dict[str, Any], blocklist: set) -> bool:
    if code in blocklist:
        return True
    if code.startswith(tuple(rules.get("exclude_prefix") or ())):
        return True
    nm = (name or "").upper()
    if any(k in nm for k in (rules.get("exclude_name_keywords") or [])):
        return True
    if industry and any(k in industry for k in (rules.get("exclude_industries") or [])):
        return True
    return False


def _load_blocklist() -> set:
    fp = LM / "pool" / "blocklist.json"
    try:
        if fp.exists():
            return set(json.loads(fp.read_text(encoding="utf-8")).get("codes") or [])
    except Exception:
        pass
    return set()


def _limit_up_map(base_date: str) -> Dict[str, dict]:
    pool = {}
    for r in fetch_em_zt_pool(base_date):
        if r["code"]:
            pool[r["code"]] = {"streak": r["lianban"], "name": r["name"],
                               "close": r["price"], "fbt": r["fbt"], "zbc": r["zbc"]}
    if not pool:
        try:
            daily = {str(r["ts_code"])[:6]: r for r in ts_daily(base_date)}
            for r in ts_limit(base_date):
                c = str(r["ts_code"])[:6]
                ul = r.get("up_limit")
                d = daily.get(c)
                if d and ul and d.get("close") and abs(float(d["close"]) - float(ul)) < 0.005:
                    pool[c] = {"streak": 1, "name": "", "close": float(ul)}
        except Exception as e:  # noqa: BLE001
            _log(f"[warn] Tushare 兜底涨停池失败: {e}")
    return pool


def run_morning(trade_date: str | None = None, *, dry_run: bool = False,
                override_quotes: Dict[str, dict] | None = None) -> Dict[str, Any]:
    trade_date = trade_date or datetime.now().strftime("%Y%m%d")
    if is_trade_day(trade_date) is False:
        _log(f"{trade_date} 非交易日，跳过")
        return {"status": "holiday", "trade_date": trade_date}
    rules = rules_mod.load_rules()
    blocklist = _load_blocklist()
    snap = load_mainline_snapshot()
    _log(f"=== 早盘 9:27 选股 {trade_date}（规则 {rules.get('version')}）===")

    try:
        base_date = prev_trade_day(trade_date)
    except Exception as e:  # noqa: BLE001
        _log(f"[error] 无法确定上一交易日: {e}")
        return {"status": "error", "error": str(e), "trade_date": trade_date}
    _log(f"基准日（上一交易日）= {base_date}")

    # 0) 市场温度（盘前近似）
    #    东财涨停池 date 参数 = 该日收盘后的涨停池，今日盘前恒为空（用户 2026-12-31 指正）。
    #    盘前可用输入：昨日（base_date）收盘涨停池 + 最近一个有日线的交易日 breadth。
    #    今日涨停数与封住率盘前不可得，不参与计算，避免拿"0 家"误判成冰点。
    from engine.temperature import market_breadth
    y_pool = fetch_em_zt_pool(base_date)
    breadth_date = base_date
    b = market_breadth(breadth_date)
    if b.get("up_ratio") is None:  # base_date 日线缓存缺失 → 往前退一个交易日
        breadth_date = prev_trade_day(base_date)
        b = market_breadth(breadth_date)
    try:
        # 盘前无封住率：给中性 0.5（不奖不罚），避免缺一项就滑向冰点
        temp = market_temperature(breadth_date, limit_today=len(y_pool) or None,
                                  survive_rate=0.5)
        temp["limit_date"] = base_date
        temp["breadth_date"] = breadth_date
        temp["survive_rate_assumed"] = True
        temp["limit_note"] = (f"涨停数取 {base_date} 收盘涨停池（{len(y_pool)} 家），"
                              f"涨跌家数取 {breadth_date} 收盘；今日涨停池盘前不可得，"
                              f"封住率按中性 0.5 占位")
    except Exception:
        temp = {"level": "unknown", "label": "未知", "score": 0.0}
    policy = position_policy(temp, rules)
    _log(f"市场温度 {temp.get('label')}（score {temp.get('score')}，up_ratio {temp.get('up_ratio')}）→ {policy['note']}")
    if policy["max_picks"] <= 0:
        _log(f"温度 {temp.get('label')} → 不出票（空仓观察）")
        return _finish(trade_date, [], {"base_date": base_date, "note": f"温度{temp.get('label')}空仓",
                                        "temperature": temp, "policy": policy}, dry_run=dry_run)

    # 1) 昨日涨停池（连板数）
    pool = _limit_up_map(base_date)
    if not pool:
        _log("昨日涨停池为空 → 今日空仓（不硬凑）")
        return _finish(trade_date, [], {"base_date": base_date, "note": "昨日涨停池为空",
                                        "temperature": temp, "policy": policy}, dry_run=dry_run)

    # 2) 候选
    mm = rules.get("morning") or {}
    min_streak, max_streak = int(mm.get("min_streak", 1)), int(mm.get("max_streak", 2))
    cands: List[dict] = []
    for code, info in pool.items():
        if not _is_mainboard(code, rules):
            continue
        streak = int(info.get("streak") or 1)
        if not (min_streak <= streak <= max_streak):
            continue
        cands.append({"code": code, "name": info.get("name") or "", "streak": streak,
                      "yest_close": float(info.get("close") or 0)})
    _log(f"候选池（主板+连板{min_streak}~{max_streak}）: {len(cands)} 只")
    if not cands:
        _log("无候选 → 空仓")
        return _finish(trade_date, [], {"base_date": base_date, "note": "无候选",
                                        "temperature": temp, "policy": policy}, dry_run=dry_run)

    # 3) 实时行情
    quotes = override_quotes if override_quotes is not None else fetch_quotes([c["code"] for c in cands])
    _log(f"实时行情获取 {len(quotes)} 只")
    if not quotes:
        _log("[error] 实时行情不可用 → fail-closed 空仓")
        return _finish(trade_date, [], {"base_date": base_date, "note": "实时行情不可用（fail-closed）",
                                        "temperature": temp, "policy": policy}, dry_run=dry_run)

    # 4) 过滤 + 打分
    gap_lo, gap_hi = mm.get("gap_pct_range", [-1.0, 8.5])
    scored: List[dict] = []
    for c in cands:
        code = c["code"]
        q = quotes.get(code)
        if not q:
            _log(f"  {code} 无实时行情，跳过")
            continue
        price = float(q.get("price") or 0)
        prev = float(q.get("prev_close") or 0) or c["yest_close"]
        if price <= 0 or prev <= 0:
            continue
        if not (rules["price_min"] <= price <= rules["price_max"]):
            continue
        name = q.get("name") or c["name"]
        industry = q.get("industry") or ""
        if _excluded(code, name, industry, rules, blocklist):
            continue
        gap = (price / prev - 1) * 100.0
        zt_price = round(prev * 1.10, 2)
        is_yizi = (q.get("open") or 0) >= zt_price - 0.005 and price >= zt_price - 0.005 and gap > 9.5
        if is_yizi:
            _log(f"  {code} {name} 一字板，剔除（买不进）")
            continue
        if gap < gap_lo:
            _log(f"  {code} {name} 低开 {gap:.2f}% < {gap_lo}%，剔除")
            continue
        if gap > gap_hi:
            _log(f"  {code} {name} 高开 {gap:.2f}% > {gap_hi}%，剔除（追高风险）")
            continue
        amt = float(q.get("amount") or 0)
        if amt < float(mm.get("min_amount", 0)):
            _log(f"  {code} {name} 成交额 {amt / 1e4:.0f} 万 < 阈值，剔除")
            continue
        turnover = float(q.get("turnover") or 0)
        if turnover and turnover > float(mm.get("max_turnover", 25.0)):
            _log(f"  {code} {name} 换手 {turnover:.1f}% 过高，剔除")
            continue
        cand = {"code": code, "name": name, "streak": c["streak"], "price": price,
                "prev_close": prev, "open": float(q.get("open") or 0), "gap_pct": gap,
                "amount": amt, "turnover": turnover, "float_mv": float(q.get("float_mv") or 0),
                "industry": industry, "lhb_net": None}
        res = scoring.score_morning(cand, rules, snap)
        metrics = {"竞价涨幅": round(gap, 2), "竞价成交额万": round(amt / 1e4, 1),
                   "换手": round(turnover, 2), "连板": c["streak"],
                   "流通市值亿": round(float(cand["float_mv"]) / 1e8, 1)}
        scored.append({**cand, "score": res["score"], "parts": res["parts"],
                       "reasons": res["reasons"], "risks": res["risks"], "metrics": metrics})

    scored.sort(key=lambda x: -x["score"])
    top = scored[: min(int(rules.get("top_n", 3)), policy["max_picks"])]
    # DSA 外部观点（只作参考/风险，不改分、不改选股；只记录不比对）
    try:
        from core import dsa_advice
        for item in top:
            dsa_advice.apply_to_candidate(item)
    except Exception:
        pass
    _log(f"通过过滤 {len(scored)} 只，温度/政策允许 {policy['max_picks']} 只 → 取 {len(top)}")
    return _finish(trade_date, top, {"base_date": base_date, "scored_total": len(scored),
                                     "candidate_total": len(cands), "temperature": temp,
                                     "policy": policy}, dry_run=dry_run)


def _finish(trade_date: str, picks: List[dict], extra: dict, *, dry_run: bool = False) -> Dict[str, Any]:
    now = datetime.now()
    payload = {
        "trade_date": trade_date,
        "slot": SLOT,
        "generated_at": now.isoformat(timespec="seconds"),
        "source": "LocModel-independent v1.1（腾讯实时行情 + 东财涨停池 + 主系统主线快照 + 市场温度）",
        "picks": [],
        **extra,
    }
    for i, p in enumerate(picks, 1):
        payload["picks"].append({
            "rank": i, "code": p["code"], "name": p["name"], "score": p["score"],
            "ref_price": round(float(p["price"]), 2),
            "ref_basis": "9:27 竞价实时价（腾讯 qt.gtimg.cn）",
            "base_date": extra.get("base_date", ""),
            "reasons": p.get("reasons") or [],
            "risks": p.get("risks") or [],
            "metrics": p.get("metrics") or {},
            "parts": p.get("parts", ""),
        })
    fp = PICKS_DIR / f"{trade_date}_927.json"
    fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if picks and not dry_run:
        recs = [{**p, "ref_price": round(float(p["price"]), 2),
                 "ref_basis": "9:27 竞价实时价（腾讯 qt.gtimg.cn）",
                 "base_date": extra.get("base_date", "")} for p in picks]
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
    run_morning(td, dry_run="--dry-run" in args)
