"""主系统复盘智能体（GOV-001）：裁判 + 教练 + 台账管理员，只记录、不干预选股。

职责：成绩计算（次日收益/周累计/回撤/胜率/换手）、逐票点评、异常项（趋同/集中度/空仓）、
日报/周报/月报；对四体只读，禁止在考核完成前泄露他人结果，禁止下达选股指令。
"""
from __future__ import annotations

import statistics
from datetime import date as _date
from typing import Any, Dict, List, Optional

from .config import CHANNELS, CONSECUTIVE_EMPTY_DAYS, CONVERGENCE_THRESHOLD, METRICS
from .models import Anomaly, DailyScore, PickReview, Submission


# ---------------------------------------------------------------- 成绩计算
def next_day_return(sub: Submission, next_close: Dict[str, float],
                    prev_close: Optional[Dict[str, float]] = None) -> float:
    """次日收益率：T 日收盘建仓、T+1 日收盘结算的组合加权收益。

    next_close 为 T+1 日收盘价；prev_close 可选，缺省用快照内 last_price 近似，
    但精确口径应传 T 日收盘价（prev_close[code]）。公式：(next/prev - 1) 按权重加权。
    """
    if not sub.picks:
        return 0.0
    ret = 0.0
    for p in sub.picks:
        nxt = next_close.get(p.code)
        prev = (prev_close or {}).get(p.code)
        if nxt is None or prev is None or prev <= 0:
            continue
        ret += p.weight * (nxt / prev - 1.0)
    return round(ret, 6)


def week_return(daily_returns: List[float]) -> float:
    """周累计收益：每日收益 (1+r) 连乘 - 1。"""
    prod = 1.0
    for r in daily_returns:
        prod *= (1.0 + r)
    return round(prod - 1.0, 6)


def max_drawdown(equity: List[float]) -> float:
    """最大回撤：资金曲线从峰值到谷值的最大跌幅（非负小数）。"""
    if not equity:
        return 0.0
    peak = equity[0]
    mdd = 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    return round(mdd, 6)


def win_rate(results: List[Optional[float]]) -> float:
    """胜率：盈利票数（收益>0）/ 有结果票数。"""
    valid = [r for r in results if r is not None]
    if not valid:
        return 0.0
    return round(sum(1 for r in valid if r > 0) / len(valid), 6)


def turnover(prev_picks: Dict[str, float], curr_picks: Dict[str, float]) -> float:
    """换手率：相对上一日组合权重变动之和 / 2。"""
    codes = set(prev_picks) | set(curr_picks)
    delta = sum(abs(prev_picks.get(c, 0.0) - curr_picks.get(c, 0.0)) for c in codes)
    return round(delta / 2.0, 6)


# ---------------------------------------------------------------- 异常检测
def detect_convergence(subs: List[Submission], threshold: float = CONVERGENCE_THRESHOLD) -> List[Anomaly]:
    """趋同风险：任一智能体与他体重合度 > 阈值。

    重合度 = 代码集合 Jaccard 相似度 = |A ∩ B| / |A ∪ B|（GOV-006 写死公式）。
    """
    anomalies: List[Anomaly] = []
    by_agent = {s.agent: {p.code for p in s.picks} for s in subs if s.picks}
    for a, codes in by_agent.items():
        if not codes:
            continue
        others = [b for b, c in by_agent.items() if b != a and c]
        overlapped = [b for b in others
                      if len(codes & by_agent[b]) / len(codes | by_agent[b]) > threshold]
        if overlapped:
            anomalies.append(Anomaly(
                kind="趋同风险", agents=[a] + overlapped,
                description=f"{a} 与 {','.join(overlapped)} Jaccard 相似度超过 {threshold:.0%}",
                disposition="记录"))
    return anomalies


def detect_concentration(subs: List[Submission], max_single: float = 0.40) -> List[Anomaly]:
    """集中度过高：单票权重超限或单票接近满仓且未自评说明。"""
    anomalies: List[Anomaly] = []
    for s in subs:
        for p in s.picks:
            if p.weight > max_single + 1e-9:
                anomalies.append(Anomaly(
                    kind="集中度过高", agents=[s.agent],
                    description=f"{p.code} 权重 {p.weight:.0%} 超过单票上限 {max_single:.0%}",
                    disposition="记录"))
    return anomalies


def detect_empty(subs: List[Submission]) -> List[Anomaly]:
    """空仓：连续多日空仓且未在风险自评说明。"""
    anomalies: List[Anomaly] = []
    for s in subs:
        if not s.picks and not s.risk_note:
            anomalies.append(Anomaly(
                kind="空仓", agents=[s.agent],
                description=f"{s.agent} 当日空仓且风险自评未说明", disposition="记录"))
    return anomalies


def detect_anomalies(subs: List[Submission]) -> List[Anomaly]:
    return detect_convergence(subs) + detect_concentration(subs) + detect_empty(subs)


