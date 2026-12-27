"""通达信股票池批量取数 + 回测 / 评分入口

把一批股票从通达信拉取 K 线（和实时行情），喂给回测与评分引擎。

- backtest_pool：对每只股票单独回测（各自按信号模拟持仓）
- score_pool：构建横截面长表，对股票池统一评分
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Union

import pandas as pd

from src.backtest.rolling import BacktestResult, RollingBacktestEngine, RollingBacktestParams
from src.data.degrade import is_quota_error
from src.data.mx_client import MXClient
from src.data.tdx_client import TDXClient
from src.scoring.engine import ScoringEngine, ScoringResult

logger = logging.getLogger(__name__)

SetcodeSpec = Union[str, Dict[str, str]]


def default_ma_signal(kline: pd.DataFrame, window: int = 20) -> pd.Series:
    """默认策略：收盘价高于 window 日均线则持有"""
    return (kline["close"] > kline["close"].rolling(window).mean()).astype(int)


class TDXPoolDataSource:
    """批量取通达信行情，并转成回测 / 评分需要的格式"""

    def __init__(self, client: Optional[TDXClient] = None, fallback: Optional[MXClient] = None):
        self.client = client or TDXClient()
        self.fallback = fallback if fallback is not None else MXClient()

    # ------------------------------------------------------------ 取数
    @staticmethod
    def _setcode_for(code: str, setcode: SetcodeSpec) -> str:
        return setcode.get(code, "1") if isinstance(setcode, dict) else setcode

    def _should_fallback(self, exc: Exception) -> bool:
        return self.fallback is not None and self.fallback.configured and is_quota_error(exc)

    def fetch_kline(self, code: str, setcode: SetcodeSpec = "1", period: str = "4",
                    want_num: int = 250, adjust: str = "1") -> pd.DataFrame:
        try:
            return self.client.kline(code, setcode=self._setcode_for(code, setcode),
                                     period=period, want_num=want_num, adjust=adjust)
        except Exception as e:
            if self._should_fallback(e):
                logger.warning("通达信 K 线失败(%s)，回退东方财富妙想: %s", code, e)
                logger.warning("妙想 K 线仅含 close/volume（缺 open/high/low），且为不复权口径，忽略 adjust=%s", adjust)
                return self.fallback.kline(code, want_num=want_num)
            raise

    def fetch_pool_kline(self, codes: List[str], setcode: SetcodeSpec = "1", period: str = "4",
                         want_num: int = 250, adjust: str = "1") -> Dict[str, pd.DataFrame]:
        return {code: self.fetch_kline(code, setcode, period, want_num, adjust) for code in codes}

    def fetch_quotes(self, code: str, setcode: SetcodeSpec = "1") -> dict:
        try:
            return self.client.quotes(code, setcode=self._setcode_for(code, setcode))
        except Exception as e:
            if self._should_fallback(e):
                logger.warning("通达信行情失败(%s)，回退东方财富妙想: %s", code, e)
                return self.fallback.quote(code)
            raise

    # ------------------------------------------------------------ 板块成分股
    def get_board_constituents(self, board: str, max_constituents: Optional[int] = None,
                               page_size: int = 100) -> List[Dict[str, str]]:
        """板块名称或板块代码 → 成分股列表 [{code, name, market, setcode}]

        - 板块代码（纯数字，如 880766）走 board_detail 接口（概念板块精确）
        - 板块名称（如"白酒"）走选股接口，行业板块（881xxx）也能取到，自动翻页
        - max_constituents 限制返回数量
        """
        if board.isdigit():
            return self.client.board_constituents(board, max_constituents=max_constituents)
        return self.client.screener_constituents(board, page_size=page_size, max_constituents=max_constituents)

    # ------------------------------------------------------------ 转格式
    def build_scoring_frame(self, codes: List[str], setcode: SetcodeSpec = "1",
                            want_num: int = 60, adjust: str = "1") -> pd.DataFrame:
        """构建评分长表：DatetimeIndex + stock、close、volume、market_cap（总市值，来自实时行情）"""
        market_cap: Dict[str, Optional[float]] = {}
        for code in codes:
            try:
                q = self.fetch_quotes(code, setcode)
                zsz = q.get("ExtInfo", {}).get("ZSZ")
                market_cap[code] = float(zsz) if zsz else None
            except Exception as e:
                logger.warning("取 %s 总市值失败，market_cap 因子将不可用: %s", code, e)
                market_cap[code] = None

        rows = []
        for code in codes:
            kline = self.fetch_kline(code, setcode, "4", want_num, adjust)
            last_date = kline.index.max()
            for date, r in kline.iterrows():
                row = {"stock": code, "date": date, "close": float(r["close"]), "volume": float(r["volume"])}
                # 市值仅在最新交易日填写；历史 bar 不填，避免用当前总市值回填历史造成前视偏差
                if market_cap[code] is not None and date == last_date:
                    row["market_cap"] = market_cap[code]
                rows.append(row)
        return pd.DataFrame(rows).set_index("date")


# ---------------------------------------------------------------- 评分入口
@dataclass
class PoolScoringResult:
    as_of: datetime
    results: List[ScoringResult]

    def ranked(self) -> List[ScoringResult]:
        """按综合分从高到低排序（无法评分的排在末尾）"""
        return sorted(self.results, key=lambda r: (r.score is None, -(r.score or 0.0)))


def score_pool(codes: List[str], setcode: SetcodeSpec = "1", as_of: Optional[datetime] = None,
               want_num: int = 60, adjust: str = "1", engine: Optional[ScoringEngine] = None,
               client: Optional[TDXClient] = None) -> PoolScoringResult:
    """从通达信批量取数，对股票池评分。

    as_of 默认取各股 K 线最新日期的最大值（等价于「最新可得交易日」）；
    停牌股在该时点无最新 bar，会用其停牌前最后可用数据参与因子计算，
    评分反映其停牌前状态而非臆造当日数值。可显式传入 as_of 指定统一时点。
    """
    ds = TDXPoolDataSource(client)
    frame = ds.build_scoring_frame(codes, setcode=setcode, want_num=want_num, adjust=adjust)
    as_of = pd.Timestamp(as_of) if as_of else frame.index.max()
    results = (engine or ScoringEngine()).score_universe(frame, codes, as_of)
    return PoolScoringResult(as_of=as_of.to_pydatetime(), results=results)


# ---------------------------------------------------------------- 回测入口
@dataclass
class PoolBacktestResult:
    code: str
    results: Optional[List[BacktestResult]] = None
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None


def backtest_pool(codes: List[str], setcode: SetcodeSpec = "1", signal_fn: Callable[[pd.DataFrame], pd.Series] = default_ma_signal,
                  rolling_window: int = 60, sample_out_sizes: List[int] = (60,),
                  initial_capital: float = 100_000.0, transaction_cost: float = 0.001,
                  lot_size: int = 100, slippage: float = 0.0, stamp_tax: float = 0.0005,
                  want_num: int = 250, adjust: str = "1", client: Optional[TDXClient] = None) -> List[PoolBacktestResult]:
    """从通达信批量取数，对每只股票独立回测。单只失败不影响其他股票，错误写入结果"""
    ds = TDXPoolDataSource(client)
    engine = RollingBacktestEngine(RollingBacktestParams(list(sample_out_sizes), rolling_window))
    out: List[PoolBacktestResult] = []
    for code in codes:
        try:
            kline = ds.fetch_kline(code, setcode, "4", want_num, adjust)
            signals = signal_fn(kline)
            results = engine.run(kline, signals, initial_capital, transaction_cost,
                                 lot_size=lot_size, slippage=slippage, stamp_tax=stamp_tax)
            out.append(PoolBacktestResult(code=code, results=results))
        except Exception as e:
            logger.warning("回测 %s 失败: %s", code, e)
            out.append(PoolBacktestResult(code=code, error=f"{type(e).__name__}: {e}"))
    return out


# ---------------------------------------------------------------- 板块入口
def score_board(board: str, as_of: Optional[datetime] = None, want_num: int = 60, adjust: str = "1",
                max_constituents: Optional[int] = None, engine: Optional[ScoringEngine] = None,
                client: Optional[TDXClient] = None) -> PoolScoringResult:
    """对某个通达信板块的成分股批量评分。board 可传板块名称（如"白酒"）或板块代码（如 881135）"""
    ds = TDXPoolDataSource(client)
    cons = ds.get_board_constituents(board, max_constituents=max_constituents)
    codes = [c["code"] for c in cons]
    setcode = {c["code"]: c["setcode"] for c in cons}
    return score_pool(codes, setcode=setcode, as_of=as_of, want_num=want_num, adjust=adjust,
                      engine=engine, client=ds.client)


def backtest_board(board: str, signal_fn: Callable[[pd.DataFrame], pd.Series] = default_ma_signal,
                   rolling_window: int = 60, sample_out_sizes: List[int] = (60,),
                   initial_capital: float = 100_000.0, transaction_cost: float = 0.001,
                   lot_size: int = 100, slippage: float = 0.0, stamp_tax: float = 0.0005,
                   want_num: int = 250, adjust: str = "1", max_constituents: Optional[int] = None,
                   client: Optional[TDXClient] = None) -> List[PoolBacktestResult]:
    """对某个通达信板块的成分股批量回测。board 可传板块名称或板块代码"""
    ds = TDXPoolDataSource(client)
    cons = ds.get_board_constituents(board, max_constituents=max_constituents)
    codes = [c["code"] for c in cons]
    setcode = {c["code"]: c["setcode"] for c in cons}
    return backtest_pool(codes, setcode=setcode, signal_fn=signal_fn, rolling_window=rolling_window,
                         sample_out_sizes=sample_out_sizes, initial_capital=initial_capital,
                         transaction_cost=transaction_cost, lot_size=lot_size, slippage=slippage,
                         stamp_tax=stamp_tax, want_num=want_num, adjust=adjust, client=ds.client)
