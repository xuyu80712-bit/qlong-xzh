"""本地筹码分布（CYQ）单测：衰减模型、获利比例、集中度。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from src.data.chip_distribution import _concentration_90, _triangular, compute_chip_distribution


def _kline(n=90, lo=11.0, hi=13.0):
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    close = np.linspace(hi, lo, n)
    return pd.DataFrame({
        "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
        "volume": np.linspace(1e5, 2e5, n), "amount": close * np.linspace(1e6, 2e6, n),
    }, index=idx)


def test_compute_chip_distribution_core_metrics():
    r = compute_chip_distribution(_kline(), float_shares=1e9)
    assert r["available"] is True
    assert 0.0 <= r["profit_ratio"] <= 1.0
    assert r["avg_cost"] > 0
    assert r["concentration_90"] is not None and r["concentration_90"] > 0
    assert r["cost_range_90_lo"] is not None and r["cost_range_90_hi"] is not None
    assert r["cost_range_90_lo"] <= r["cost_range_90_hi"]


def test_compute_chip_distribution_declining_price_low_profit():
    # 单边下跌 → 大部分筹码成本高于现价，获利比例应很低
    r = compute_chip_distribution(_kline(), float_shares=1e9)
    assert r["profit_ratio"] < 0.3
    assert r["avg_cost"] > r["price"]


def test_compute_chip_distribution_empty_or_missing_cols():
    assert compute_chip_distribution(pd.DataFrame())["available"] is False
    bad = pd.DataFrame({"close": [10, 11]})
    assert compute_chip_distribution(bad)["available"] is False


def test_triangular_normalizes_and_peaks_at_vwap():
    grid = np.linspace(10, 12, 201)
    d = _triangular(grid, 10.0, 12.0, 11.5)
    assert abs(d.sum() - 1.0) < 1e-9
    assert np.argmax(d) > np.argmin(np.abs(grid - 11.0))  # 峰值偏右（接近 11.5）


def test_concentration_90_monotonic():
    grid = np.linspace(0, 100, 101)
    chips = np.ones(101)
    chips[:10] = 0
    r = _concentration_90(grid, chips, 50.0)
    assert r["cost_range_90_lo"] is not None and r["cost_range_90_hi"] is not None
    assert r["cost_range_90_hi"] >= r["cost_range_90_lo"]


def test_include_curve_returns_aligned_arrays():
    r = compute_chip_distribution(_kline(), float_shares=1e9, include_curve=True)
    assert "prices" in r and "chips" in r
    assert len(r["prices"]) == len(r["chips"]) > 0
    assert abs(sum(r["chips"]) - 1.0) < 1e-3


def test_turnover_rate_series_overrides_float_shares():
    idx = pd.date_range("2024-01-01", periods=90, freq="B")
    tr = pd.Series(0.05, index=idx)  # 固定 5% 换手
    r = compute_chip_distribution(_kline(), turnover_rate=tr, include_curve=False)
    assert r["available"] is True and 0.0 <= r["profit_ratio"] <= 1.0
