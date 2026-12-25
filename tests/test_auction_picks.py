"""集合竞价双方案选股：纯函数打分、硬过滤、A/B 评估口径单测。"""
from __future__ import annotations

import pytest

from src.strategy import auction_picks as ap


def q(**kw):
    base = {
        "code": "000001", "name": "测试股", "price": 10.5, "prev_close": 10.0,
        "gap_pct": 5.0, "volume_ratio": 3.0, "auction_amount_ratio_pct": 0.3,
        "unmatched_buy_ratio": 0.8, "distance_to_limit_up_pct": 5.0,
        "is_one_word_limit": False, "at_limit_up": False,
        "auction_amount_yuan": 3e7, "auction_lots": 3000.0,
    }
    base.update(kw)
    return base


def test_ramp_and_band_edges():
    assert ap._ramp(None, 0, 10) == 0.0
    assert ap._ramp(-1, 0, 10) == 0.0
    assert ap._ramp(5, 0, 10) == 0.5
    assert ap._ramp(99, 0, 10) == 1.0
    assert ap._band(2.0, 0.5, 4.0, -3.0, 7.0) == 1.0
    assert ap._band(7.0, 0.5, 4.0, -3.0, 7.0) == 0.0
    assert ap._band(-3.0, 0.5, 4.0, -3.0, 7.0) == 0.0
    assert 0 < ap._band(5.5, 0.5, 4.0, -3.0, 7.0) < 1


def test_plan_a_rewards_strong_auction():
    weak = ap.score_plan_a(q(gap_pct=1.0, volume_ratio=1.5, auction_amount_ratio_pct=0.05), 0.0)
    strong = ap.score_plan_a(q(gap_pct=8.0, volume_ratio=6.0, auction_amount_ratio_pct=1.0), 4.0)
    assert strong["score"] > weak["score"] * 2
    assert sum(strong["parts"].values()) == pytest.approx(strong["score"], abs=0.02)
    assert set(strong["parts"]) == set(ap.PLANS["A"]["weights"])


def test_plan_b_penalizes_overheat_and_rewards_dip():
    hot = ap.score_plan_b(q(gap_pct=6.8, volume_ratio=11.0, auction_amount_ratio_pct=1.3), 0.0,
                          {"change_pct": 9.9}, False)
    mild = ap.score_plan_b(q(gap_pct=2.0, volume_ratio=3.0, auction_amount_ratio_pct=0.3), 3.0,
                           {"change_pct": -5.0}, True)
    assert mild["score"] > hot["score"]
    assert mild["parts"]["news"] == ap.PLANS["B"]["weights"]["news"]
    assert hot["parts"]["news"] == 0.0


def test_hard_filter_rules():
    assert ap.hard_filter("A", q(gap_pct=3.0, volume_ratio=1.5)) == []
    assert "竞价未高开" in ap.hard_filter("A", q(gap_pct=-1.0))
    assert "量比不足 1" in ap.hard_filter("B", q(volume_ratio=0.8))
    assert any("高开过多" in x for x in ap.hard_filter("B", q(gap_pct=8.0)))
    assert any("一字" in x for x in ap.hard_filter("A", q(is_one_word_limit=True)))
    assert any("过热" in x for x in ap.hard_filter("B", q(volume_ratio=15.0)))


def _payload():
    quotes = {
        "111111": q(code="111111", name="强势股", gap_pct=8.0, volume_ratio=6.0, auction_amount_ratio_pct=1.0),
        "222222": q(code="222222", name="温和股", gap_pct=2.0, volume_ratio=3.0, auction_amount_ratio_pct=0.3),
        "333333": q(code="333333", name="低开股", gap_pct=-2.0, volume_ratio=1.5, auction_amount_ratio_pct=0.1),
        "444444": q(code="444444", name="一字板", gap_pct=10.0, volume_ratio=8.0,
                    auction_amount_ratio_pct=1.5, is_one_word_limit=True),
    }
    return {
        "date": "2026-12-25", "generated_at": "2026-12-25T09:27:00",
        "market_phase": "竞价结束 / 待开盘", "quotes": quotes,
        "candidates": {"111111": {"name": "强势股", "board": "华为"},
                       "222222": {"name": "温和股", "board": "华为"},
                       "333333": {"name": "低开股", "board": "机器人"},
                       "444444": {"name": "一字板", "board": "机器人"}},
        "prev_snapshot": {"date": "2026-12-24", "items": {"222222": {"change_pct": -4.0, "flags": ["有利好"]},
                                                        "111111": {"change_pct": 9.9, "flags": []}}},
    }


