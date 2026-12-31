"""个股综合分析报告单测：指标计算、结论规则、报告渲染（均离线纯函数）。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from src.data.stock_analysis import _verdict, compute_indicators, render_report


def _kline(n=90, drift=0.0):
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    close = np.linspace(10, 10 + drift * n, n)
    return pd.DataFrame({
        "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
        "volume": np.linspace(1e6, 2e6, n),
    }, index=idx)


def _profile(price=11.0, pe=-458.0, pb=5.2, net_profit=-1e4, total_mv=1.3e10, circ_mv=1.3e10):
    return {
        "code": "600877", "name": "电科芯片", "industry": "半导体", "as_of": "2026-12-26",
        "quote": {"price": price, "change_pct": -7.72, "turnover_rate": 5.0},
        "valuation": {"pe": pe, "pb": pb, "total_mv": total_mv, "circ_mv": circ_mv},
        "financials": {"net_profit": net_profit, "gross_margin": 10.0, "debt_ratio": 40.0},
        "technical": {"ma": {}, "ma_bull": False},
        "cold_excluded": False, "exclude_reason": "",
        "sources": ["tdx_quotes", "tdx_kline"],
    }


def test_compute_indicators_has_core_fields():
    ind = compute_indicators(_kline())
    assert ind["bars"] == 90
    for k in ("ma5", "ma10", "ma20", "ma60", "bias5", "macd_dif", "macd_dea",
              "rsi6", "rsi12", "rsi24", "vol_ratio_5", "vol_ratio_20", "chg_pct"):
        assert k in ind, k


def test_verdict_risk_when_broken_ma20_and_loss():
    ind = {"last": 11.0, "ma5": 12.44, "ma10": 12.41, "ma20": 11.28, "ma_bull": True,
           "above_ma20": False, "dist_ma20_pct": -2.48, "bias5": -11.56,
           "chg_pct": -7.72, "vol_ratio_20": 1.29}
    v = _verdict(_profile(), ind)
    assert v["level"] == "risk"
    assert any("跌破 MA20" in r for r in v["risks"])
    assert any("亏损" in r for r in v["risks"])


def test_render_report_contains_all_sections():
    ind = compute_indicators(_kline())
    ind["above_ma20"] = False
    ind["chg_pct"] = -7.72
    ind["vol_ratio_20"] = 1.29
    report = render_report(_profile(), ind)
    for section in ("核心结论", "技术面", "量价", "估值与财务", "风险排查", "操作建议", "一句话总结", "免责声明"):
        assert section in report, section
    assert "600877" in report and "电科芯片" in report


def test_capital_flow_negative_adds_risk():
    ind = compute_indicators(_kline())
    ind["above_ma20"] = True
    capital = {"net_inflow": -5e8, "net_inflow_ratio": -12.5}
    v = _verdict(_profile(pe=20.0, net_profit=100), ind, capital)
    assert any("主力资金净流出" in r for r in v["risks"])
    report = render_report(_profile(), ind, capital)
    assert "主力资金净额" in report and "量价与资金" in report


def _wave_kline(n=90):
    """带振幅与成交额的确定性波动样本，用于校验 ATR/HV20/ADX/MFI。"""
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    t = np.arange(n)
    close = 10.0 + 2.0 * np.sin(t / 3.0) + 0.05 * t
    high = close + 0.4 + 0.1 * np.abs(np.sin(t))
    low = close - 0.4 - 0.1 * np.abs(np.cos(t))
    volume = 1e6 * (1.0 + 0.3 * np.sin(t / 2.0))
    return pd.DataFrame({
        "open": close, "high": high, "low": low, "close": close,
        "volume": volume, "amount": close * volume * 100.0,
    }, index=idx)


def test_compute_indicators_risk_fields_present():
    ind = compute_indicators(_wave_kline())
    for k in ("atr14", "atr14_pct", "hv20", "adx14", "plus_di14", "minus_di14",
              "adx14_direction", "mfi14", "amplitude_pct", "max_drawdown_60d",
              "dist_60d_high_pct", "vwap20", "vwap20_dev_pct"):
        assert k in ind, k
    assert ind["atr14"] > 0 and ind["atr14_pct"] > 0
    assert ind["hv20"] > 0
    assert 0 <= ind["adx14"] <= 100
    assert 0 <= ind["mfi14"] <= 100
    assert ind["adx14_direction"] in ("UP", "DOWN", "NEUTRAL")
    assert ind["max_drawdown_60d"] <= 0 and ind["dist_60d_high_pct"] <= 0
    assert ind["vwap20"] > 0


def test_compute_indicators_missing_columns_safe():
    close_only = pd.DataFrame({"close": np.linspace(10, 12, 90)})
    ind = compute_indicators(close_only)
    for k in ("atr14", "adx14", "mfi14", "amplitude_pct", "vwap20"):
        assert k not in ind, k
    assert "hv20" in ind
    short = compute_indicators(_wave_kline(5))
    for k in ("atr14", "hv20", "adx14", "mfi14"):
        assert k not in short, k


def test_render_report_contains_risk_indicators():
    report = render_report(_profile(), compute_indicators(_wave_kline()))
    for token in ("ATR(14)", "HV20", "ADX(14)", "MFI(14)", "20 日 VWAP", "60 日最大回撤"):
        assert token in report, token


def test_new_indicators_do_not_change_verdict():
    base = {"last": 11.0, "ma5": 12.44, "ma10": 12.41, "ma20": 11.28, "ma_bull": True,
            "above_ma20": False, "dist_ma20_pct": -2.48, "bias5": -11.56,
            "chg_pct": -7.72, "vol_ratio_20": 1.29}
    enriched = dict(base, atr14=1.5, atr14_pct=13.6, hv20=106.12, adx14=26.33,
                    plus_di14=19.77, minus_di14=22.84, adx14_direction="DOWN",
                    mfi14=62.1, amplitude_pct=21.8, max_drawdown_60d=-23.82)
    assert _verdict(_profile(), base) == _verdict(_profile(), enriched)
