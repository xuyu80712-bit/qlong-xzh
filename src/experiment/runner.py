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
    ledger.append_record("snapshot", snap.date, {"hash": snap.hash, "quote_count": len(snap.quotes)},
                         unique_key=f"snap:{snap.date}")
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
        }, unique_key=f"sub:{aid}")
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
        }, unique_key=f"score:{s.agent}")
    # 逐票结果落盘（供周报/月报重算胜率、换手率与风格暴露）
    for r in reviews:
        ledger.append_record("pick_result", snap_date, {
            "agent": r.agent, "code": r.code, "reason_label": r.reason_label,
            "result": r.result,
        }, unique_key=f"pick:{r.agent}:{r.code}")
    for a in anomalies:
        ledger.append_record("anomaly", snap_date, {
            "kind": a.kind, "agents": a.agents, "description": a.description,
            "disposition": a.disposition,
        }, unique_key=f"anom:{a.kind}:{','.join(a.agents)}:{a.description}")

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


def load_submissions(date: str, agent_dir: Optional[Path] = None) -> List[Submission]:
    """从四体状态目录读回某日的提交（复盘只读，不改原提交）。"""
    from .agents import AGENT_DIR

    base = Path(agent_dir) if agent_dir else AGENT_DIR
    subs: List[Submission] = []
    for aid in AGENT_IDS:
        path = base / aid / f"{date}.json"
        if not path.exists():
            continue
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        picks = [Pick(**p) for p in d.get("picks", [])]
        subs.append(Submission(
            agent=d.get("agent", aid), date=d.get("date", date),
            snapshot_time=d.get("snapshot_time", ""), snapshot_hash=d.get("snapshot_hash", ""),
            picks=picks, total_position=d.get("total_position", 0.0),
            cash=d.get("cash", 0.0), max_single_weight=d.get("max_single_weight", 0.40),
            risk_note=d.get("risk_note", ""), submitted_at=d.get("submitted_at", "")))
    return subs


def _close_map(date: str) -> Dict[str, float]:
    """某日代码 → 收盘价；优先本地日线，降级已落盘快照。"""
    try:
        snap = snapshot_from_local_kline(date)
    except Exception:
        snap = load_snapshot(date)
    if snap is None:
        return {}
    return {q.code: q.close for q in snap.quotes if q.close is not None}


def review_previous_day(today: Optional[str] = None,
                        out_dir: Optional[Path] = None) -> Dict[str, Any]:
    """复盘上一交易日的四体提交：以 T 日收盘建仓、T+1（今日）收盘结算。

    返回 {status, reviewed, scores, reviews, anomalies, conclusion, report_path}；
    数据未就绪或无提交时返回 status='skip' 且 reason 说明，不抛异常。
    """
    from datetime import datetime

    from src.data.trading_calendar import prev_trading_day

    day = today or datetime.now().strftime("%Y-%m-%d")
    prev_compact = prev_trading_day(day.replace("-", ""))
    if not prev_compact:
        return {"status": "skip", "reason": "交易日历不可用，无法确定上一交易日"}
    prev_date = f"{prev_compact[:4]}-{prev_compact[4:6]}-{prev_compact[6:]}"

    subs = load_submissions(prev_date)
    if not subs:
        return {"status": "skip", "reason": f"{prev_date} 无四体提交记录"}

    prev_map = _close_map(prev_date)
    next_map = _close_map(day)
    if not next_map:
        return {"status": "skip", "reason": f"{day} 收盘数据未就绪"}

    out = run_review(
        prev_date, subs,
        next_close={a: next_map for a in AGENT_IDS},
        prev_close={a: prev_map for a in AGENT_IDS},
        out_path=(Path(out_dir) if out_dir else OUTPUT_DIR) / f"四体复盘日报_{prev_date}.md")
    return {"status": "ok", "reviewed": prev_date, **out}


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
    ledger.append_record("snapshot", snap.date, {"hash": snap.hash, "quote_count": len(snap.quotes)},
                         unique_key=f"snap:{snap.date}")
    subs = run_submissions(snap, strategies if strategies is not None else default_strategies())
    return {"snapshot": snap, "submissions": subs, "quote_count": len(snap.quotes)}


