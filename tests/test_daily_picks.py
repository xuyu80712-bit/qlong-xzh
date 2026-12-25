"""每日选股归档测试（纯函数 + 临时目录，不依赖外部行情）"""
import pytest
from fastapi.testclient import TestClient

from src.strategy import daily_picks
from src.services import api


SMART = {
    "as_of": "2026-12-24", "regime": "selected", "regime_label": "精选档",
    "market_score": 57, "rule_note": "主线资金跟随 + 不追高", "candidate_total": 12,
    "themes": ["减速器", "汽车零部件"], "errors": [],
    "results": [
        {"code": "600588", "name": "用友网络", "price": 9.78, "change": 2.31,
         "net_inflow": 52100000.0, "turnover": 3.1, "volume_ratio": 1.4,
         "sector": "软件开发", "theme": "人工智能"},
        {"code": "603809", "name": "豪能股份", "price": 10.93, "change": 4.69,
         "net_inflow": 63739000.0, "turnover": 8.74, "volume_ratio": 1.487,
         "sector": "汽车零部件", "theme": "减速器"},
    ],
}

TECH = {
    "as_of": "2026-12-24", "rule_name": "8 条件技术形态选股",
    "hard_match_total": 8, "shape_match_total": 4, "strict_all_match_total": 0,
    "notes": ["条件5以价涨量增代理"],
    "results": [
        {"code": "603809", "name": "豪能股份", "price": 10.93, "change": 4.69,
         "net_inflow": 63739000.0, "turnover": 8.74, "volume_ratio": 1.487,
         "sector": "汽车零部件", "matched_summary": "8/8（条件5为价涨量增代理）"},
        {"code": "002530", "name": "金财互联", "price": 7.41, "change": 3.2,
         "net_inflow": 21000000.0, "turnover": 6.2, "volume_ratio": 1.8,
         "sector": "软件开发", "matched_summary": "7/8"},
    ],
}


@pytest.fixture
def daily_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(daily_picks, "DAILY_DIR", str(tmp_path))
    return tmp_path


def test_save_merge_and_read(daily_dir):
    p = daily_picks.save_daily_picks("2026-12-24", SMART, TECH)
    assert p["as_of"] == "2026-12-24"
    assert p["market"]["score"] == 57
    assert len(p["picks"]) == 3  # 600588, 603809(合并), 002530
    merged = next(x for x in p["picks"] if x["code"] == "603809")
    assert merged["methods"] == ["smart", "tech"]
    assert merged["net_inflow_wan"] == pytest.approx(6373.9)
    assert "8/8" in merged["matched_summary"]
    assert len(merged["reasons"]) == 2
    assert (daily_dir / "2026-12-24.json").exists()
    assert daily_picks.get_daily_picks()["date"] == "2026-12-24"
    assert daily_picks.get_daily_picks("2026-12-24")["picks"] == p["picks"]
    assert daily_picks.get_daily_picks("2026-12-23") is None


def test_list_sorted_newest_first(daily_dir):
    daily_picks.save_daily_picks("2026-12-23", SMART, TECH)
    daily_picks.save_daily_picks("2026-12-24", SMART, TECH)
    items = daily_picks.list_daily_picks()
    assert items["total"] == 2
    assert [x["date"] for x in items["dates"]] == ["2026-12-24", "2026-12-23"]
    assert all(x["count"] == 3 for x in items["dates"])


def test_invalid_date(daily_dir):
    with pytest.raises(ValueError):
        daily_picks.save_daily_picks("20261224", SMART, TECH)
    with pytest.raises(ValueError):
        daily_picks.get_daily_picks("20261224")


def test_api_daily_picks(daily_dir):
    daily_picks.save_daily_picks("2026-12-24", SMART, TECH)
    client = TestClient(api.app)
    r = client.get("/api/daily-picks")
    assert r.status_code == 200 and r.json()["total"] == 1
    assert r.json()["latest"]["date"] == "2026-12-24"
    assert client.get("/api/daily-picks/2026-12-24").status_code == 200
    assert client.get("/api/daily-picks/2026-12-23").status_code == 404
    assert client.get("/api/daily-picks/20261224").status_code == 400
    cat = client.get("/api/tools/catalog").json()
    assert any(t["name"] == "daily_picks" for t in cat["tools"])
