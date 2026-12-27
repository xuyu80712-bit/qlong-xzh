"""选股器 API 冒烟测试：选股端点结构、策略目录、鉴权令牌（均离线、不触网）。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from src.services.api import app


def _mock_tdx_screen(monkeypatch):
    """把通达信自然语言选股打桩成固定结果，避免真实网络调用。"""

    class _FakeTDX:
        def screen_stocks_page(self, query, page_size, exclude_cold=True):
            return {
                "total": 2,
                "results": [
                    {"code": "600519", "name": "贵州茅台", "price": 1500.0, "sector": "白酒"},
                    {"code": "000858", "name": "五粮液", "price": 120.0, "sector": "白酒"},
                ],
                "provider": "tdx",
                "degraded": False,
                "as_of": "2026-12-25",
            }

    monkeypatch.setattr("src.services.api._tdx_client", _FakeTDX())


def test_screening_market_endpoint(monkeypatch):
    _mock_tdx_screen(monkeypatch)
    c = TestClient(app)
    r = c.post("/api/screening", json={"query": "白酒", "scope": "market"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2
    assert body["match_total"] == 2
    assert body["provider"] == "tdx"
    assert body["results"][0]["code"] == "600519"
    assert body["results"][0]["score"] is None


def test_strategy_catalog_endpoint():
    c = TestClient(app)
    r = c.get("/api/strategy-catalog")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 9
    names = [cat["name"] for cat in body["categories"]]
    assert "拐点抄底" in names and "资金异动" in names
    # 每个大类都有子策略与模块映射
    assert all(cat["sub_strategies"] for cat in body["categories"])
    assert all(cat["mapping"]["module"] for cat in body["categories"])


def test_strategy_catalog_tool_discovery():
    c = TestClient(app)
    r = c.get("/api/tools/catalog")
    assert r.status_code == 200
    tools = {t["name"] for t in r.json()["tools"]}
    assert "strategy_catalog" in tools
    r2 = c.post("/api/tools/call", json={"name": "strategy_catalog", "arguments": {}})
    assert r2.status_code == 200 and r2.json()["count"] == 9


def test_api_auth_token(monkeypatch):
    monkeypatch.setattr("src.services.api._API_AUTH_TOKEN", "s3cret")
    c = TestClient(app)
    # 未带令牌被拒
    assert c.get("/api/plugins").status_code == 401
    # 健康检查豁免
    assert c.get("/api/health").status_code == 200
    # 两种令牌头均可通过
    assert c.get("/api/plugins", headers={"X-API-Token": "s3cret"}).status_code == 200
    assert c.get("/api/plugins", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert c.get("/api/plugins", headers={"Authorization": "Bearer wrong"}).status_code == 401
