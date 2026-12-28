"""热点主线数据引擎单测：移植 热点主线.html 口径、评分体系、降级与快照落盘。"""
import json

import pytest

from src.data import hot_mainline as hm
from src.services.api import app, TOOL_CATALOG


def test_recent_trading_days_skips_weekend():
    days = hm.recent_trading_days("2026-12-28", 5)
    assert len(days) == 5
    assert days[0] == "2026-12-28"
    assert "2026-12-26" not in days and "2026-12-27" not in days


def test_score_board_tiers_and_rating():
    strong = {"total": 40, "flow": 5e8, "change": 5.0, "up": 18, "down": 2}
    sc = hm.score_board(strong, 5)
    assert sc["total"] == 70 and sc["rating"] == "【主线候选】"
    assert sc["parts"] == {"td": 25, "fund": 20, "indep": 15, "breadth": 10, "logic": 0.0}
    sc_logic = hm.score_board(strong, 5, logic=10)
    assert sc_logic["total"] == 80 and sc_logic["rating"] == "【核心主线】"
    mid = {"total": 4, "flow": 0.5e8, "change": 1.0, "up": 6, "down": 6}
    sc2 = hm.score_board(mid, 5)
    assert sc2["total"] == 31 and sc2["rating"] == "【脉冲一日游】"
    no_td = hm.score_board({"flow": 0, "change": 0, "up": 0, "down": 0}, 5, no_td=True)
    assert no_td["parts"]["td"] == "—" and 0 <= no_td["total"] <= 70


def test_score_theme_weights():
    em = {"锂电池": {"code": "BK1034", "flow": 1e9, "up": 20, "down": 2}}
    sc = hm.score_theme({"name": "锂电池", "limitup": 10, "change": 10, "hotValue": 500},
                        1000, em)
    assert sc["strength"] == 50
    assert sc["rating"] == "支线题材"
    assert sc["emCode"] == "BK1034"
    full = hm.score_theme({"name": "锂电池", "limitup": 20, "change": 20, "hotValue": 1000},
                          1000, em)
    assert full["strength"] == 100 and full["rating"] == "核心主线"


def test_build_xu_plates_mainline_and_near():
    daily = [
        {"date": "2026-12-28", "counts": {"锂电池": 12}, "stocks": [
            {"code": "002733", "boards": ["锂电池"], "lu_days": 2, "mdBoards": 2,
             "plateReason": "政策催化"}]},
        {"date": "2026-12-25", "counts": {"锂电池": 11}, "stocks": []},
        {"date": "2026-12-24", "counts": {"锂电池": 2}, "stocks": []},
    ]
    plates = hm.build_xu_plates(daily, {"锂电池": 25}, ml_thr=10, ml_mode="all")
    assert len(plates) == 1
    p = plates[0]
    assert p["mainline"] is False and p["near"] is True
    assert p["lianban"] == 1 and p["maxBoard"] == 2
    assert p["reason"] == "政策催化"
    all_days = hm.build_xu_plates(daily[:2], {"锂电池": 23}, ml_thr=10, ml_mode="all")
    assert all_days[0]["mainline"] is True


def test_match_em_board_handles_short_name_and_alias():
    boards = [
        {"code": "BK0481", "name": "汽车零部件"},
        {"code": "BK1528", "name": "其他汽车零部件"},
        {"code": "BK1033", "name": "锂电池"},
    ]
    assert hm.match_em_board("汽车零部", boards)["code"] == "BK0481"
    assert hm.match_em_board("锂电", boards)["code"] == "BK1033"
    assert hm.match_em_board("国产芯片", [{"code": "BK1036", "name": "半导体概念"}])["code"] == "BK1036"
    assert hm.match_em_board("国产芯片", [{"code": "BK1036", "name": "半导体概念"},
                                      {"code": "BK1038", "name": "国产芯片"}])["code"] == "BK1038"
    assert hm.match_em_board("量子通信", [{"code": "BK1036", "name": "半导体概念"}]) is None


