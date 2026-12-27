"""
滚动样本外回测

- 按信号模拟持仓：当日目标仓位 = 前一交易日信号，在当日收盘价成交，计入手续费，逐日计算账户净值
- 真正滚动：从第 rolling_window 个交易日起，把其后的数据切成互不重叠的样本外区间（每段 sample_out_days 个交易日），逐段评估
- 绩效指标全部由账户净值和成交记录计算：总收益、年化夏普（252 个交易日）、最大回撤、胜率（盈利的闭合交易笔数占比）
- 信号约定：1 = 持有多头，0 = 空仓，-1 = 卖出（等价于 0）
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

TRADING_DAYS_PER_YEAR = 252
Z_95 = 1.96


@dataclass
class BacktestResult:
    """一个样本外区间的回测结果"""
    start_date: pd.Timestamp
    end_date: pd.Timestamp
    sample_out_days: int
    initial_capital: float
    transaction_cost: float
    returns: pd.Series                 # 策略日收益
    equity: pd.Series                  # 账户净值（期末持仓按收盘价计值，不强制平仓）
    trades: List[Dict[str, Any]]        # 成交记录
    total_return: float
    sharpe_ratio: float                # 年化
    max_drawdown: float                # ≤ 0
    avg_return: float                  # 日平均收益
    win_rate: Optional[float]          # 盈利的闭合交易笔数占比；没有闭合交易时为 None
    n_closed_trips: int
    confidence_interval: Tuple[float, float]  # 日平均收益的 95% 置信区间
    params: Optional[Dict[str, Any]] = None     # 滚动优化参数时选中的参数
    errors: List[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.errors

    @property
    def cumulative_returns(self) -> pd.Series:
        return (1 + self.returns).cumprod()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "sample_out_days": self.sample_out_days,
            "total_return": self.total_return,
            "sharpe_ratio": self.sharpe_ratio,
            "max_drawdown": self.max_drawdown,
            "avg_return": self.avg_return,
            "win_rate": self.win_rate,
            "n_trades": len(self.trades),
            "n_closed_trips": self.n_closed_trips,
            "confidence_interval": self.confidence_interval,
            "final_equity": float(self.equity.iloc[-1]),
            "params": self.params,
        }


@dataclass
class RollingBacktestParams:
    sample_out_sizes: List[int]
    rolling_window: int = 250


def _validate_frame(market_data: pd.DataFrame, signals: pd.Series) -> pd.DataFrame:
    if not isinstance(market_data, pd.DataFrame) or market_data.empty:
        raise ValueError("market_data 必须是非空 DataFrame")
    if not isinstance(market_data.index, pd.DatetimeIndex):
        raise ValueError("market_data 的索引必须是 DatetimeIndex（交易日）")
    if not market_data.index.is_monotonic_increasing:
        raise ValueError("market_data 必须按日期升序排列")
    if not market_data.index.is_unique:
        raise ValueError("market_data 的日期有重复")
    if "close" not in market_data.columns:
        raise ValueError("market_data 必须包含 close 列")
    if not isinstance(signals, pd.Series) or signals.empty:
        raise ValueError("signals 必须是非空 Series")
    if not signals.index.equals(market_data.index):
        raise ValueError("signals 的索引必须与 market_data 的索引一致")
    bad = set(pd.unique(signals.dropna())) - {-1, 0, 1}
    if bad or signals.isna().any():
        raise ValueError(f"信号只能是 1、0、-1，发现: {sorted(map(str, bad))}{'、缺失值' if signals.isna().any() else ''}")
    close = pd.to_numeric(market_data["close"], errors="coerce")
    if close.isna().any():
        raise ValueError("close 列存在缺失或非数值")
    return market_data.assign(close=close)


def _to_positions(signals: pd.Series) -> pd.Series:
    """当日仓位 = 前一交易日信号；首日无信号视为空仓"""
    return signals.shift(1).fillna(0).clip(lower=0)


def simulate(
    prices: pd.Series,
    target_positions: pd.Series,
    initial_capital: float = 100_000.0,
    transaction_cost: float = 0.001,
    *,
    market_data: Optional[pd.DataFrame] = None,
    lot_size: int = 100,
    slippage: float = 0.0,
    stamp_tax: float = 0.0005,
) -> Dict[str, Any]:
    """
    按目标仓位逐日模拟。target_positions 为当日的目标仓位（1 多头 / 0 空仓），当日收盘价成交。

    交易约束（可配置）：
    - lot_size：A 股整手（默认 100 股），按整手向下取整；
    - slippage：成交滑点（默认 0）；买入价 = 收盘价 × (1+滑点)，卖出价 = 收盘价 × (1-滑点)；
    - stamp_tax：卖出印花税（默认 0.0005 = 0.05%，仅卖出计）；
    - market_data 提供 limit_up / limit_down / suspended 列时：收盘封涨停不买、封跌停不卖、停牌不交易。

    返回 equity（净值）、returns（日收益）、trades、trip_profits。
    """
    if initial_capital <= 0:
        raise ValueError("initial_capital 必须大于 0")
    if not 0 <= transaction_cost < 1:
        raise ValueError("transaction_cost 必须在 [0, 1) 之间")
    if lot_size < 1:
        raise ValueError("lot_size 必须 ≥ 1")
    if not 0 <= slippage < 1:
        raise ValueError("slippage 必须在 [0, 1) 之间")
    if not 0 <= stamp_tax < 1:
        raise ValueError("stamp_tax 必须在 [0, 1) 之间")

    limit_up = limit_down = suspended = None
    if market_data is not None:
        if "limit_up" in market_data.columns:
            limit_up = market_data["limit_up"]
        if "limit_down" in market_data.columns:
            limit_down = market_data["limit_down"]
        if "suspended" in market_data.columns:
            suspended = market_data["suspended"]
    lu = limit_up.to_numpy() if limit_up is not None else None
    ld = limit_down.to_numpy() if limit_down is not None else None
    sus = suspended.to_numpy() if suspended is not None else None

    cash, shares, prev_equity = float(initial_capital), 0, float(initial_capital)
    entry_price = entry_fee = 0.0
    equities, returns, trades, trip_profits = [], [], [], []
    for k, (date, price, target) in enumerate(zip(prices.index, prices.to_numpy(), target_positions.to_numpy())):
        if np.isnan(price):
            raise ValueError(f"{date.date()} 的收盘价缺失，无法成交")
        halted = bool(sus[k]) if sus is not None else False
        if target == 1 and shares == 0 and not halted:
            if lu is not None and not np.isnan(lu[k]) and price >= lu[k]:
                pass  # 收盘封涨停，买不进
            else:
                fill = price * (1 + slippage)
                cost_per = fill * (1 + transaction_cost)
                shares = int(cash / cost_per / lot_size) * lot_size
                if shares > 0:
                    entry_fee = shares * fill * transaction_cost
                    cash -= shares * fill + entry_fee
                    entry_price = fill
                    trades.append({"type": "BUY", "timestamp": date, "price": fill, "shares": shares, "fee": entry_fee})
        elif target != 1 and shares > 0 and not halted:
            if ld is not None and not np.isnan(ld[k]) and price <= ld[k]:
                pass  # 收盘封跌停，卖不出
            else:
                fill = price * (1 - slippage)
                exit_fee = shares * fill * transaction_cost
                tax = shares * fill * stamp_tax
                cash += shares * fill - exit_fee - tax
                trip_profits.append((fill - entry_price) * shares - entry_fee - exit_fee - tax)
                trades.append({"type": "SELL", "timestamp": date, "price": fill, "shares": shares,
                               "fee": exit_fee, "stamp_tax": tax})
                shares = 0
        equity = cash + shares * price
        equities.append(equity)
        returns.append(equity / prev_equity - 1)
        prev_equity = equity
    return {
        "equity": pd.Series(equities, index=prices.index),
        "returns": pd.Series(returns, index=prices.index),
        "trades": trades,
        "trip_profits": trip_profits,
    }


def _performance(sim: Dict[str, Any], initial_capital: float) -> Dict[str, Any]:
    ret = sim["returns"]
    n = len(ret)
    mean, std = float(ret.mean()), float(ret.std(ddof=1)) if n > 1 else 0.0
    if np.isnan(std):
        std = 0.0
    equity = sim["equity"]
    running_max = equity.cummax()
    se = std / np.sqrt(n) if n > 0 else 0.0
    return {
        "total_return": float(equity.iloc[-1] / initial_capital - 1),
        "sharpe_ratio": mean / std * np.sqrt(TRADING_DAYS_PER_YEAR) if std > 0 else 0.0,
        "max_drawdown": float((equity / running_max - 1).min()),
        "avg_return": mean,
        "confidence_interval": (mean - Z_95 * se, mean + Z_95 * se),
        "win_rate": float(np.mean([p > 0 for p in sim["trip_profits"]])) if sim["trip_profits"] else None,
        "n_closed_trips": len(sim["trip_profits"]),
    }


class RollingBacktestEngine:
    def __init__(self, params: Optional[RollingBacktestParams] = None):
        self.params = params or RollingBacktestParams(sample_out_sizes=[100, 150, 200])
        if self.params.rolling_window < 1:
            raise ValueError("rolling_window 必须 ≥ 1")
        if not self.params.sample_out_sizes or any(s < 1 for s in self.params.sample_out_sizes):
            raise ValueError("sample_out_sizes 必须是 ≥ 1 的整数列表")
        self.results: List[BacktestResult] = []

    def _folds(self, n: int, sample_out: int) -> List[Tuple[int, int]]:
        w, folds, i = self.params.rolling_window, [], self.params.rolling_window
        while i + sample_out <= n:
            folds.append((i, sample_out))
            i += sample_out
        if not folds:
            raise ValueError(
                f"数据只有 {n} 个交易日，窗口 {w} + 样本外 {sample_out} 超出范围，无法回测")
        return folds

    def _run_fold(self, data, positions, i, s, initial_capital, transaction_cost, params=None,
                  lot_size=100, slippage=0.0, stamp_tax=0.0005):
        """positions 为该样本外区间（第 i 到 i+s-1 行）各日的目标仓位"""
        seg = data.iloc[i:i + s]
        if len(positions) != len(seg):
            raise ValueError("目标仓位的长度必须与样本外区间一致")
        sim = simulate(seg["close"], positions, initial_capital, transaction_cost,
                       market_data=seg, lot_size=lot_size, slippage=slippage, stamp_tax=stamp_tax)
        perf = _performance(sim, initial_capital)
        return BacktestResult(
            start_date=seg.index[0], end_date=seg.index[-1], sample_out_days=s,
            initial_capital=initial_capital, transaction_cost=transaction_cost,
            returns=sim["returns"], equity=sim["equity"], trades=sim["trades"],
            params=params, **perf,
        )

    def run(
        self,
        market_data: pd.DataFrame,
        signals: pd.Series,
        initial_capital: float = 100_000.0,
        transaction_cost: float = 0.001,
        lot_size: int = 100,
        slippage: float = 0.0,
        stamp_tax: float = 0.0005,
    ) -> List[BacktestResult]:
        """信号固定的滚动评估。每个样本外长度各返回若干段结果，失败时抛出异常而不是跳过"""
        data = _validate_frame(market_data, signals)
        positions = _to_positions(signals)
        results = []
        for s in self.params.sample_out_sizes:
            for i, _ in self._folds(len(data), s):
                results.append(self._run_fold(data, positions.iloc[i:i + s], i, s, initial_capital, transaction_cost,
                                              lot_size=lot_size, slippage=slippage, stamp_tax=stamp_tax))
        self.results = results
        return results

    def run_walk_forward(
        self,
        market_data: pd.DataFrame,
        signal_func: Callable[..., pd.Series],
        param_grid: Iterable[Dict[str, Any]],
        initial_capital: float = 100_000.0,
        transaction_cost: float = 0.001,
        select_by: str = "sharpe_ratio",
        lot_size: int = 100,
        slippage: float = 0.0,
        stamp_tax: float = 0.0005,
    ) -> List[BacktestResult]:
        """
        真正的滚动优化：每段只用此前的 rolling_window 个交易日（样本内）挑选参数，
        再用选中的参数在紧随其后的样本外区间评估。signal_func(params, data) 返回与 data 索引对齐的信号。

        样本外信号按「逐日因果」计算：第 t 日的信号只用不晚于 t 的数据（data.iloc[:t+1]），
        杜绝 signal_func 做全窗口归一化 / rank(pct) / z-score 等非因果运算时把未来信息泄漏进样本外。
        """
        grid = list(param_grid)
        if not grid:
            raise ValueError("param_grid 不能为空")
        data = _validate_frame(market_data, pd.Series(0, index=market_data.index))
        w = self.params.rolling_window
        results = []
        for s in self.params.sample_out_sizes:
            for i, _ in self._folds(len(data), s):
                best, best_key = None, None
                for params in grid:
                    sig = signal_func(params, data.iloc[i - w:i])
                    _validate_frame(data.iloc[i - w:i], sig)
                    perf = _performance(
                        simulate(data["close"].iloc[i - w:i], _to_positions(sig), initial_capital, transaction_cost,
                                 market_data=data.iloc[i - w:i], lot_size=lot_size, slippage=slippage, stamp_tax=stamp_tax),
                        initial_capital)
                    key = perf[select_by]
                    if best_key is None or key > best_key:
                        best, best_key = params, key
                # 逐日因果计算样本外信号：第 t 日信号只用 ≤t 的数据，防止未来函数
                out_sig = []
                for t in range(i, i + s):
                    window = data.iloc[:t + 1]
                    sig_t = signal_func(best, window)
                    _validate_frame(window, sig_t)
                    out_sig.append(float(sig_t.iloc[-1]))
                sig = pd.Series(out_sig, index=data.index[i:i + s])
                pos = _to_positions(sig)  # 当日仓位 = 前一交易日信号
                results.append(self._run_fold(data, pos, i, s, initial_capital, transaction_cost, dict(best),
                                              lot_size=lot_size, slippage=slippage, stamp_tax=stamp_tax))
        self.results = results
        return results

    def aggregate_results(self) -> Dict[str, Any]:
        """按样本外长度汇总各段结果；没有任何结果时抛出异常"""
        if not self.results:
            raise ValueError("尚未运行回测，没有可汇总的结果")
        summary: Dict[str, Any] = {"count": len(self.results), "by_sample_out": {}}
        for s in sorted({r.sample_out_days for r in self.results}):
            rs = [r for r in self.results if r.sample_out_days == s]
            rets = np.array([r.total_return for r in rs])
            sharpes = np.array([r.sharpe_ratio for r in rs])
            se = rets.std(ddof=1) / np.sqrt(len(rets)) if len(rets) > 1 else float("nan")
            wr = [r.win_rate for r in rs if r.win_rate is not None]
            summary["by_sample_out"][str(s)] = {
                "folds": len(rs),
                "avg_total_return": float(rets.mean()),
                "std_total_return": float(rets.std(ddof=1)) if len(rets) > 1 else None,
                "ci_total_return": (float(rets.mean() - Z_95 * se), float(rets.mean() + Z_95 * se)) if len(rets) > 1 else None,
                "avg_sharpe": float(sharpes.mean()),
                "avg_max_drawdown": float(np.mean([r.max_drawdown for r in rs])),
                "avg_win_rate": float(np.mean(wr)) if wr else None,
            }
        summary["results"] = [r.to_dict() for r in self.results]
        return summary


def rolling_backtest(
    market_data: pd.DataFrame,
    signals: pd.Series,
    sample_out_sizes: Sequence[int] = (100, 150, 200),
    rolling_window: int = 250,
    **kwargs,
) -> List[BacktestResult]:
    """便捷函数：执行滚动回测"""
    engine = RollingBacktestEngine(RollingBacktestParams(list(sample_out_sizes), rolling_window))
    return engine.run(market_data, signals, **kwargs)
