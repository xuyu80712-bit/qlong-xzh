import asyncio

import pytest

from src.core.event_bus import EventBus, EventBusError, EventType


def run(coro):
    return asyncio.run(coro)


def test_subscribe_and_publish_delivers_payload():
    bus = EventBus()
    got = []

    async def handler(event):
        got.append(event.payload)

    bus.subscribe(EventType.DATA_FETCHED, handler)
    run(bus.publish(EventType.DATA_FETCHED, {"a": 1}))
    assert got == [{"a": 1}]
    assert bus.get_subscriber_count(EventType.DATA_FETCHED) == 1


def test_sync_handler_and_priority_order():
    bus = EventBus()
    order = []
    bus.subscribe(EventType.DATA_FETCHED, lambda e: order.append("low"), priority=0)
    bus.subscribe(EventType.DATA_FETCHED, lambda e: order.append("high"), priority=5)
    run(bus.publish(EventType.DATA_FETCHED, {}))
    assert order == ["high", "low"]


def test_unsubscribe():
    bus = EventBus()
    h = lambda e: None
    bus.subscribe(EventType.DATA_FETCHED, h)
    bus.unsubscribe(EventType.DATA_FETCHED, h)
    assert bus.get_subscriber_count(EventType.DATA_FETCHED) == 0


def test_handler_error_is_reported_to_publisher_and_other_handlers_still_run():
    bus = EventBus()
    seen = []

    def bad(e):
        raise RuntimeError("boom")

    bus.subscribe(EventType.DATA_FETCHED, bad, priority=1)
    bus.subscribe(EventType.DATA_FETCHED, lambda e: seen.append(1), priority=0)
    with pytest.raises(EventBusError) as info:
        run(bus.publish(EventType.DATA_FETCHED, {}))
    assert "boom" in str(info.value)
    assert seen == [1]


def test_publish_10001_times_does_not_block():
    bus = EventBus()
    bus.subscribe(EventType.DATA_FETCHED, lambda e: None)

    async def go():
        for i in range(10001):
            await bus.publish(EventType.DATA_FETCHED, {"i": i})

    run(go())
    assert True


def test_publish_timestamps_are_strictly_increasing():
    bus = EventBus()
    timestamps = []
    bus.subscribe(EventType.DATA_FETCHED, lambda e: timestamps.append(e.timestamp))

    async def go():
        for i in range(20):
            await bus.publish(EventType.DATA_FETCHED, {"i": i})

    run(go())
    assert all(a < b for a, b in zip(timestamps, timestamps[1:]))