# ---------------------------------------------------------------- 周报 / 月报
def _trading_days_upto(end: str, count: int) -> List[str]:
    """截至 end（含）最近 count 个交易日，升序 YYYY-MM-DD；日历不可用返回空。"""
    from src.data.trading_calendar import calendar_days

    compact = end.replace("-", "")
    year = int(compact[:4])
    days = {**calendar_days(year - 1, allow_fetch=False), **calendar_days(year, allow_fetch=False)}
    up = sorted(d for d, flag in days.items() if flag and d <= compact)[-count:]
    return [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in up]


def _period_agents_data(days: List[str], base_dir: Optional[str] = None) -> Dict[str, Any]:
    """从台账汇总一段时间内四体的逐日收益、逐票结果、换手率与策略标签分布。"""
    scores = [r for r in ledger.read_records(base_dir)
              if r.kind == "score" and r.date in days]
    picks = [r for r in ledger.read_records(base_dir)
             if r.kind == "pick_result" and r.date in days]

    daily_by_agent: Dict[str, List[float]] = {a: [] for a in AGENT_IDS}
    for r in sorted(scores, key=lambda x: x.date):
        daily_by_agent[r.payload.get("agent", "")].append(r.payload.get("next_day_return"))

    pick_by_agent: Dict[str, List[Dict[str, Any]]] = {a: [] for a in AGENT_IDS}
    for r in picks:
        pick_by_agent[r.payload.get("agent", "")].append(r.payload)

    out: Dict[str, Dict[str, Any]] = {}
    for a in AGENT_IDS:
        ps = pick_by_agent[a]
        wins = sum(1 for p in ps if (p.get("result") or 0) > 0)
        n = len(ps)
        wr = round(wins / n, 4) if n else None
        # 策略标签分布（用于月报风格暴露）
        labels: Dict[str, int] = {}
        for p in ps:
            labels[p.get("reason_label", "其他")] = labels.get(p.get("reason_label", "其他"), 0) + 1
        out[a] = {
            "daily_returns": daily_by_agent[a],
            "win_rate": wr, "sample": n,
            "label_dist": labels,
        }
    return out


def generate_period_report(kind: str, end: str, out_dir: Optional[Path] = None,
                           base_dir: Optional[str] = None) -> Dict[str, Any]:
    """生成周报（5 交易日）或月报（20 交易日）并落盘。

    kind='weekly'：周度排名表 + 观察项；kind='monthly'：归因报告（样本量/置信区间/风格暴露）
    + 改进建议清单。数据不足（无成绩记录）时返回 status='skip'。
    """
    from .referee import period_score, rank_scores, wilson_interval

    span = 5 if kind == "weekly" else 20
    days = _trading_days_upto(end, span)
    data = _period_agents_data(days, base_dir=base_dir)
    if not any(d["daily_returns"] for d in data.values()):
        return {"status": "skip", "reason": f"近 {span} 交易日无成绩记录，无法生成{kind}"}

    scores = [period_score(a, end, data[a]["daily_returns"], data[a]["win_rate"], None)
              for a in AGENT_IDS]
    scores = rank_scores(scores)
    leader = scores[0].agent if scores else "—"

    if kind == "weekly":
        observations = _weekly_observations(data)
        conclusion = f"{leader} 本周领先"
        report = render_report("weekly", end, scores, [], [], conclusion, observations)
    else:
        attribution = _monthly_attribution(data)
        conclusion = f"{leader} 本月领先；样本量与置信区间见归因"
        report = _render_monthly(end, scores, attribution)

    path = (Path(out_dir) if out_dir else OUTPUT_DIR) / f"四体{'周报' if kind == 'weekly' else '月报'}_{end}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, encoding="utf-8")
    ledger.append_record("report", end, {"kind": kind, "path": str(path)}, base_dir=base_dir)
    return {"status": "ok", "kind": kind, "scores": [s.__dict__ for s in scores],
            "report_path": str(path)}