def test_attach_em_to_xu_updates_strength():
    xu = [{"name": "汽车零部", "total": 20, "strength": 0, "rating": "—"}]
    boards = [{"code": "BK0481", "name": "汽车零部件", "change": 4.5,
               "flow": 4e8, "up": 20, "down": 3, "lead": "广东鸿图", "leadChg": 10.0}]
    hm.attach_em_to_xu(xu, boards, 5)
    assert xu[0]["emCode"] == "BK0481"
    assert xu[0]["strength"] == 61
    assert xu[0]["rating"] == "【支线题材】"


def test_fetch_limitup_pool_falls_back_to_em(monkeypatch):
    monkeypatch.setattr(hm, "_XU_AVAILABLE", False)
    monkeypatch.setattr(hm, "_get_json", lambda url, timeout=12.0: {
        "data": {"pool": [
            {"c": "002101", "n": "广东鸿图", "p": 10660, "zdp": 10.01, "lbc": 4,
             "fbt": 92500, "fund": 219323274, "hs": 2.2, "hybk": "汽车零部"},
            {"c": "000001", "n": "某股", "p": 1000, "zdp": 10.0, "lbc": 1,
             "hybk": "其他"},
        ]}})
    res = hm.fetch_limitup_pool("2026-12-28")
    assert res["em_only"] is True and res["source"].startswith("东财涨停池")
    assert len(res["stocks"]) == 1 and res["stocks"][0]["code"] == "002101"
    assert res["stocks"][0]["price"] == pytest.approx(10.66)
    assert res["stocks"][0]["firstLuStr"] == "09:25"
    assert res["counts"] == {"汽车零部": 1}


def test_build_snapshot_offline_and_mainline_heat(tmp_path, monkeypatch):
    monkeypatch.setattr(hm, "SNAPSHOT_DIR", tmp_path)
    monkeypatch.setattr(hm, "is_trading_day", lambda compact: True)
    monkeypatch.setattr(hm, "recent_trading_days", lambda end, n: ["2026-12-28", "2026-12-25"])
    one = {"date": "2026-12-28", "counts": {"汽车零部": 20}, "stocks": [
        {"code": "002101", "name": "广东鸿图", "boards": ["汽车零部"], "lu_days": 1,
         "mdBoards": 1, "plateReason": "消息催化"}], "raw": 12,
        "source": "东财涨停池(push2ex)", "em_only": True}
    monkeypatch.setattr(hm, "fetch_limitup_pool", lambda d, use_xu=True: one)
    monkeypatch.setattr(hm, "fetch_all_boards", lambda: [
        {"code": "BK0481", "name": "汽车零部件", "change": 5.0, "flow": 5e8,
         "up": 20, "down": 2, "lead": "广东鸿图", "leadChg": 10.0, "kind": "industry"}])
    monkeypatch.setattr(hm, "fetch_themes", lambda: [
        {"name": "高端装备", "hotValue": 900, "hotRank": 2, "limitup": 8, "change": 6.0}])

    sn = hm.build_snapshot("2026-12-28", n_days=2, save=True)
    assert sn["status"] == "ok" and sn["mainline_count"] == 1
    assert (tmp_path / "hot_mainline_20261228.json").exists()
    assert (tmp_path / "latest.json").exists()
    heat = hm.mainline_heat_for(["002101", "999999"], sn)
    assert heat["002101"]["best_strength"] == 70
    assert heat["002101"]["mainline"] is True
    assert "999999" not in heat
    assert hm.load_snapshot("2026-12-28")["date"] == "2026-12-28"


def test_api_exposes_hot_mainline_routes_and_tool():
    names = {getattr(r, "path", "") for r in app.routes}
    assert {"/api/hot-mainline", "/api/hot-mainline/refresh", "/hot-mainline"} <= names
    assert any(t["name"] == "hot_mainline" for t in TOOL_CATALOG)
