"""四个选股智能体的策略实现（DEC-001：四体各自独立决策）。

每个策略函数接收主系统 15:30 统一快照，返回次日组合 picks。四体策略彼此独立，
字段缺失时优雅降级（该字段为 None 的标的跳过；候选为空则返回空组合）。
理由标签：A=动量、B=反转、C=基本面、D=事件驱动。
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional

from .models import MarketSnapshot, Pick, SnapshotQuote

DEFAULT_TOP_N = 3
# 总仓位 90%，留 10% 现金；等权分摊到 top_n 只
TOTAL_POSITION = 0.9

Strategy = Callable[[MarketSnapshot], List[Pick]]


def _field(q: SnapshotQuote, key: str) -> Optional[float]:
    v = getattr(q, key, None)
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _top(quotes: List[SnapshotQuote], key: str, reverse: bool, top_n: int,
         label: str, hold: int, reason_fn) -> List[Pick]:
    """按字段排序取 top_n，等权构造 picks；字段缺失的标的跳过。"""
    cands = [q for q in quotes if _field(q, key) is not None]
    if not cands:
        return []
    cands.sort(key=lambda q: _field(q, key), reverse=reverse)
    cands = cands[:top_n]
    w = round(TOTAL_POSITION / len(cands), 4)
    return [Pick(q.code, q.name, w, label, hold, reason_fn(q)) for q in cands]


def momentum_strategy(snap: MarketSnapshot, top_n: int = DEFAULT_TOP_N) -> List[Pick]:
    """A 动量：涨幅（pct_chg）领涨，追当日强势。"""
    def reason(q):
        return f"涨幅 {_field(q, 'pct_chg'):+.2f}% 领涨，动量强势"
    return _top(snap.quotes, "pct_chg", True, top_n, "动量", 1, reason)


def reversal_strategy(snap: MarketSnapshot, top_n: int = DEFAULT_TOP_N) -> List[Pick]:
    """B 反转：跌幅（pct_chg）最深，博超跌反弹。"""
    def reason(q):
        return f"跌幅 {_field(q, 'pct_chg'):+.2f}% 超跌，博反弹"
    return _top(snap.quotes, "pct_chg", False, top_n, "反转", 3, reason)


def fundamental_strategy(snap: MarketSnapshot, top_n: int = DEFAULT_TOP_N) -> List[Pick]:
    """C 基本面：流通市值（float_mv）最大，大盘稳健。"""
    def reason(q):
        return f"流通市值 {_field(q, 'float_mv') / 1e8:.0f} 亿，大盘稳健"
    return _top(snap.quotes, "float_mv", True, top_n, "基本面", 5, reason)


def event_driven_strategy(snap: MarketSnapshot, top_n: int = DEFAULT_TOP_N) -> List[Pick]:
    """D 事件驱动：换手率（turnover）异常放大，事件催化。"""
    def reason(q):
        return f"换手率 {_field(q, 'turnover'):.1f}% 异常放量，事件驱动"
    return _top(snap.quotes, "turnover", True, top_n, "事件驱动", 1, reason)


def default_strategies() -> Dict[str, Strategy]:
    """四体默认策略映射（A 动量 / B 反转 / C 基本面 / D 事件驱动）。"""
    return {
        "A": momentum_strategy,
        "B": reversal_strategy,
        "C": fundamental_strategy,
        "D": event_driven_strategy,
    }