def _weekly_observations(data: Dict[str, Dict[str, Any]]) -> List[str]:
    """周报观察项：仅建议自查，不含整改令。"""
    obs: List[str] = []
    for a in AGENT_IDS:
        d = data[a]
        if d["win_rate"] is not None and d["win_rate"] < 0.5:
            obs.append(f"{a} 本周胜率 {d['win_rate']:.0%} 低于 50%，建议自查选股理由与结果是否自洽")
        if d["sample"] == 0:
            obs.append(f"{a} 本周无有效选股记录，建议自查是否连续空仓")
    if not obs:
        obs.append("本周四体运行正常，未发现明显异常")
    return obs


def _monthly_attribution(data: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """月报归因：区分策略有效性与运气（样本量 + 胜率置信区间 + 风格暴露）。"""
    from .referee import wilson_interval

    out = []
    for a in AGENT_IDS:
        d = data[a]
        wins = round((d["win_rate"] or 0) * d["sample"])
        ci = wilson_interval(wins, d["sample"]) if d["sample"] else None
        labels = "、".join(f"{k}{v}" for k, v in sorted(d["label_dist"].items())) or "无"
        out.append({
            "agent": a, "sample": d["sample"], "win_rate": d["win_rate"],
            "win_ci": ci, "label_dist": labels,
            "verdict": _attribution_verdict(d["sample"], d["win_rate"]),
        })
    return out


def _attribution_verdict(n: int, wr: Optional[float]) -> str:
    """粗判策略有效性 vs 运气：样本不足→不可判；胜率显著偏离 50%→有效，否则运气管内。"""
    if not n or wr is None:
        return "样本不足，不可判定"
    if n < 10:
        return "样本偏少（<10 票），结论暂不作准"
    if wr >= 0.60 or wr <= 0.40:
        return "策略有效性信号（胜率显著偏离 50%）"
    return "运气管内（胜率接近 50%，不足以排除运气）"


def _render_monthly(end: str, scores, attribution) -> str:
    """渲染月报：成绩表 + 归因（样本量/置信区间/风格暴露）+ 改进建议清单。"""
    L = [f"【月报】日期：{end}", "", "一、成绩表：智能体 | 月累计 | 最大回撤 | 胜率 | 排名", ""]
    for s in sorted(scores, key=lambda x: (x.rank is None, x.rank or 0)):
        L.append(f"- {s.agent} | {_pct(s.next_day_return)} | {_pct(s.max_drawdown)} | "
                 f"{_pct(s.win_rate)} | {s.rank if s.rank is not None else '—'}")
    L += ["", "二、归因（策略有效性 vs 运气）：智能体 | 样本 | 胜率 | 胜率95%置信区间 | 风格暴露 | 判定", ""]
    for a in attribution:
        ci = f"{a['win_ci'][0]:.0%}~{a['win_ci'][1]:.0%}" if a["win_ci"] else "—"
        L.append(f"- {a['agent']} | {a['sample']} | {_pct(a['win_rate'])} | {ci} | "
                 f"{a['label_dist']} | {a['verdict']}")
    L += ["", "三、系统改进建议清单（按优先级，经批准后再动系统）：", "",
          "1. 数据质量：核对每日 15:30 快照与次日结算价口径，缺口如实标注",
          "2. 考核口径：确认次日收益率/回撤/胜率/换手率公式无歧义",
          "3. 股票池规则：确认统一可交易池剔除项（ST/停牌/板别）是否充分",
          "4. 策略模板：满月后按归因结果迭代四体策略",
          "", "> 本清单仅记录，不擅自变更；经批准后启动下一轮实验。", ""]
    return "\n".join(L)


def _pct(v):
    return "—" if v is None else f"{v:+.2%}"
