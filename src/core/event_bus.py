"""
事件总线：发布/订阅，处理函数出错时向发布方报告
"""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class EventType(Enum):
    DATA_FETCHED = "data_fetched"
    SNAPSHOT_CREATED = "snapshot_created"
    SNAPSHOT_UPDATED = "snapshot_updated"
    SNAPSHOT_DELETED = "snapshot_deleted"
    FACTOR_CALCULATED = "factor_calculated"
    SIGNAL_GENERATED = "signal_generated"
    BACKTEST_COMPLETED = "backtest_completed"
    SCORING_COMPLETED = "scoring_completed"
    PLUGIN_LOADED = "plugin_loaded"
    PLUGIN_UNLOADED = "plugin_unloaded"


@dataclass
class Event:
    """事件"""
    type: EventType
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    source: str = ""


class EventBusError(RuntimeError):
    """一个或多个处理函数出错。所有处理函数都会被调用，之后统一抛出"""
    errors: List[tuple]

    def __init__(self, errors: List[tuple]):
        self.errors = errors
        lines = [f"{getattr(h, '__name__', h)}: {type(e).__name__}: {e}" for h, e in errors]
        super().__init__("事件处理函数出错：" + "; ".join(lines))


class EventBus:
    """按事件类型订阅，按优先级（数值大者先）依次调用处理函数"""

    def __init__(self):
        self._subscribers: Dict[EventType, List[tuple]] = {}
        self._last_timestamp: Optional[datetime] = None

    def _next_timestamp(self) -> datetime:
        """保证同一总线上连续发布的事件时间戳严格递增，避免时钟精度导致乱序"""
        now = datetime.now()
        if self._last_timestamp is not None and now <= self._last_timestamp:
            now = self._last_timestamp + timedelta(microseconds=1)
        self._last_timestamp = now
        return now

    def subscribe(self, event_type: EventType, handler: Callable, priority: int = 0) -> None:
        """处理函数可以是 async def handler(event) 或普通函数 handler(event)"""
        self._subscribers.setdefault(event_type, []).append((priority, handler))
        self._subscribers[event_type].sort(key=lambda x: -x[0])

    def unsubscribe(self, event_type: EventType, handler: Callable) -> None:
        self._subscribers[event_type] = [
            (p, h) for p, h in self._subscribers.get(event_type, []) if h != handler
        ]

    def get_subscriber_count(self, event_type: EventType) -> int:
        return len(self._subscribers.get(event_type, []))

    async def publish(self, event_type: EventType, payload: Dict[str, Any], source: str = "") -> Event:
        """发布事件并等待全部处理函数完成；有处理函数出错时抛出 EventBusError"""
        event = Event(type=event_type, payload=payload, source=source,
                      timestamp=self._next_timestamp())
        errors = []
        for _, handler in self._subscribers.get(event_type, []):
            try:
                if asyncio.iscoroutinefunction(handler):
                    await handler(event)
                else:
                    handler(event)
            except Exception as e:  # 记录后继续调用其余处理函数
                errors.append((handler, e))
        if errors:
            raise EventBusError(errors)
        return event