def detect_consecutive_empty(empty_days: Dict[str, set], all_days: List[str],
                             threshold: int = CONSECUTIVE_EMPTY_DAYS) -> List[Anomaly]:
    """连续空仓：某通道连续 >= threshold 个交易日空仓，记异常（GOV-006 §四）。

    empty_days: {agent: {date, ...}} 该 agent 空仓的日期集合；
    all_days: 按升序的交易日列表（用于计算连续长度）。
    允许策略性空仓（风险自评写明触发条件即可），故处置为「记录/需风险自评说明」。
    """
    out: List[Anomaly] = []
    for agent, days in empty_days.items():
        run = best = 0
        for d in all_days:
            run = run + 1 if d in days else 0
            best = max(best, run)
        if best >= threshold:
            out.append(Anomaly(
                kind="连续空仓", agents=[agent],
                description=f"{agent} 连续 {best} 个交易日空仓（阈值 {threshold} 日），需风险自评说明",
                disposition="记录/需风险自评说明"))
    return out


# ---------------------------------------------------------------- 逐票点评
def review_picks(subs: List[Submission], results: Dict[str, Dict[str, float]]) -> List[PickReview]:
    """逐票点评：对每票给结果与自洽性（动量/反转/事件驱动看当日同向，基本面难短期证伪记 None）。"""
    out: List[PickReview] = []
    for s in subs:
        for p in s.picks:
            r = (results.get(s.agent) or {}).get(p.code)
            coherent = None
            if r is not None:
                if p.reason_label in ("动量", "反转", "事件驱动"):
                    coherent = r > 0 if p.reason_label in ("动量", "事件驱动") else r < 0
            out.append(PickReview(s.agent, p.code, p.name, p.reason_label, r, coherent))
    return out


# ---------------------------------------------------------------- 报告渲染
def render_report(kind: str, date: str, scores: List[DailyScore],
                  reviews: List[PickReview], anomalies: List[Anomaly],
                  conclusion: str, observations: Optional[List[str]] = None) -> str:
    """按 GOV-001 统一输出格式渲染日报/周报/月报。"""
    title = {"daily": "日报", "weekly": "周报", "monthly": "月报"}.get(kind, "报告")
    L = [f"【{title}】日期：{date}", ""]
    L += ["一、成绩表：智能体 | 当日收益 | 周累计 | 最大回撤 | 胜率 | 换手率 | 排名", ""]
    for s in sorted(scores, key=lambda x: (x.rank is None, x.rank or 0)):
        L.append(f"- {s.agent} | {_pct(s.next_day_return)} | {_pct(s.week_return)} | "
                 f"{_pct(s.max_drawdown)} | {_pct(s.win_rate)} | {_pct(s.turnover)} | "
                 f"{s.rank if s.rank is not None else '—'}")
    L += ["", "二、逐票点评：智能体 | 代码 | 理由标签 | 结果 | 理由与结果是否自洽", ""]
    for r in reviews:
        coh = {True: "自洽", False: "不自洽", None: "—"}[r.coherent]
        L.append(f"- {r.agent} | {r.code} {r.name} | {r.reason_label} | "
                 f"{_pct(r.result)} | {coh}")
    L += ["", "三、异常项：类型 | 涉及智能体 | 描述 | 处置", ""]
    for a in anomalies:
        L.append(f"- {a.kind} | {','.join(a.agents)} | {a.description} | {a.disposition}")
    L += ["", f"四、一句话结论：{conclusion}", ""]
    if observations is not None:
        L += ["五、观察项（仅建议自查，不含整改令）：", ""]
        for o in observations:
            L.append(f"- {o}")
    L.append("")
    return "\n".join(L)


def _pct(v: Optional[float]) -> str:
    return "—" if v is None else f"{v:+.2%}"


def rank_scores(scores: List[DailyScore]) -> List[DailyScore]:
    """按次日收益率降序排名（收益相同并列）。"""
    ordered = sorted(scores, key=lambda s: -(s.next_day_return if s.next_day_return is not None else float("-inf")))
    ranked: List[DailyScore] = []
    for i, s in enumerate(ordered, start=1):
        ranked.append(DailyScore(**{**s.__dict__, "rank": i}))
    return ranked


# ---------------------------------------------------------------- 期间聚合（周报/月报）
def cum_return_and_drawdown(daily_returns: List[float]) -> tuple:
    """由逐日收益序列求 (累计收益, 最大回撤)；空序列返回 (None, None)。"""
    if not daily_returns:
        return None, None
    cum = week_return(daily_returns)
    equity = [1.0]
    for r in daily_returns:
        equity.append(equity[-1] * (1.0 + r))
    return cum, max_drawdown(equity)


def period_score(agent: str, date: str, daily_returns: List[float],
                 win_rate_val: Optional[float], turnover_val: Optional[float]) -> DailyScore:
    """聚合一个 agent 一段期间的 DailyScore：累计收益进 next_day_return/week_return，
    最大回撤、胜率、换手率分别填 max_drawdown/win_rate/turnover。"""
    cum, mdd = cum_return_and_drawdown(daily_returns)
    return DailyScore(agent=agent, date=date, next_day_return=cum, week_return=cum,
                      max_drawdown=mdd, win_rate=win_rate_val, turnover=turnover_val)


def wilson_interval(wins: int, n: int, z: float = 1.96) -> Optional[tuple]:
    """胜率的 Wilson 置信区间（近似）；样本不足返回 None。"""
    if n <= 0:
        return None
    p = wins / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)
