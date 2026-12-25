from fastapi.testclient import TestClient

from src.data.screening_filter import EXCLUDE_CLAUSE
from src.services import api
from src.strategy.emotion_picker import (
    REGIME_RULES,
    build_theme_query,
    choose_regime,
    pick_stocks,
)


def _review(score):
    return {"date": "2026-12-24", "market_light": {"score": score},
            "summary": {"market_status": "成长占优的震荡偏强"}}


def test_choose_regime_thresholds():
    assert choose_regime(_review(71)) == "attack"
    assert choose_regime(_review(57)) == "selective"
    assert choose_regime(_review(30)) == "defensive"
    assert choose_regime({}) == "selective"


def test_build_theme_query_has_price_and_exclusion():
    q = build_theme_query("减速器", "selective", 4, 15)
    assert "股价4到15元" in q
    assert "主力净流入" in q
    assert "涨幅1%到7%" in q
    assert "减速器" in q
    assert EXCLUDE_CLAUSE in q


def test_pick_stocks_ranks_by_net_inflow_and_filters():
    class FakeClient:
        def screen_stocks_page(self, query, page_size=20, exclude_cold=True):
            assert exclude_cold is True
            return {"total": 5, "results": [
                {"code": "600588", "name": "用友网络", "price": 9.78, "change": 3.82,
                 "sector": "@人工智能@", "net_inflow": 2.25e8},
                {"code": "002600", "name": "领益智造", "price": 11.64, "change": 3.56,
                 "sector": "@减速器@", "net_inflow": 1.84e8},
                {"code": "601360", "name": "三六零", "price": 9.07, "change": 5.71,
                 "sector": "@机器人概念@", "net_inflow": 2.20e8},
                {"code": "688272", "name": "富吉瑞", "price": 9.00, "change": 3.00,
                 "sector": "", "net_inflow": 9e8},
                {"code": "600000", "name": "高位股", "price": 12.00, "change": 9.50,
                 "sector": "", "net_inflow": 8e8},
                {"code": "600111", "name": "低价股", "price": 3.50, "change": 2.00,
                 "sector": "", "net_inflow": 7e8},
                {"code": "600222", "name": "资金流出", "price": 10.00, "change": 2.00,
                 "sector": "", "net_inflow": -1e8},
            ]}

    out = pick_stocks(top_n=3, price_min=4, price_max=15,
                      review=_review(57), client=FakeClient())
    assert out["regime"] == "selective"
    assert out["market_score"] == 57
    assert out["price_range"] == [4, 15]
    assert [r["code"] for r in out["results"]] == ["600588", "601360", "002600"]
    assert out["candidate_total"] == 3
    assert all(4 <= r["price"] <= 15 for r in out["results"])
    assert all(REGIME_RULES["selective"]["chg_min"] <= r["change"] <= REGIME_RULES["selective"]["chg_max"]
               for r in out["results"])


def test_api_screening_smart(monkeypatch):
    from src.strategy import emotion_picker
    monkeypatch.setattr(emotion_picker, "pick_stocks", lambda **kw: {
        "regime": "selective", "regime_label": "精选", "rule_note": "主线资金跟随",
        "market_score": 57, "market_status": "成长占优的震荡偏强",
        "price_range": [4, 15], "themes": ["减速器"], "as_of": "2026-12-24",
        "candidate_total": 1, "errors": [],
        "results": [{"code": "600588", "name": "用友网络", "price": 9.78,
                     "change": 3.82, "sector": "@人工智能@", "net_inflow": 2.25e8,
                     "theme": "人工智能"}],
    })
    r = TestClient(api.app).get("/api/screening/smart?top_n=3&price_min=4&price_max=15")
    assert r.status_code == 200
    body = r.json()
    assert body["exclude_cold"] is True
    assert body["results"][0]["code"] == "600588"
    assert "score" in body["results"][0]
