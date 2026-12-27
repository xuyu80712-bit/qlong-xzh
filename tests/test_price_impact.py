"""价格冲击因子流水线的关键口径测试：复权、严格窗口、IC 方向、无前视。"""

import numpy as np
import pandas as pd

from src.factor.price_impact import (
    compute_ic,
    compute_groups,
    prepare_and_compute_factor,
    run_backtest,
    to_wide,
)


def _basic(codes, list_date="20200101"):
    return pd.DataFrame(
        {
            "ts_code": list(codes),
            "name": ["测试股"] * len(codes),
            "list_date": [list_date] * len(codes),
        }
    )


def _panel(rows):
    return pd.DataFrame(rows)


def test_adjusted_return_removes_ex_right_gap():
    """复权因子把除权跳空拼回，避免误判为暴跌。"""
    panel = _panel(
        [
            dict(ts_code="000001.SZ", trade_date="20240102", open=10.0, close=10.0,
                 pre_close=10.0, vol=1000.0, amount=1e5, adj_factor=1.0),
            # Tushare 口径：除权日 pre_close 已按除权参考价调整
            dict(ts_code="000001.SZ", trade_date="20240103", open=5.0, close=5.0,
                 pre_close=5.0, vol=1000.0, amount=1e5, adj_factor=2.0),
        ]
    )
    out = prepare_and_compute_factor(panel, _basic(["000001.SZ"]), window=2)
    assert np.allclose(out["close_adj"].to_numpy(), [10.0, 10.0], atol=1e-6)
    assert np.allclose(out["ret"].to_numpy(), [0.0, 0.0], atol=1e-6)


def test_factor_only_down_days_and_strict_window():
    """仅下跌日贡献冲击；窗口内任一日数据缺失则当日不输出因子。"""
    n = 45
    dates = pd.bdate_range("2024-01-01", periods=n).strftime("%Y%m%d")
    # 交替涨跌：偶数日跌 1%，奇数日涨 1%
    closes, pre = [], 10.0
    for i in range(n):
        closes.append(pre)
        pre = pre * (0.99 if i % 2 == 0 else 1.01)
    rows = [
        dict(ts_code="000001.SZ", trade_date=d, open=c, close=c,
             pre_close=10.0 if i == 0 else closes[i - 1],
             vol=1000.0, amount=1e5, adj_factor=1.0)
        for i, (d, c) in enumerate(zip(dates, closes))
    ]
    # 引入一次成交额缺失
    rows[10]["amount"] = np.nan
    out = prepare_and_compute_factor(_panel(rows), _basic(["000001.SZ"]), window=20)
    assert out["factor"].iloc[:19].isna().all()
    # 第 10 日缺失影响所有含该日的 20 日窗口，即索引 19~29
    assert out["factor"].iloc[19:30].isna().all()
    # 索引 30 起窗口 [11..30] 不含缺失日，恢复输出且为正值
    assert (out["factor"].iloc[30:] > 0).all()


def test_rank_ic_direction():
    """因子与未来收益同向时 Rank IC 为正，反向时为负。"""
    dates = ["20240102", "20240103"]
    codes = ["A", "B", "C", "D"]
    f = pd.DataFrame(
        [[1.0, 2.0, 3.0, 4.0], [4.0, 3.0, 2.0, 1.0]], index=dates, columns=codes
    )
    r_pos = f.copy()
    r_neg = -f
    ic_pos = compute_ic(f, r_pos, min_n=2)
    ic_neg = compute_ic(f, r_neg, min_n=2)
    assert np.allclose(ic_pos["ic"], 1.0)
    assert np.allclose(ic_neg["ic"], -1.0)


def test_backtest_gross_uses_prior_day_holdings():
    """调仓日收盘确定持仓，次日才计收益，无前视偏差。"""
    n = 30
    dates = pd.bdate_range("2024-01-01", periods=n).strftime("%Y%m%d")
    rows, bench = [], []
    for i, d in enumerate(dates):
        for code, shock in (("A", -0.01), ("B", -0.001)):
            rows.append(
                dict(ts_code=code, trade_date=d, open=10.0, close=10.0,
                     pre_close=10.0 / (1 + shock), vol=1000.0,
                     amount=1e5 if code == "A" else 1e8, adj_factor=1.0)
            )
        bench.append(dict(trade_date=d, pct_chg=0.0))
    panel = _panel(rows)
    basic = _basic(["A", "B"])
    long_df = prepare_and_compute_factor(panel, basic, window=20)
    factor_w = to_wide(long_df, "factor")
    bt = run_backtest(long_df, factor_w, pd.DataFrame(bench), top_n=1, rebalance_every=5)
    first_reb = list(bt["holdings"].keys())[0]
    # 第一个调仓日当天空仓，建仓一次买入，成本 = 手续费 + 滑点（无卖出印花税）
    assert np.isclose(bt["daily_ret"].loc[first_reb],
                      -(bt["metrics"]["commission"] + bt["metrics"]["slippage"]), atol=1e-9)
    next_day = dates[dates.tolist().index(first_reb) + 1]
    # 次日开始享有持仓 A 的当日下跌收益（约 -1%），而非 0
    assert np.isclose(bt["daily_ret"].loc[next_day], -0.01, atol=1e-4)