def test_build_picks_two_independent_lists_with_board_heat():
    r = ap.build_picks(_payload(), top=2)
    assert r["candidate_count"] == 4 and r["quoted_count"] == 4
    assert r["board_avg_gap_pct"]["华为"] == pytest.approx(5.0)
    assert r["board_avg_gap_pct"]["机器人"] == pytest.approx(4.0)
    assert r["plans"]["A"]["picks"][0]["code"] == "111111"
    assert r["plans"]["B"]["picks"][0]["code"] == "222222"
    assert all(p["code"] != "444444" for k in ("A", "B") for p in r["plans"][k]["picks"])
    assert len(r["universe"]) == 4
    assert r["universe"][0]["scores"]["A"]["factors"]["gap"] <= 1.0


def test_conclusion_prefers_return_then_winrate():
    plans = {
        "A": {"avg_ret_pct": 2.0, "win_rate_pct": 60.0, "excess_vs_universe_pct": 1.0, "max_drawdown_pct": -1.0},
        "B": {"avg_ret_pct": -1.0, "win_rate_pct": 40.0, "excess_vs_universe_pct": -2.0, "max_drawdown_pct": -3.0},
    }
    c = ap._conclusion(plans, {"avg_ret_pct": 1.0})
    assert c["winner"] == "A" and "收益" in c["reason"]
    close = {"A": {**plans["A"], "avg_ret_pct": 0.1}, "B": {**plans["B"], "avg_ret_pct": 0.3,
             "win_rate_pct": 80.0, "max_drawdown_pct": -0.2}}
    c2 = ap._conclusion(close, {"avg_ret_pct": 0.2})
    assert c2["winner"] == "B" and "接近" in c2["reason"]


def test_parse_mx_intraday_two_sheet_shapes():
    data = {"data": [
        {"columns": ["东信和平(002017.SZ)", "2026-12-25 09:27"],
         "items": [["成交额", "1.314亿"], ["最新价", "22.94"], ["涨跌幅", "9.87%"]]},
        {"columns": ["2026-12-25 09:28", "恒银科技(603106.SH)", "千里科技(601777.SH)"],
         "items": [["成交额", "1192万", "2883万"], ["最新价", "7.04", "6.62"], ["涨跌幅", "-4.74%", "-2.93%"]]},
    ]}
    cands = {"002017": {"name": "东信和平", "board": "华为"},
             "603106": {"name": "恒银科技", "board": "DeepSeek"},
             "601777": {"name": "千里科技", "board": "机器人"}}
    out = ap._parse_mx_intraday(data, cands)
    assert set(out) == set(cands)
    assert out["002017"]["price"] == 22.94
    assert out["002017"]["change_pct"] == 9.87
    assert out["002017"]["amount_yuan"] == pytest.approx(1.314e8)
    assert out["002017"]["as_of"] == "2026-12-25 09:27"
    assert out["603106"]["price"] == 7.04
    assert out["603106"]["change_pct"] == -4.74
    assert out["601777"]["board"] == "机器人"
    assert ap._parse_mx_intraday({}, cands) == {}


def test_market_phase_boundaries():
    import datetime
    assert ap.market_phase(datetime.datetime(2026, 12, 25, 9, 17)) == "集合竞价（可撤单）"
    assert ap.market_phase(datetime.datetime(2026, 12, 25, 9, 27)) == "竞价结束 / 待开盘"
    assert ap.market_phase(datetime.datetime(2026, 12, 25, 10, 35)) == "盘中连续竞价"
    assert ap.market_phase(datetime.datetime(2026, 12, 25, 12, 0)) == "午间休市"
    assert ap.market_phase(datetime.datetime(2026, 12, 26, 10, 0)) == "休市"


def test_max_drawdown():
    assert ap._max_drawdown([]) is None
    assert ap._max_drawdown([0.0, 10.0, 5.0]) == pytest.approx(-5.0)
    assert ap._max_drawdown([1.0, 2.0, 3.0]) == 0.0
    assert ap._max_drawdown([3.0, 1.0, 2.0, 0.5]) == pytest.approx(-2.5)
