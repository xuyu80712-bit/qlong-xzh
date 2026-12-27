"""
评分引擎：逐股计算因子 → 在股票池横截面上做百分位排名 → 加权合成

- 只使用不晚于 as_of 的数据计算因子
- 因子算不出来时记录原因并标记该因子不可用，不用 0 代替；可用的因子不足 min_factors 个时该股票不给分
- 百分位在股票池的横截面上比较（已按因子方向调整），百分位排名不受极端值影响，不再做截尾
- 输出包含 8 字段契约：universe_id、normalization_version、score_unavailable、
  score_unavailable_reason、valid_sample_n、as_of、universe_membership、benchmark_scope

输入数据：DataFrame，DatetimeIndex（交易日），包含 stock 列以及 close、volume，
可选 market_cap（或 shares，配合 close 计算市值）。
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

SCORING_CONTRACT_V1 = {
    "fields": [
        "universe_id", "normalization_version", "score_unavailable", "score_unavailable_reason",
        "valid_sample_n", "as_of", "universe_membership", "benchmark_scope",
    ],
    "version": "v1",
}

DEFAULT_WEIGHTS = {"momentum": 0.3, "volatility": 0.2, "volume_ratio": 0.2, "market_cap": 0.3}
# 1：数值越大越好；-1：数值越小越好
# 注意 market_cap=1 表示「大市值加分」；若做小市值/小盘动量策略应显式传 directions 把 market_cap 设为 -1，
# 避免默认方向与策略意图相悖。
DEFAULT_DIRECTIONS = {"momentum": 1, "volatility": -1, "volume_ratio": 1, "market_cap": 1}
MOMENTUM_WINDOW = 20
VOLATILITY_WINDOW = 20


@dataclass
class ScoringResult:
    universe_id: str
    as_of: datetime
    factor_scores: Dict[str, float] = field(default_factory=dict)   # 可用因子的原始值
    factor_errors: Dict[str, str] = field(default_factory=dict)    # 不可用因子及原因
    factor_weights: Dict[str, float] = field(default_factory=dict)  # 实际生效的归一化权重（缺失因子被剔除后重新归一）
    score: Optional[float] = None
    percentile: Optional[float] = None
    normalization_version: str = SCORING_CONTRACT_V1["version"]
    valid_sample_n: int = 0
    universe_membership: bool = True
    benchmark_scope: str = "all_market"

    @property
    def unavailable_factors(self) -> List[str]:
        return sorted(self.factor_errors)

    @property
    def score_unavailable(self) -> bool:
        return self.score is None

    @property
    def score_unavailable_reason(self) -> Optional[str]:
        if self.score is not None:
            return None
        if self.factor_errors:
            return "因子不可用：" + "；".join(f"{k}: {v}" for k, v in sorted(self.factor_errors.items()))
        return "未知原因"

    @property
    def is_valid(self) -> bool:
        return self.score is not None

    def to_dict(self) -> Dict[str, Any]:
        """包含 8 字段契约 + 因子明细"""
        return {
            "universe_id": self.universe_id,
            "normalization_version": self.normalization_version,
            "score_unavailable": self.score_unavailable,
            "score_unavailable_reason": self.score_unavailable_reason,
            "valid_sample_n": self.valid_sample_n,
            "as_of": pd.Timestamp(self.as_of).isoformat(),
            "universe_membership": self.universe_membership,
            "benchmark_scope": self.benchmark_scope,
            "score": self.score,
            "percentile": self.percentile,
            "factor_scores": self.factor_scores,
            "factor_weights": self.factor_weights,
            "factor_errors": self.factor_errors,
        }


class ScoringEngine:
    def __init__(
        self,
        weights: Optional[Dict[str, float]] = None,
        directions: Optional[Dict[str, int]] = None,
        min_factors: int = 2,
        benchmark_scope: str = "all_market",
    ):
        self.weights = dict(weights) if weights else dict(DEFAULT_WEIGHTS)
        self.directions = {**DEFAULT_DIRECTIONS, **(directions or {})}
        unknown = set(self.weights) - set(self.directions)
        if unknown:
            raise ValueError(f"权重里的因子没有配置方向: {sorted(unknown)}")
        if min_factors < 1:
            raise ValueError("min_factors 必须 ≥ 1")
        if any(w <= 0 for w in self.weights.values()):
            raise ValueError("权重必须大于 0")
        self.min_factors = min_factors
        self.benchmark_scope = benchmark_scope

    @property
    def contract(self) -> Dict[str, Any]:
        return SCORING_CONTRACT_V1

    # ------------------------------------------------------------ 因子
    @staticmethod
    def _history(data: pd.DataFrame, stock: str, as_of: pd.Timestamp) -> pd.DataFrame:
        h = data.loc[(data["stock"] == stock) & (data.index <= as_of)]
        return h.sort_index()

    def _calc_momentum(self, h: pd.DataFrame) -> float:
        if len(h) < MOMENTUM_WINDOW + 1:
            raise ValueError(f"只有 {len(h)} 个交易日，不足 {MOMENTUM_WINDOW + 1} 个")
        return float(h["close"].iloc[-1] / h["close"].iloc[-(MOMENTUM_WINDOW + 1)] - 1)

    def _calc_volatility(self, h: pd.DataFrame) -> float:
        if len(h) < VOLATILITY_WINDOW + 1:
            raise ValueError(f"只有 {len(h)} 个交易日，不足 {VOLATILITY_WINDOW + 1} 个")
        return float(h["close"].pct_change().tail(VOLATILITY_WINDOW).std())

    def _calc_volume_ratio(self, h: pd.DataFrame) -> float:
        if "volume" not in h.columns:
            raise ValueError("数据中没有 volume 列")
        if len(h) < 21:
            raise ValueError(f"只有 {len(h)} 个交易日，不足 21 个")
        vol = h["volume"].astype(float)
        base = vol.iloc[-20:-5].mean()
        if not base > 0:
            raise ValueError("前 15 日平均成交量为 0 或缺失，无法计算比值")
        return float(vol.iloc[-5:].mean() / base)

    @staticmethod
    def _calc_market_cap(h: pd.DataFrame) -> float:
        if "market_cap" in h.columns:
            value = h["market_cap"].iloc[-1]
        elif "shares" in h.columns:
            value = h["close"].iloc[-1] * h["shares"].iloc[-1]
        else:
            raise ValueError("数据中没有 market_cap 列（也没有 shares 列），市值因子不可用")
        if pd.isna(value):
            raise ValueError("市值数据缺失")
        if value <= 0:
            raise ValueError(f"市值数值无效: {value}")
        return float(value)

    def compute_factors(self, h: pd.DataFrame) -> Dict[str, float]:
        """计算全部因子；任一因子失败会抛出异常。评分流程内部会逐个捕获并记录原因"""
        return {
            "momentum": self._calc_momentum(h),
            "volatility": self._calc_volatility(h),
            "volume_ratio": self._calc_volume_ratio(h),
            "market_cap": self._calc_market_cap(h),
        }

    # ------------------------------------------------------------ 评分
    def score_universe(
        self,
        data: pd.DataFrame,
        universe: List[str],
        as_of: datetime,
        benchmark_scope: Optional[str] = None,
    ) -> List[ScoringResult]:
        """对股票池评分，返回与 universe 顺序一致的结果；无法评分的股票也包含在内并写明原因"""
        if not universe:
            raise ValueError("universe 不能为空")
        if len(set(universe)) != len(universe):
            raise ValueError("universe 中有重复的股票")
        if not isinstance(data, pd.DataFrame) or data.empty:
            raise ValueError("data 必须是非空 DataFrame")
        if not isinstance(data.index, pd.DatetimeIndex):
            raise ValueError("data 的索引必须是 DatetimeIndex（交易日）")
        if "stock" not in data.columns or "close" not in data.columns:
            raise ValueError("data 必须包含 stock、close 列")
        as_of = pd.Timestamp(as_of)
        scope = benchmark_scope or self.benchmark_scope

        results = []
        for stock in universe:
            res = ScoringResult(universe_id=stock, as_of=as_of.to_pydatetime(), benchmark_scope=scope)
            results.append(res)
            try:
                h = self._history(data, stock, as_of)
            except Exception as e:  # stock 列内容异常
                res.universe_membership = False
                res.factor_errors = {name: f"无法取到该股票的数据: {e}" for name in self.weights}
                continue
            if h.empty:
                res.universe_membership = False
                res.factor_errors = {name: f"数据中没有 {stock} 在 {as_of.date()} 及之前的记录" for name in self.weights}
                continue
            for name in self.weights:
                try:
                    res.factor_scores[name] = float(getattr(self, f"_calc_{name}")(h))
                except Exception as e:
                    res.factor_errors[name] = str(e)

        scored = [r for r in results if len(r.factor_scores) >= self.min_factors]
        percentiles: Dict[str, Dict[str, float]] = {r.universe_id: {} for r in scored}
        for name, direction in self.directions.items():
            values = pd.Series(
                {r.universe_id: r.factor_scores[name] for r in scored if name in r.factor_scores}, dtype=float)
            if len(values) < 2:
                continue  # 只有一只股票时无法排名，该因子按缺失处理
            for uid, p in (values * direction).rank(pct=True).items():
                percentiles[uid][name] = float(p)

        scores = {}
        for r in scored:
            pcts = percentiles[r.universe_id]
            if len(pcts) < self.min_factors:
                for name in sorted(set(self.weights) - set(pcts)):
                    r.factor_errors.setdefault(name, "股票池中该因子的有效样本不足 2 只，无法排名")
                continue
            wsum = sum(self.weights[n] for n in pcts)
            r.factor_weights = {n: self.weights[n] / wsum for n in pcts}
            scores[r.universe_id] = sum(pcts[n] * r.factor_weights[n] for n in pcts)

        score_series = pd.Series(scores, dtype=float)
        for r in results:
            if r.universe_id in scores:
                r.score = float(scores[r.universe_id])
                r.percentile = float(score_series.rank(pct=True)[r.universe_id]) if len(scores) > 1 else None
            elif not r.factor_errors:
                r.factor_errors = {name: "股票池中没有可比较的股票" for name in self.weights}
            r.valid_sample_n = len(scores)
        return results


def score_universe(data: pd.DataFrame, universe: List[str], as_of: datetime, **kwargs) -> List[ScoringResult]:
    """便捷函数：批量评分"""
    return ScoringEngine().score_universe(data, universe, as_of, **kwargs)
