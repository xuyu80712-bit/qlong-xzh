"""尾盘动态权衡层单测：情绪档位、红线不可妥协、小幅偏离包容、观察池与取舍手感复盘。"""
import json

import pytest

from src.strategy import endday_flow as ef
from src.strategy import endday_judgement as ej
from tests.test_endday_flow import FakeMX, _n_shape_series, _patch_active_pool, _sector_payload, _stock_payload


def _ctx(mood="loosen", max_picks=3, allow_relax=True):
    return {"mood": mood, "mood_label": mood, "max_picks": max_picks,
            "allow_relax": allow_relax, "mainline_count": 6, "outflow_count": 0}


def _row(**kw):
    base = {
        "code": "600868", "name": "梅雁吉祥", "last": 10.4, "high": 10.6, "low": 10.2,
        "change": 3.0, "volume_ratio": 1.8, "turnover": 5.0,
        "main_sector": "小金属",
        "sector_flow": {"name": "小金属", "rank": 1, "score": 80.0,
                        "consecutive_days": 3, "outflow_reversal": False},
        "fund": {"main_net_wan": 12000.0, "main_net_ratio": 0.06, "consecutive_days": 3,
                 "main_net_5d_wan": 30000.0, "l2_mode": "L2 超大单+大单",
                 "notes": ["超大单与大单同步净流入"]},
        "n_shape": {"passed": True, "fails": []},
    }
    base.update(kw)
    return base


def test_eval_market_context_regime_and_breadth():
    freeze = ej.eval_market_context({"regime": "extreme_weak", "regime_label": "极端弱势", "up_ratio": 0.2},
                                    [], [], 30)
    assert freeze["mood"] == "freeze" and freeze["max_picks"] == 0 and not freeze["allow_relax"]
    weak = ej.eval_market_context({"regime": "weak", "regime_label": "弱势", "up_ratio": 0.4},
                                  [{"score": 70}], [], 30)
    assert weak["mood"] == "tighten" and weak["max_picks"] == 1 and not weak["allow_relax"]
    strong = ej.eval_market_context({"regime": "strong", "regime_label": "强势", "up_ratio": 0.8},
                                    [{"score": 70}], [], 30)
    assert strong["mood"] == "loosen" and strong["max_picks"] == 3
    # 盘中大盘上涨占比无数据 → 以主线广度代理
    pulsed = ej.eval_market_context(None,
                                    [{"score": 70}] * 6,
                                    [{"outflow_reversal": True}] * 3, 30)
    assert pulsed["mood"] == "tighten" and not pulsed["allow_relax"]
    assert "代理" in pulsed["basis"]
    resonant = ej.eval_market_context(None, [{"score": 75}] * 6, [], 30)
    assert resonant["mood"] == "loosen" and resonant["allow_relax"]


def test_redline_tail_surge_and_distribution_never_relaxed():
    surge = _row(change=6.2, last=10.6, high=10.6, low=10.2, volume_ratio=2.4)
    trap = ej.detect_tail_trap(surge, surge["n_shape"])
    assert trap["hit"] and any("尾盘急速拉升" in x for x in trap["reasons"])
    dec = ej.assess_candidate(surge, _ctx())
    assert dec["decision"] == ej.DECISION_REDLINE
    dist = _row(last=10.4, high=10.8, low=10.0, change=3.0, volume_ratio=2.5,
                n_shape={"passed": True, "fails": [], "high20": 10.6})
    trap2 = ej.detect_tail_trap(dist, dist["n_shape"])
    assert trap2["hit"] and any("高位放量出货" in x for x in trap2["reasons"])
    fake = _row(change=5.4, last=10.6, high=10.6, low=10.2,
                fund={"main_net_ratio": 0.05, "consecutive_days": 1,
                      "main_net_wan": 10000.0, "sm_net_wan": -1000.0})
    fk = ej.detect_fake_fund(fake, fake["fund"])
    assert fk["hit"] and any("尾盘偷袭" in x for x in fk["reasons"])


