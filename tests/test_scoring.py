import numpy as np
import pandas as pd
import pytest

from src.scoring.engine import SCORING_CONTRACT_V1, ScoringEngine

IDX = pd.date_range("2024-01-01", periods=40, freq="B")
AS_OF = IDX[-1]
CAP = {"UP": 1e11, "DOWN": 1e12, "FLAT": 5e11}


def make_data():
    rows = []
    for code, drift in (("UP", 0.5), ("DOWN", -0.2), ("FLAT", 0.0)):
        for i, d in enumerate(IDX):
            rows.append({"stock": code, "date": d, "close": 10 + drift * i,
                         "volume": 1000 + (500 if (code == "UP" and i >= 35) else 0),
                         "market_cap": CAP[code]})
    return pd.DataFrame(rows).set_index("date")


def test_volume_ratio_uses_15_day_base():
    # 前 15 日基准应取 index 1..15（1.0），不含 index 0（100.0 离群值）
    vol = [100.0] + [1.0] * 15 + [2.0] * 5  # 21 行：index0=离群, 1..15=前15日, 16..20=近5日
    h = pd.DataFrame({"volume": vol})
    r = ScoringEngine()._calc_volume_ratio(h)
    assert r == pytest.approx(2.0)  # 近 5 日均量 2.0 / 前 15 日均量 1.0


def test_two_different_stocks_get_different_scores_and_all_appear():
    results = ScoringEngine().score_universe(make_data(), ["UP", "DOWN", "FLAT"], AS_OF)
    assert [r.universe_id for r in results] == ["UP", "DOWN", "FLAT"]
    assert all(r.is_valid for r in results)
    up, down = results[0], results[1]
    assert up.score > down.score
    assert up.factor_scores["momentum"] == pytest.approx((10 + 0.5 * 39) / (10 + 0.5 * 19) - 1)
    assert up.factor_scores["market_cap"] == 1e11
    assert down.percentile == pytest.approx(1 / 3) and up.percentile == pytest.approx(1.0)


def test_percentile_is_compared_across_universe_and_respects_direction():
    # FLAT 波动率最低，应在 volatility 上排第一（方向为 -1）
    results = {r.universe_id: r for r in ScoringEngine().score_universe(make_data(), ["UP", "DOWN", "FLAT"], AS_OF)}
    assert results["FLAT"].factor_scores["volatility"] < results["UP"].factor_scores["volatility"] < \
        results["DOWN"].factor_scores["volatility"]
    assert all(r.is_valid for r in results.values())


def test_missing_field_marks_factor_unavailable_without_affecting_other_stock():
    data = make_data()
    data.loc[data["stock"] == "FLAT", "volume"] = np.nan
    results = {r.universe_id: r for r in ScoringEngine().score_universe(data, ["UP", "FLAT"], AS_OF)}
    assert "volume_ratio" in results["FLAT"].factor_errors
    assert "volume_ratio" not in results["UP"].factor_errors and results["UP"].is_valid
    assert results["FLAT"].is_valid            # 其余因子仍足够给出分数


def test_stock_without_enough_history_has_no_score_and_a_reason():
    data = make_data()
    results = ScoringEngine().score_universe(data, ["UP", "GHOST"], AS_OF)
    ghost = results[1]
    assert ghost.score is None and ghost.score_unavailable
    assert "GHOST" in ghost.score_unavailable_reason and ghost.universe_membership is False
    assert ghost.to_dict()["valid_sample_n"] == 0
    assert results[0].score is None and "不足 2 只" in results[0].score_unavailable_reason   # 只剩一只股票时无法排名


def test_market_cap_factor_needs_real_shares():
    data = make_data().drop(columns=["market_cap"])
    results = {r.universe_id: r for r in ScoringEngine().score_universe(data, ["UP", "DOWN"], AS_OF)}
    assert "market_cap" in results["UP"].factor_errors
    data["shares"] = [1e9 if s == "UP" else 2e10 for s in data["stock"]]
    results = {r.universe_id: r for r in ScoringEngine().score_universe(data, ["UP", "DOWN"], AS_OF)}
    assert results["DOWN"].factor_scores["market_cap"] > results["UP"].factor_scores["market_cap"]


def test_only_data_up_to_as_of_is_used():
    data = make_data()
    later = data.index > IDX[30]
    data.loc[later, "close"] *= 1000          # 时点之后的价格暴涨
    a = {r.universe_id: r for r in ScoringEngine().score_universe(data, ["UP", "DOWN"], IDX[30])}
    b = {r.universe_id: r for r in ScoringEngine().score_universe(make_data(), ["UP", "DOWN"], IDX[30])}
    assert a["UP"].factor_scores == b["UP"].factor_scores


def test_output_contains_eight_contract_fields():
    d = ScoringEngine().score_universe(make_data(), ["UP", "DOWN"], AS_OF)[0].to_dict()
    for f in SCORING_CONTRACT_V1["fields"]:
        assert f in d
    assert d["normalization_version"] == "v1" and d["valid_sample_n"] == 2


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        ScoringEngine().score_universe(make_data(), [], AS_OF)
    with pytest.raises(ValueError):
        ScoringEngine().score_universe(make_data(), ["UP", "UP"], AS_OF)
    with pytest.raises(ValueError):
        ScoringEngine().score_universe(make_data().reset_index(), ["UP"], AS_OF)
    with pytest.raises(ValueError):
        ScoringEngine(weights={"foo": 1})
