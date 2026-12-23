import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from src.core.event_bus import EventBus, EventType
from src.services.api import app
from src.services.signalMonitorService import SignalEvent, SignalMonitorService


def run(coro):
    return asyncio.run(coro)


def test_service_subscribes_to_event_bus_and_aggregates():
    bus = EventBus()
    svc = SignalMonitorService(bus)
    now = datetime.now() - timedelta(seconds=10)

    async def go():
        await svc.start()
        await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000", "signal_type": "BUY", "score": 90,
                                                       "factors": {"momentum": 0.2}})
        await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000", "signal_type": "SELL", "score": 30})
        await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000", "signal_type": "BUY", "score": 60,
                                                       "timestamp": now.isoformat()})
        await svc.stop()

    run(go())
    assert svc.get_signal_summary()["by_stock"] == {"600000": 3}
    assert [s.score for s in svc.get_stock_signals("600000")] == [90, 30, 60]   # 按时间倒序
    score = svc.get_aggregated_score("600000")
    assert 30 < score < 90                                   # 近期权重更高


def test_event_with_missing_fields_is_reported():
    bus = EventBus()
    svc = SignalMonitorService(bus)

    async def go():
        await svc.start()
        try:
            await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "X"})
        finally:
            await svc.stop()

    with pytest.raises(Exception):
        run(go())
    assert svc.get_signal_summary()["total"] == 0


def test_callbacks_and_time_weighting():
    svc = SignalMonitorService()
    got = []

    async def cb(event):
        got.append(event.stock)

    async def go():
        await svc.subscribe("BUY", cb)
        await svc.publish_signal(SignalEvent(timestamp=datetime.now(), stock="A", signal_type="BUY", score=1.0))
        await svc.publish_signal(SignalEvent(timestamp=datetime.now(), stock="A", signal_type="BUY", score=1.0))

    run(go())
    assert got == ["A", "A"]
    assert svc.get_aggregated_score("A") == pytest.approx(1.0)   # 时间差为 0 时不会除零


def test_http_api_end_to_end():
    client = TestClient(app)
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/plugins").json()
    assert client.post("/api/dsl/parse", json={"expression": "close.pct_change() > 0.05"}).json()["is_valid"] is True

    dates = [str(d.date()) for d in __import__("pandas").date_range("2024-01-01", periods=300, freq="B")]
    body = {"dates": dates, "close": [10 + i * 0.01 for i in range(300)], "signals": [1] * 300,
            "sample_out_sizes": [50], "rolling_window": 100}
    res = client.post("/api/backtest", json=body)
    assert res.status_code == 200 and res.json()["count"] == 4
    assert client.post("/api/backtest", json={"dates": ["2024-01-01"], "close": [1], "signals": [2]}).status_code == 400
    assert client.post("/api/scoring", json={"rows": [{"date": "2024-01-01", "stock": "A", "close": 1}],
                                             "universe": ["A"], "as_of": "2024-01-01"}).json()["results"][0]["score_unavailable"] is True
    assert client.get("/api/signals").json()["total"] == 0