def test_relaxable_deviation_requires_mainline_fund_and_catalyst():
    shape = {"passed": False, "fails": ["回调幅度 6.0% 不在 8%~25%"],
             "pullback_pct": 6.0, "pullback_days": 5, "rebound_pct": 6.0,
             "vol_rebound_ratio": 1.2}
    row = _row()
    # 最强主线 + L2 同步 + 连续 3 日 + 5 日净流入 + 实质催化 → 包容 1 项
    ok = ej.check_relaxable_deviation(shape, row["fund"], row, _ctx(), row["sector_flow"], ["中标"])
    assert ok["allowed"] and len(ok["deviations"]) == 1
    dec = ej.assess_candidate({**row, "dynamic_relax": ok}, _ctx())
    assert dec["decision"] == ej.DECISION_RELAXED and dec["deviations"]
    # 无实质催化 → 不包容
    no_cat = ej.check_relaxable_deviation(shape, row["fund"], row, _ctx(), row["sector_flow"], [])
    assert not no_cat["allowed"]
    # 板块排名靠后 → 不包容
    weak_sector = {**row["sector_flow"], "rank": 8, "score": 50.0}
    assert not ej.check_relaxable_deviation(shape, row["fund"], row, _ctx(), weak_sector, ["中标"])["allowed"]
    # 情绪收紧 → 不包容
    assert not ej.check_relaxable_deviation(shape, row["fund"], row, _ctx("tighten", 1, False),
                                            row["sector_flow"], ["中标"])["allowed"]
    # 两项偏离 → 不包容
    two = {**shape, "rebound_pct": 11.5}
    assert not ej.check_relaxable_deviation(two, row["fund"], row, _ctx(),
                                            row["sector_flow"], ["中标"])["allowed"]
    # 核心参数（MA5 未站上 MA20）→ 永不包容
    core = {"passed": False, "fails": ["MA5 未站上 MA20", "回调幅度 6.0% 不在 8%~25%"],
            "pullback_pct": 6.0, "pullback_days": 5, "rebound_pct": 6.0}
    assert not ej.check_relaxable_deviation(core, row["fund"], row, _ctx(),
                                            row["sector_flow"], ["中标"])["allowed"]


def test_watchlist_when_mainline_retreats_and_standard_match():
    row = _row()
    assert ej.assess_candidate(row, _ctx())["decision"] == ej.DECISION_STANDARD
    retreat = _row(sector_flow={"name": "小金属", "rank": 1, "score": 80.0, "outflow_reversal": True})
    dec = ej.assess_candidate(retreat, _ctx())
    assert dec["decision"] == ej.DECISION_WATCH and any("资金兑现" in x for x in dec["reasons"])
    freeze = ej.assess_candidate(row, _ctx("freeze", 0, False))
    assert freeze["decision"] == ej.DECISION_WATCH


def test_review_judgement_tracks_flexible_decisions():
    arch = {
        "as_of": "20261228",
        "picks": [{"code": "600868", "name": "A"}, {"code": "002012", "name": "B"}],
        "decisions": [
            {"code": "600868", "decision": ej.DECISION_STANDARD, "deviations": []},
            {"code": "002012", "decision": ej.DECISION_RELAXED, "deviations": ["回调幅度 6.0% 小幅偏离 8%~25%"]},
        ],
        "watchlist": [{"code": "603138", "name": "C", "next_day_pct": -1.5}],
        "redline_blocks": [{"code": "600001", "name": "D"}],
    }
    verify = {"rows": [{"code": "600868", "next_day_pct": 2.0},
                       {"code": "002012", "next_day_pct": 5.0}]}
    rev = ej.review_judgement(arch, verify)
    assert rev["standard_count"] == 1 and rev["relaxed_count"] == 1
    assert rev["standard_premium_rate"] == 1.0 and rev["relaxed_premium_rate"] == 1.0
    assert rev["watchlist_avoided"] is True and rev["redline_count"] == 1
    assert any("观察池" in x for x in rev["flexible_notes"])
    assert any("包容小幅偏离" in x for x in rev["flexible_notes"])


