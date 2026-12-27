"""
信号监控服务：记录信号、按股票聚合、计算加权得分

信号来源有两种：
- 提供 event_bus 时，start() 会订阅 SIGNAL_GENERATED 事件，payload 约定为
  {"stock": 股票代码, "signal_type": 信号类型, "score": 分数, "factors": {因子名: 值}, "timestamp": 可选的 ISO 时间}
- 也可以直接调用 publish_signal(event)
"""
import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from src.core.event_bus import EventBus, EventType

logger = logging.getLogger(__name__)

MIN_WEIGHT_SECONDS = 1.0  # 加权时时间差的最小值，避免除零


@dataclass
class SignalEvent:
    timestamp: datetime
    stock: str
    signal_type: str
    score: float
    factors: Dict[str, float] = field(default_factory=dict)
    context: Dict[str, Any] = field(default_factory=dict)


class SignalMonitorService:
    def __init__(self, event_bus: Optional[EventBus] = None, max_recent: int = 1000):
        self.event_bus = event_bus
        self._subscribers: Dict[str, List[Callable]] = {}
        self._recent_signals: deque = deque(maxlen=max_recent)
        self._aggregated_signals: Dict[str, List[SignalEvent]] = {}
        self._max_stock_signals = max_recent
        self._running = False

    async def start(self) -> None:
        """启动服务；有事件总线时订阅信号事件"""
        if self.event_bus is not None:
            self.event_bus.subscribe(EventType.SIGNAL_GENERATED, self._on_bus_event)
        self._running = True
        logger.info("SignalMonitorService started")

    async def stop(self) -> None:
        if self.event_bus is not None:
            self.event_bus.unsubscribe(EventType.SIGNAL_GENERATED, self._on_bus_event)
        self._running = False
        logger.info("SignalMonitorService stopped")

    async def _on_bus_event(self, event) -> None:
        p = event.payload
        missing = [k for k in ("stock", "signal_type", "score") if k not in p]
        if missing:
            raise ValueError(f"信号事件缺少字段: {', '.join(missing)}")
        ts = pd_timestamp(p.get("timestamp")) if "timestamp" in p else event.timestamp
        await self.publish_signal(SignalEvent(
            timestamp=ts, stock=str(p["stock"]), signal_type=str(p["signal_type"]),
            score=float(p["score"]), factors=dict(p.get("factors") or {})))

    async def subscribe(self, event_type: str, callback: Callable) -> None:
        """订阅信号回调；回调可以是 async def callback(event) 或普通函数"""
        self._subscribers.setdefault(event_type, []).append(callback)

    async def unsubscribe(self, event_type: str, callback: Callable) -> None:
        self._subscribers[event_type] = [cb for cb in self._subscribers.get(event_type, []) if cb != callback]

    async def publish_signal(self, event: SignalEvent) -> None:
        """记录一条信号并通知订阅者"""
        self._recent_signals.append(event)
        lst = self._aggregated_signals.setdefault(event.stock, [])
        lst.append(event)
        if len(lst) > self._max_stock_signals:
            del lst[:-self._max_stock_signals]
        for callback in self._subscribers.get(event.signal_type, []) + self._subscribers.get("signal", []):
            if asyncio.iscoroutinefunction(callback):
                await callback(event)
            else:
                callback(event)

    def get_recent_signals(self, stock: Optional[str] = None, since: Optional[datetime] = None,
                           limit: int = 100) -> List[SignalEvent]:
        signals = list(self._recent_signals)
        if stock:
            signals = [s for s in signals if s.stock == stock]
        if since:
            signals = [s for s in signals if s.timestamp >= since]
        return signals[-limit:] if limit else signals

    def get_stock_signals(self, stock: str, since: Optional[datetime] = None, days: int = 7) -> List[SignalEvent]:
        events = self._aggregated_signals.get(stock, [])
        cutoff = since or datetime.now() - timedelta(days=days)
        events = [e for e in events if e.timestamp >= cutoff]
        return sorted(events, key=lambda e: e.timestamp, reverse=True)

    def get_aggregated_score(self, stock: str, since: Optional[datetime] = None, window_days: int = 30) -> Optional[float]:
        """近期信号的加权平均分，时间越近权重越大（权重 = 1 / 距今秒数）"""
        now = datetime.now()
        recent = self.get_stock_signals(stock, since, days=window_days)
        if not recent:
            return None
        weights = [1.0 / max((now - e.timestamp).total_seconds(), MIN_WEIGHT_SECONDS) for e in recent]
        return sum(e.score * w for e, w in zip(recent, weights)) / sum(weights)

    def get_top_signals(self, top_n: int = 10, since: Optional[datetime] = None, min_score: float = 0.0) -> List[SignalEvent]:
        filtered = [s for s in self.get_recent_signals(since=since, limit=0) if s.score >= min_score]
        return sorted(filtered, key=lambda s: s.score, reverse=True)[:top_n]

    def get_signal_summary(self, since: Optional[datetime] = None) -> Dict[str, Any]:
        signals = self.get_recent_signals(since=since, limit=0)
        if not signals:
            return {"total": 0, "by_type": {}, "by_stock": {}}
        by_type: Dict[str, int] = {}
        by_stock: Dict[str, int] = {}
        for s in signals:
            by_type[s.signal_type] = by_type.get(s.signal_type, 0) + 1
            by_stock[s.stock] = by_stock.get(s.stock, 0) + 1
        scores = [s.score for s in signals]
        return {"total": len(signals), "by_type": by_type, "by_stock": by_stock,
                "avg_score": sum(scores) / len(scores), "max_score": max(scores), "min_score": min(scores)}


def pd_timestamp(value: Any) -> datetime:
    """把 ISO 字符串或时间戳转成 datetime"""
    import pandas as pd
    return pd.Timestamp(value).to_pydatetime()
