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
    t_first = now + timedelta(seconds=3)
    t_second = now + timedelta(seconds=5)

    async def go():
        await svc.start()
        await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000", "signal_type": "BUY", "score": 90,
                                                       "factors": {"momentum": 0.2},
                                                       "timestamp": t_first.isoformat()})
        await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000", "signal_type": "SELL", "score": 30,
                                                       "timestamp": t_second.isoformat()})
        await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000", "signal_type": "BUY", "score": 60,
                                                       "timestamp": now.isoformat()})
        await svc.stop()

    run(go())
    assert svc.get_signal_summary()["by_stock"] == {"600000": 3}
    assert [s.score for s in svc.get_stock_signals("600000")] == [30, 90, 60]   # 按时间倒序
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


def test_json_store_delete_returns_removed_count(tmp_path):
    from src.services.store import JsonStore
    s = JsonStore(str(tmp_path / "x.json"))
    s.upsert({"code": "A", "qty": 1}, "code")
    s.upsert({"code": "B", "qty": 2}, "code")
    assert s.delete("code", "A") == 1
    assert s.delete("code", "NOPE") == 0
    assert [d["code"] for d in s.all()] == ["B"]


def test_scoring_accepts_camelcase_asOf():
    client = TestClient(app)
    body = {"rows": [{"date": "2024-01-01", "stock": "A", "close": 1}],
            "universe": ["A"], "asOf": "2024-01-01"}
    r = client.post("/api/scoring", json=body)
    assert r.status_code == 200
    assert r.json()["results"][0]["score_unavailable"] is True


def test_aggregated_score_uses_full_window():
    svc = SignalMonitorService()
    now = datetime.now()
    svc._aggregated_signals["X"] = [
        SignalEvent(timestamp=now - timedelta(days=3), stock="X", signal_type="BUY", score=80.0),
        SignalEvent(timestamp=now - timedelta(days=10), stock="X", signal_type="BUY", score=20.0),
    ]
    score30 = svc.get_aggregated_score("X", window_days=30)
    assert score30 is not None and 20.0 < score30 < 80.0  # 30 天窗口含两笔
    assert svc.get_aggregated_score("X", window_days=7) == pytest.approx(80.0)  # 7 天窗口仅含 3 天前那笔


def test_signals_rejects_non_positive_limit():
    from src.services.api import app
    client = TestClient(app)
    assert client.get("/api/signals", params={"limit": 0}).status_code == 400
    assert client.get("/api/signals", params={"limit": -1}).status_code == 400


def test_settings_redaction_and_mask_preserves_secret(monkeypatch):
    from src.services import api
    from src.services.api import app
    store = {}
    monkeypatch.setattr(api, "_load_settings",
                        lambda: {**api._DEFAULT_SETTINGS, "mx_apikey": "real_key"})
    monkeypatch.setattr(api, "_save_settings", lambda d: store.update(d))
    client = TestClient(app)

    s = client.get("/api/settings").json()
    assert s["mx_apikey"] == "***"

    # 掩码回传不覆盖真实值
    r = client.post("/api/settings", json={"mx_apikey": "***", "stock_list": "600519"}).json()
    assert r["mx_apikey"] == "***"
    assert store["mx_apikey"] == "real_key"
    assert store["stock_list"] == "600519"

    # 提供新值则覆盖
    client.post("/api/settings", json={"mx_apikey": "new_key"})
    assert store["mx_apikey"] == "new_key"
