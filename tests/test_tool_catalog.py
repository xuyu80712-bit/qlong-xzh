"""工具发现目录与统一分发接口单测。"""
from fastapi.testclient import TestClient

from src.services import api


def test_tools_catalog_returns_core_screening_tools():
    r = TestClient(api.app).get("/api/tools/catalog")
    assert r.status_code == 200
    d = r.json()
    assert d["discovery"] == "catalog" and d["count"] == len(d["tools"])
    names = {t["name"] for t in d["tools"]}
    assert {"screen_stocks", "screen_smart", "screen_tech", "market_review", "stock_news"} <= names


def test_tools_call_dispatches_to_existing_logic(monkeypatch):
    monkeypatch.setattr(api, "screening", lambda req: {"ok": "screen", "query": req.query})
    monkeypatch.setattr(api, "screening_smart", lambda **kw: {"ok": "smart", **kw})
    monkeypatch.setattr(api, "screening_tech", lambda **kw: {"ok": "tech", **kw})
    monkeypatch.setattr(api, "get_market_review", lambda date=None: {"ok": "review", "date": date})
    monkeypatch.setattr(api, "get_stock_news", lambda date=None: {"ok": "news", "date": date})
    client = TestClient(api.app)

    assert client.post("/api/tools/call", json={"name": "screen_stocks",
                                                "arguments": {"query": "股价4到15元"}}).json() == {
        "ok": "screen", "query": "股价4到15元"}
    assert client.post("/api/tools/call", json={"name": "screen_smart",
                                                "arguments": {"top_n": 2}}).json() == {
        "ok": "smart", "top_n": 2}
    assert client.post("/api/tools/call", json={"name": "screen_tech",
                                                "arguments": {"price_max": 12}}).json() == {
        "ok": "tech", "price_max": 12}
    assert client.post("/api/tools/call", json={"name": "market_review"}).json()["ok"] == "review"
    assert client.post("/api/tools/call", json={"name": "stock_news",
                                                "arguments": {"date": "2026-12-24"}}).json()["date"] == "2026-12-24"


def test_tools_call_rejects_unknown_and_invalid_arguments():
    client = TestClient(api.app)
    assert client.post("/api/tools/call", json={"name": "not_exist"}).status_code == 404
    assert client.post("/api/tools/call", json={"name": "screen_stocks",
                                                "arguments": {"page_size": "bad"}}).status_code == 400


def test_tools_call_dispatches_daily_picks_and_history(monkeypatch):
    monkeypatch.setattr(api, "get_daily_picks_archive", lambda: {"ok": "archive"})
    monkeypatch.setattr(api, "get_daily_picks_by_date", lambda date: {"ok": "daily", "date": date})
    monkeypatch.setattr(api, "get_stock_profile_history", lambda code: {"ok": "history", "code": code})
    client = TestClient(api.app)

    assert client.post("/api/tools/call", json={"name": "daily_picks"}).json() == {"ok": "archive"}
    assert client.post("/api/tools/call",
                       json={"name": "daily_picks", "arguments": {"date": "2026-12-24"}}).json() == {
        "ok": "daily", "date": "2026-12-24"}
    assert client.post("/api/tools/call",
                       json={"name": "stock_profile_history", "arguments": {"code": "603809"}}).json() == {
        "ok": "history", "code": "603809"}