def test_pick_endday_flow_watchlist_and_redline_integration(monkeypatch, tmp_path):
    monkeypatch.setattr(ef, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(ef, "_fetch_hist_main_nets", lambda *a, **k: [3000.0, 4000.0])
    monkeypatch.setattr(ef, "_detect_hat_bonus", lambda *a, **k: (0.0, ""))
    monkeypatch.setattr(ef, "load_sector_funds_cache", lambda d: {"boards": {}})
    monkeypatch.setattr(ef, "_load_history", lambda *a, **k: _n_shape_series()[:4])
    import src.strategy.mainline_intel as mi
    monkeypatch.setattr(mi, "up_ratio_of", lambda d: None)  # 隔离本地日线缓存，固定代理口径
    # 小金属主线净流入；软件开发前正当日转负 → 主线退潮，达标票留观察池
    codes = [("600868", "梅雁吉祥"), ("002012", "凯恩股份")]
    _patch_active_pool(monkeypatch, codes)
    raw = {"provider": "tdx", "degraded": False, "hard_match_total": 2, "candidate_total": 2,
           "notes": [], "results": [
               {"code": c, "name": n, "price": 10.4, "change": 3.0, "turnover": 5.0,
                "volume_ratio": 1.8, "float_mv": 40.0, "sector": "小金属" if c == "600868" else "软件开发"}
               for c, n in codes]}
    monkeypatch.setattr("src.strategy.endday_picker.pick_endday_stocks", lambda top_n=5: raw)
    monkeypatch.setattr(ef, "build_code_to_boards",
                        lambda: {"600868": ["小金属"], "002012": ["软件开发"]})
    monkeypatch.setattr(ef, "_sector_amount_by_board", lambda x: {"小金属": 1000000.0, "软件开发": 1000000.0})
    sector = _sector_payload([("801054", "小金属", 9.4, 200, 0.7),
                              ("801104", "软件开发", -1.2, 200, -0.8)])
    cached = {"boards": {"软件开发": {"history": [{"date": "20261224", "net_amount": 20000.0},
                                                 {"date": "20261225", "net_amount": 30000.0}]}}}
    monkeypatch.setattr(ef, "load_sector_funds_cache", lambda d: cached)
    stock = _stock_payload([(c, n, 10.4, 10.6, 10.2, 3.0, 5.0, 40.0, 20.0,
                             1.2, 0.8, 0.4, -0.3) for c, n in codes])
    res = ef.pick_endday_flow("20261228", top_n=3,
                              client=FakeMX(sector=sector, stock=stock), save_cache=True)
    assert [r["code"] for r in res["results"]] == ["600868"]
    assert any(w["code"] == "002012" and "资金兑现" in "".join(w["reasons"])
               for w in res["watchlist"])
    assert res["market_context"]["basis"].startswith("盘中大盘上涨占比未覆盖")
    arch = json.loads((tmp_path / "archive_20261228.json").read_text(encoding="utf-8"))
    assert arch["watchlist"] and arch["decisions"] and arch["market_context"]
    report = ef.render_report(res)
    assert "标准完全吻合" in report and "观察池" in report and "红线不可妥协" in report


def test_pick_endday_flow_redline_blocks_tail_surge(monkeypatch, tmp_path):
    monkeypatch.setattr(ef, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(ef, "_fetch_hist_main_nets", lambda *a, **k: [3000.0, 4000.0])
    monkeypatch.setattr(ef, "_detect_hat_bonus", lambda *a, **k: (0.0, ""))
    monkeypatch.setattr(ef, "_load_history", lambda *a, **k: _n_shape_series()[:4])
    _patch_active_pool(monkeypatch, [("600868", "梅雁吉祥")])
    monkeypatch.setattr("src.strategy.endday_picker.pick_endday_stocks", lambda top_n=5: {
        "provider": "tdx", "degraded": False, "hard_match_total": 1, "candidate_total": 1,
        "notes": [], "results": [{"code": "600868", "name": "梅雁吉祥", "price": 10.55,
                                  "change": 6.2, "turnover": 8.0, "volume_ratio": 2.6,
                                  "float_mv": 40.0, "sector": "小金属"}]})
    monkeypatch.setattr(ef, "build_code_to_boards", lambda: {"600868": ["小金属"]})
    monkeypatch.setattr(ef, "_sector_amount_by_board", lambda x: {"小金属": 2000000.0})
    monkeypatch.setattr(ef, "load_sector_funds_cache", lambda d: {"boards": {}})
    sector = _sector_payload([("801054", "小金属", 9.4, 200, 0.7)])
    stock = _stock_payload([("600868", "梅雁吉祥", 10.55, 10.55, 10.2, 6.2, 8.0, 40.0, 20.0,
                             1.2, 0.8, 0.4, -0.3)])
    res = ef.pick_endday_flow("20261228", top_n=3,
                              client=FakeMX(sector=sector, stock=stock), save_cache=False)
    assert res["results"] == []
    assert any("尾盘急速拉升" in "".join(b["reasons"]) for b in res["redline_blocks"])
    assert "红线剔除" in ef.render_report(res)


def test_pick_endday_flow_dynamic_relax_in_strong_market(monkeypatch, tmp_path):
    """强势盘面：最强主线 + 持续资金 + 实质催化，审慎包容 1 项非核心小幅偏离。"""
    import src.strategy.mainline_intel as mi

    monkeypatch.setattr(ef, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(ef, "_fetch_hist_main_nets", lambda *a, **k: [3000.0, 4000.0])
    monkeypatch.setattr(ef, "_detect_hat_bonus", lambda *a, **k: (0.0, ""))
    monkeypatch.setattr(ef, "load_sector_funds_cache", lambda d: {"boards": {}})
    monkeypatch.setattr(mi, "up_ratio_of", lambda d: 0.8)  # 强势档
    normal = _n_shape_series()[:4]
    # 小幅偏离：回调 6%（标准 8%~25%），其余 N 字与量能条件全部达标
    shallow = list(normal[0])
    idx = shallow.index(10.5)
    shallow = shallow[:idx] + [10.5 - 0.12 * i for i in range(1, 6)] + [9.9 + 0.07 * i for i in range(1, 6)]
    shallow_c = normal[0][:25] + shallow[25:]
    shallow_v = normal[3]
    monkeypatch.setattr(ef, "_load_history",
                        lambda code, *a, **k: (normal if code == "600868"
                                               else (shallow_c, normal[1], normal[2], shallow_v)))
    codes = [("600868", "梅雁吉祥"), ("002012", "凯恩股份")]
    _patch_active_pool(monkeypatch, codes)
    monkeypatch.setattr("src.strategy.endday_picker.pick_endday_stocks", lambda top_n=5: {
        "provider": "tdx", "degraded": False, "hard_match_total": 2, "candidate_total": 2,
        "notes": [], "results": [
            {"code": c, "name": n, "price": 10.4, "change": 3.0, "turnover": 5.0,
             "volume_ratio": 1.8, "float_mv": 40.0, "sector": "小金属"}
            for c, n in codes]})
    monkeypatch.setattr(ef, "build_code_to_boards", lambda: {c: ["小金属"] for c, _ in codes})
    monkeypatch.setattr(ef, "_sector_amount_by_board", lambda x: {"小金属": 2000000.0})
    sector = _sector_payload([("801054", "小金属", 9.4, 200, 0.7)])
    stock = _stock_payload([(c, n, 10.4, 10.6, 10.2, 3.0, 5.0, 40.0, 20.0,
                             1.2, 0.8, 0.4, -0.3) for c, n in codes])
    news = {"data": [{"columns": ["标题", "日期", "代码"],
                      "items": [["002012 中标重大订单", "2026-12-28", "002012"]]}]}
    res = ef.pick_endday_flow("20261228", top_n=3,
                              client=FakeMX(sector=sector, stock=stock, news=news), save_cache=True)
    assert res["market_context"]["mood"] == "loosen"
    assert [r["code"] for r in res["results"]] == ["600868", "002012"]
    dec = {d["code"]: d for d in res["decisions"]}
    assert dec["600868"]["decision"] == ej.DECISION_STANDARD
    assert dec["002012"]["decision"] == ej.DECISION_RELAXED
    assert dec["002012"]["deviations"]
    report = ef.render_report(res)
    assert "标准完全吻合" in report and "动态权衡择优" in report and "小幅偏离" in report
