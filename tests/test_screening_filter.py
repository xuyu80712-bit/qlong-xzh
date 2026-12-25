import pytest
from fastapi.testclient import TestClient

from src.data.screening_filter import (
    EXCLUDE_DESCRIPTION,
    build_query,
    filter_rows,
    is_excluded,
)
from src.services import api


@pytest.mark.parametrize(
    "code,name,sector",
    [
        ("300656", "民德电子", ""),
        ("301201", "诚达药业", ""),
        ("688272", "富吉瑞", ""),
        ("689009", "九号公司", ""),
        ("920111", "聚星科技", ""),
        ("830001", "北交所A", ""),
        ("200001", "B股A", ""),
        ("601166", "兴业银行", "银行"),
        ("000001", "平安银行", "银行"),
        ("600030", "中信证券", "证券"),
        ("601318", "中国平安", "保险"),
        ("002667", "*ST威领", ""),
        ("600001", "退市某某", ""),
    ],
)
def test_is_excluded_cold_stocks(code, name, sector):
    assert is_excluded(code, name, sector) is True


@pytest.mark.parametrize("code,name", [
    ("603992", "松霖科技"),
    ("600729", "重百集团"),
    ("002039", "黔源电力"),
    ("000002", "万科A"),
])
def test_is_excluded_keeps_mainboard(code, name):
    assert is_excluded(code, name, "") is False


def test_build_query_appends_once():
    q = build_query("股价5到20元")
    assert "股价5到20元" in q and "剔除" in q and "银行" in q
    assert build_query(q) == q
    assert build_query("股价5到20元", exclude_cold=False) == "股价5到20元"


def test_filter_rows_dedupes_and_removes_cold():
    rows = [
        {"code": "603992", "name": "松霖科技", "sector": ""},
        {"code": "603992", "name": "松霖科技", "sector": ""},
        {"code": "601166", "name": "兴业银行", "sector": "银行"},
        {"code": "300656", "name": "民德电子", "sector": ""},
    ]
    assert [r["code"] for r in filter_rows(rows)] == ["603992"]
    assert len(filter_rows(rows, exclude_cold=False)) == 3


def test_api_screening_default_excludes_cold(monkeypatch):
    seen = []

    class FakeClient:
        def screen_stocks_page(self, query, page_size, exclude_cold=True):
            seen.append(exclude_cold)
            return {"total": 2, "results": [
                {"code": "603992", "name": "松霖科技", "price": 19.99, "change": 2.83,
                 "market": 1, "sector": ""},
                {"code": "601166", "name": "兴业银行", "price": 19.77, "change": -0.9,
                 "market": 1, "sector": "银行"},
            ]}

    monkeypatch.setattr(api, "_get_tdx_client", lambda: FakeClient())
    client = TestClient(api.app)
    r = client.post("/api/screening", json={"query": "股价5到20元", "page_size": 3})
    assert r.status_code == 200
    body = r.json()
    assert body["exclude_cold"] is True
    assert [x["code"] for x in body["results"]] == ["603992"]

    r2 = client.post("/api/screening", json={"query": "股价5到20元", "page_size": 3,
                                             "exclude_cold": False})
    assert r2.status_code == 200
    assert len(r2.json()["results"]) == 2
    assert seen == [True, False]
    assert EXCLUDE_DESCRIPTION.startswith("已排除")
