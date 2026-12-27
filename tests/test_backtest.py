import numpy as np
import pandas as pd
import pytest

from src.backtest.rolling import RollingBacktestEngine, RollingBacktestParams, rolling_backtest, simulate

idx = pd.date_range("2024-01-01", periods=100, freq="B")
UP = pd.DataFrame({"close": np.linspace(10, 20, 100)}, index=idx)
FLAT = pd.DataFrame({"close": np.full(100, 10.0)}, index=idx)


def test_simulate_hand_checked_trade_fee_and_equity():
    prices = pd.Series([10.0, 11.0], index=idx[:2])
    pos = pd.Series([1, 1], index=idx[:2])
    sim = simulate(prices, pos, initial_capital=100_000, transaction_cost=0.001)
    trade = sim["trades"][0]
    # A 股整手 100 股：9990 → 9900 股
    assert trade["type"] == "BUY" and trade["shares"] == 9900 and trade["price"] == 10.0
    assert trade["fee"] == pytest.approx(99.0)
    assert sim["equity"].iloc[0] == pytest.approx(901 + 9900 * 10)      # 现金 901 + 9900 股 × 10
    assert sim["equity"].iloc[1] == pytest.approx(901 + 9900 * 11)
    assert sim["returns"].iloc[1] == pytest.approx((901 + 9900 * 11) / (901 + 9900 * 10) - 1)


def test_never_buy_gives_zero_return_and_no_trades():
    r = rolling_backtest(FLAT, pd.Series(0, index=idx), [50], 50)[0]
    assert r.total_return == 0.0 and r.trades == [] and r.win_rate is None
    assert (r.equity == 100_000).all()


def test_always_long_matches_buy_and_hold_with_fees():
    r = rolling_backtest(UP, pd.Series(1, index=idx), [50], 50)[0]
    buy_price = UP["close"].iloc[50]                  # 15.050505...
    shares = int(100_000 / (buy_price * 1.001) / 100) * 100   # 整手后 6600 股
    cash_left = 100_000 - shares * buy_price * 1.001
    assert r.trades[0]["shares"] == 6600
    assert r.total_return == pytest.approx((cash_left + shares * 20.0) / 100_000 - 1)


def test_signal_is_executed_on_the_next_trading_day():
    sig = pd.Series(0, index=idx)
    sig.iloc[60:70] = 1                                  # 60 至 69 日发出持有信号
    r = rolling_backtest(UP, sig, [50], 50)[0]
    buy, sell = r.trades
    assert buy["timestamp"] == idx[61] and sell["timestamp"] == idx[71]   # 各延后一个交易日成交
    assert buy["price"] == pytest.approx(UP["close"].iloc[61])
    assert sell["price"] == pytest.approx(UP["close"].iloc[71])
    assert r.win_rate == 1.0 and r.n_closed_trips == 2 - 1


def test_folds_are_consecutive_and_non_overlapping():
    res = rolling_backtest(UP, pd.Series(1, index=idx), [25], 50)
    assert [(str(r.start_date.date()), str(r.end_date.date())) for r in res] == [
        ("2024-03-11", "2024-04-12"), ("2024-04-15", "2024-05-17")]
    assert all(len(r.returns) == 25 for r in res)


def test_sample_out_is_measured_in_trading_days():
    res = rolling_backtest(UP, pd.Series(1, index=idx), [50], 50)
    assert len(res[0].returns) == 50


def test_sharpe_is_annualized_and_ci_uses_standard_error():
    r = rolling_backtest(UP, pd.Series(1, index=idx), [50], 50)[0]
    mean, std = r.returns.mean(), r.returns.std(ddof=1)
    assert r.sharpe_ratio == pytest.approx(mean / std * np.sqrt(252))
    se = std / np.sqrt(50)
    assert r.confidence_interval == pytest.approx((mean - 1.96 * se, mean + 1.96 * se))


def test_max_drawdown_from_equity():
    prices = pd.Series([10, 12, 9, 11], index=idx[:4])
    sim = simulate(prices, pd.Series([1, 1, 1, 1], index=idx[:4]), transaction_cost=0)
    dd = (sim["equity"] / sim["equity"].cummax() - 1).min()
    assert dd == pytest.approx(9 / 12 - 1)


def test_walk_forward_selects_parameters_in_sample():
    def signal_func(params, data):
        return (data["close"] > data["close"].rolling(params["ma"]).mean()).astype(int)

    engine = RollingBacktestEngine(RollingBacktestParams([25], 40))
    res = engine.run_walk_forward(UP, signal_func, [{"ma": 2}, {"ma": 10}])
    assert len(res) == 2 and all(r.params == {"ma": 2} for r in res)   # 单边上涨中 2 日均线始终在场内胜出


def test_aggregate_groups_by_sample_out():
    engine = RollingBacktestEngine(RollingBacktestParams([25], 50))
    engine.run(UP, pd.Series(1, index=idx))
    summary = engine.aggregate_results()
    assert summary["count"] == 2 and summary["by_sample_out"]["25"]["folds"] == 2
    assert summary["by_sample_out"]["25"]["avg_total_return"] == pytest.approx(
        np.mean([r.total_return for r in engine.results]))


@pytest.mark.parametrize("bad", [
    lambda: rolling_backtest(UP, pd.Series(1, index=idx), [200], 50),            # 样本外超出数据长度
    lambda: rolling_backtest(UP.reset_index(drop=True), pd.Series(1, index=idx)),  # 非日期索引
    lambda: rolling_backtest(UP, pd.Series(2, index=idx), [50], 50),             # 非法信号
    lambda: rolling_backtest(UP, pd.Series(1, index=idx[:99]), [50], 50),        # 索引不对齐
    lambda: rolling_backtest(UP, pd.Series([np.nan] * 100, index=idx), [50], 50),
])
def test_invalid_inputs_raise_instead_of_being_skipped(bad):
    with pytest.raises(ValueError):
        bad()


def test_default_construction():
    assert RollingBacktestEngine().params.sample_out_sizes == [100, 150, 200]
