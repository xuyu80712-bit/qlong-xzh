"""四体选股实验编排入口（主系统视角）。

一个交易日流程：
1. generate_snapshot —— 主系统生成 15:30 统一数据快照（复用活股池可交易池）；
2. run_submissions —— 四个选股智能体各自独立决策、提交锁定、写入台账；
3. run_review —— 收盘考核，成绩 + 逐票点评 + 异常项 + 一句话日报。

主系统只当裁判：考核完成前不向四体泄露他人结果，不下达选股指令。
"""
from __future__ import annotations

import json
from datetime import date as _date
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import ledger
from .agents import SelectionAgent, make_agents
from .config import AGENT_IDS
from .models import Anomaly, DailyScore, MarketSnapshot, Pick, PickReview, Submission
from .referee import (
    detect_anomalies, next_day_return, rank_scores, render_report, review_picks,
)
from .snapshot import (
    build_snapshot, load_snapshot, save_snapshot, snapshot_from_local_kline,
)
from .strategies import default_strategies

ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT / "output"


def generate_snapshot(date: str, quotes: Optional[List[Dict[str, Any]]] = None,
                      from_active_pool: bool = True) -> MarketSnapshot:
    """生成并落盘 15:30 统一快照；quotes 未给时默认复用活股池可交易池。"""
    if quotes is None and from_active_pool:
        from .snapshot import snapshot_from_active_pool
        snap = snapshot_from_active_pool()
    else:
        snap = build_snapshot(date, quotes or [])
    save_snapshot(snap)
    ledger.append_record("snapshot", snap.date, {"hash": snap.hash, "quote_count": len(snap.quotes)})
    return snap


def run_submissions(snap: MarketSnapshot,
                    strategies: Optional[Dict[str, Any]] = None) -> List[Submission]:
    """四体各自独立决策并提交；结果写入台账。strategies 缺省对应空组合（待填充）。"""
    agents = make_agents(strategies)
    subs: List[Submission] = []
    for aid in AGENT_IDS:
        sub = agents[aid].submit(snap)
        subs.append(sub)
        ledger.append_record("submission", snap.date, {
            "agent": aid, "hash": sub.hash, "pick_count": len(sub.picks),
            "total_position": sub.total_position,
        })
    return subs


def run_review(snap_date: str, subs: List[Submission],
               next_close: Dict[str, Dict[str, float]],
               prev_close: Optional[Dict[str, Dict[str, float]]] = None,
               out_path: Optional[Path] = None) -> Dict[str, Any]:
    """收盘考核：成绩表 + 逐票点评 + 异常项 + 一句话日报。"""
    scores: List[DailyScore] = []
    reviews: List[PickReview] = []
    # 逐票结果（agent -> code -> 次日收益），供点评与胜率
    per_pick_results: Dict[str, Dict[str, float]] = {}
    for sub in subs:
        prev = (prev_close or {}).get(sub.agent)
        res: Dict[str, float] = {}
        for p in sub.picks:
            nxt = (next_close.get(sub.agent) or {}).get(p.code)
            pv = (prev or {}).get(p.code)
            r = nxt / pv - 1.0 if (nxt is not None and pv) else 0.0
            res[p.code] = r
        per_pick_results[sub.agent] = res
        ret = next_day_return(sub, (next_close.get(sub.agent) or {}), prev)
        scores.append(DailyScore(sub.agent, snap_date, next_day_return=ret,
                                 win_rate=_win_rate(res.values())))
    scores = rank_scores(scores)
    reviews = review_picks(subs, per_pick_results)
    anomalies = detect_anomalies(subs)

    for s in scores:
        ledger.append_record("score", snap_date, {
            "agent": s.agent, "next_day_return": s.next_day_return,
            "win_rate": s.win_rate, "rank": s.rank,
        })
    for a in anomalies:
        ledger.append_record("anomaly", snap_date, {
            "kind": a.kind, "agents": a.agents, "description": a.description,
            "disposition": a.disposition,
        })

    leader = scores[0].agent if scores else "—"
    conclusion = f"{leader} 领先；异常 {len(anomalies)} 项"
    report = render_report("daily", snap_date, scores, reviews, anomalies, conclusion)
    path = out_path or (OUTPUT_DIR / f"四体复盘日报_{snap_date}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, encoding="utf-8")
    ledger.append_record("report", snap_date, {"kind": "daily", "path": str(path)})
    return {"scores": [s.__dict__ for s in scores],
            "reviews": [r.__dict__ for r in reviews],
            "anomalies": [a.__dict__ for a in anomalies],
            "conclusion": conclusion, "report_path": str(path)}


def _win_rate(values) -> float:
    valid = [v for v in values if v is not None]
    if not valid:
        return 0.0
    return round(sum(1 for v in valid if v > 0) / len(valid), 6)


def run_daily(date: Optional[str] = None, strategies: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """一个交易日的实验主流程：生成 15:30 快照 → 四体提交 → 台账落盘。

    strategies 缺省用四体默认策略（A 动量 / B 反转 / C 基本面 / D 事件驱动）。
    返回 {snapshot, submissions, quote_count} 摘要，供调度器记录。
    """
    from datetime import datetime

    day = date or datetime.now().strftime("%Y-%m-%d")
    # 优先本地日线（字段完整），失败降级活股池
    try:
        snap = snapshot_from_local_kline(day)
    except Exception:
        from .snapshot import snapshot_from_active_pool
        snap = snapshot_from_active_pool()
    save_snapshot(snap)
    ledger.append_record("snapshot", snap.date, {"hash": snap.hash, "quote_count": len(snap.quotes)})
    subs = run_submissions(snap, strategies if strategies is not None else default_strategies())
    return {"snapshot": snap, "submissions": subs, "quote_count": len(snap.quotes)}
