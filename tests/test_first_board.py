"""昨日首板池：连板数据解析、首板判定、池构造与 API 端点单测。"""
from __future__ import annotations

import json

import pytest

from src.strategy import first_board as fb
from src.strategy import auction_picks as ap

_FIRST_BOARD = [("002212", "天融信"), ("002708", "光洋股份"), ("002724", "海洋王"),
                ("601777", "千里科技"), ("603009", "北特科技"), ("603106", "恒银股份")]


@pytest.fixture(autouse=True)
def fixed_pool(tmp_path, monkeypatch):
    """首板池用固定样例：var/ 下的真实首板池每个交易日都会按行情重建，测试不得依赖其内容。"""
    pool = {
        "base_date": "2026-12-24",
        "first_board": [{"code": c, "name": n, "board": "网安 / 量子科技", "streak_days": 1.0} for c, n in _FIRST_BOARD],
        "first_board_count": len(_FIRST_BOARD),
        "excluded_limit_up": [{"code": "002017", "name": "东信和平", "streak_days": 2.0},
                              {"code": "002086", "name": "东方海洋", "streak_days": 2.0}],
        "excluded_count": 2,
    }
    path = tmp_path / "prev_day_first_board.json"
    path.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(fb, "POOL_FILE", path)


def _sample_data():
    return {"data": [
        {"columns": ["东信和平(002017.SZ)", "2026-12-24(日)", "2026-12-23(日)", "2026-12-22(日)"],
         "items": [["是否涨停", "是", "是", "否"], ["连续涨停天数", "2天", "1天", "0天"],
                   ["涨跌幅", "10.01%", "10.03%", "-10.02%"]]},
        {"columns": ["恒银科技(603106.SH)", "2026-12-24(日)", "2026-12-23(日)", "2026-12-22(日)"],
         "items": [["是否涨停", "是", "否", "否"], ["连续涨停天数", "1天", "0天", "0天"],
                   ["涨跌幅", "9.97%", "2.44%", "-3.10%"]]},
    ]}


def test_parse_limitup_streak():
    d = fb.parse_limitup_streak(_sample_data())
    assert set(d) == {"002017", "603106"}
    assert d["002017"]["dates"] == ["2026-12-24", "2026-12-23", "2026-12-22"]
    assert d["002017"]["streak_by_date"]["2026-12-24"] == 2
    assert d["002017"]["limit_up_by_date"]["2026-12-23"] is True
    assert d["603106"]["change_by_date"]["2026-12-24"] == 9.97
    assert d["603106"]["streak_by_date"]["2026-12-22"] == 0
    assert fb.parse_limitup_streak({}) == {}


def test_is_first_board_pure():
    assert fb.is_first_board({"streak_by_date": {"2026-12-24": 1},
                             "limit_up_by_date": {"2026-12-24": True}}, "2026-12-24")
    assert not fb.is_first_board({"streak_by_date": {"2026-12-24": 2},
                                  "limit_up_by_date": {"2026-12-24": True}}, "2026-12-24")
    assert not fb.is_first_board({"streak_by_date": {"2026-12-24": None},
                                  "limit_up_by_date": {"2026-12-24": False}}, "2026-12-24")


def test_is_first_board_requires_confirmed_limit_up():
    # 连板天数恰好为 1 但「是否涨停」字段缺失时，不得判为首板
    assert not fb.is_first_board({"streak_by_date": {"2026-12-24": 1},
                                  "limit_up_by_date": {}}, "2026-12-24")


def test_prev_day_change_ignores_column_order():
    row = {"change_by_date": {"2026-12-22": -10.02, "2026-12-23": 10.03, "2026-12-24": 9.97}}
    assert fb._prev_day_change(row, "2026-12-24") == pytest.approx(10.03)
    assert fb._prev_day_change(row, "2026-12-23") == pytest.approx(-10.02)
    assert fb._prev_day_change({"change_by_date": {}}, "2026-12-24") is None


def test_build_pool_excludes_multi_board():
    streak = fb.parse_limitup_streak(_sample_data())
    snap = {"date": "2026-12-24", "items": [
        {"code": "002017", "name": "东信和平", "board": "网安 / 量子科技", "turnover_rate": 18.66},
        {"code": "603106", "name": "恒银股份", "board": "网安 / 量子科技", "turnover_rate": 10.72}]}
    p = fb.build_pool("2026-12-24", streak, snap)
    assert p["limit_up_candidates"] == 2 and p["first_board_count"] == 1 and p["excluded_count"] == 1
    assert p["first_board"][0]["code"] == "603106"
    assert p["first_board"][0]["board"] == "网安 / 量子科技"
    assert p["excluded_limit_up"][0]["code"] == "002017"
    assert p["excluded_limit_up"][0]["streak_days"] == 2
    assert "连续涨停天数" in p["definition"]


def test_build_pool_from_archive():
    archive = {
        "date": "2026-12-28",
        "generated_at": "2026-12-28T15:11:37",
        "rows": [
            {"code": "000555", "name": "神州信息", "price": 14.14, "chg_pct": 10.04,
             "amount_yi": 30.43, "float_mv_yi": 137.85, "turnover_pct": 23.24,
             "main_net_wan": 76900.0, "streak_days": 1, "board_stage": "首板",
             "seal_amount_yi": 0.7168, "first_seal_time": "10:15:30",
             "em_industry": "计算机-IT服务Ⅱ", "concepts": "华为概念、东方财富热股", "hot_tag": True},
            {"code": "002212", "name": "天融信", "chg_pct": 10.0, "streak_days": 2,
             "board_stage": "2板", "em_industry": "计算机-软件开发"},
            {"code": "688635", "name": "长进光子", "chg_pct": 20.0, "streak_days": 1,
             "board_stage": "首板", "em_industry": "通信-通信设备"},
            {"code": "600001", "name": "ST测试", "chg_pct": 5.0, "streak_days": 1,
             "board_stage": "首板", "em_industry": "银行-国有大型银行"},
        ],
    }
    pool = fb.build_pool_from_archive("2026-12-28", archive)
    assert pool["snapshot_source"] == "var/limitup_archive/2026-12-28.json"
    assert pool["limit_up_candidates"] == 2  # 剔除 688 与 ST/银行
    assert pool["first_board_count"] == 1 and pool["excluded_count"] == 1
    assert pool["first_board"][0]["code"] == "000555"
    assert pool["first_board"][0]["board"] == "IT服务Ⅱ"
    assert pool["first_board"][0]["main_net_wan"] == 76900.0
    assert pool["excluded_limit_up"][0]["code"] == "002212"
    assert pool["excluded_limit_up"][0]["streak_days"] == 2


def test_refresh_pool_prefers_archive(tmp_path, monkeypatch):
    archive_dir = tmp_path / "limitup_archive"
    archive_dir.mkdir()
    (archive_dir / "2026-12-28.json").write_text(json.dumps({
        "date": "2026-12-28", "rows": [
            {"code": "000555", "name": "神州信息", "streak_days": 1, "board_stage": "首板",
             "em_industry": "计算机-IT服务Ⅱ"}],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(fb, "ARCHIVE_DIR", archive_dir)
    monkeypatch.setattr(fb, "POOL_FILE", tmp_path / "prev_day_first_board.json")

    def _should_not_call(*a, **k):
        raise AssertionError("归档存在时不得回退关注池快照 + 妙想查询")

    monkeypatch.setattr(fb.watchlist, "get_snapshot", _should_not_call)
    pool = fb.refresh_pool("2026-12-28")
    assert pool["first_board_count"] == 1
    assert pool["first_board"][0]["code"] == "000555"
    assert len(fb.candidates_from_pool(pool)) == 1


def test_candidates_universe_switch():
    pool = {"first_board": [{"code": "603106", "name": "恒银股份", "board": "网安 / 量子科技", "streak_days": 1.0}],
            "excluded_limit_up": []}
    assert set(fb.candidates_from_pool(pool)) == {"603106"}
    wl = ap._candidates("watchlist")
    assert len(wl) == 27 and "000158" in wl
    fb_only = ap._candidates("first_board")
    assert len(fb_only) == 6
    assert "002017" not in fb_only and "002086" not in fb_only  # 二板已剔除
    assert set(fb_only) == {"002212", "002708", "002724", "601777", "603009", "603106"}


@pytest.mark.parametrize("universe,count", [("first_board", 6), ("watchlist", 27)])
def test_api_auction_picks_universe(universe, count):
    from fastapi.testclient import TestClient
    from src.services.api import app
    c = TestClient(app)
    r = c.get("/api/auction-picks", params={"universe": universe, "date": "2026-12-25"})
    assert r.status_code == 200
    assert r.json()["candidate_count"] == count
    r2 = c.get("/api/first-board-pool")
    assert r2.status_code == 200 and r2.json()["first_board_count"] == 6
    r3 = c.post("/api/tools/call", json={"name": "first_board_pool", "arguments": {}})
    assert r3.status_code == 200
