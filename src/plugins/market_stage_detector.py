"""
市场阶段检测器：按 as_of 当日（及此前）的指标判定 上涨 / 下跌 / 震荡

必需输入：close、limit_up、limit_down、up_count、down_count；可选：volume。
缺少必需输入或时点不在数据范围内时抛出 ValueError，不给出判定。
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional, Tuple

import pandas as pd

from src.core.plugin_manager import PluginBase

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = ("close", "limit_up", "limit_down", "up_count", "down_count")
MIN_LOOKBACK = 60  # 计算 60 日均线所需

# 各项输入在判定中的最大权重（volume 为可选列，未提供时按其余四项之和归一）
WEIGHTS = {"trend": 0.25, "limit": 0.20, "volume": 0.15, "breadth": 0.20, "index_vs_ma60": 0.10}
STAGE_THRESHOLD = 0.2


@dataclass
class MarketStage:
    stage_name: str           # BULLISH / BEARISH / RANGE
    net_score: float          # -1 到 1，正数偏多，负数偏空
    confidence: float         # abs(net_score)
    indicators: Dict[str, float]
    missing_inputs: Tuple[str, ...] = ()
    timestamp: datetime = field(default_factory=datetime.now)


def classify(indicators: Dict[str, float], has_volume: bool) -> Tuple[str, float]:
    """用上涨得分与下跌得分之差（按可用权重归一）判定阶段"""
    up = down = 0.0
    total = WEIGHTS["trend"] + WEIGHTS["limit"] + WEIGHTS["breadth"] + WEIGHTS["index_vs_ma60"]
    if (v := indicators.get("close_vs_ma20")) is not None:
        if v > 0.02:
            up += WEIGHTS["trend"]
        elif v < -0.02:
            down += WEIGHTS["trend"]
    if (v := indicators.get("limit_ratio")) is not None:
        if v > 0.6:
            up += WEIGHTS["limit"]
        elif v < 0.4:
            down += WEIGHTS["limit"]
    if (v := indicators.get("up_down_ratio")) is not None:
        if v > 0.6:
            up += WEIGHTS["breadth"]
        elif v < 0.4:
            down += WEIGHTS["breadth"]
    if (v := indicators.get("close_vs_ma60")) is not None:
        if v > 0:
            up += WEIGHTS["index_vs_ma60"]
        else:
            down += WEIGHTS["index_vs_ma60"]
    if has_volume:
        total += WEIGHTS["volume"]
        if (v := indicators.get("volume_vs_ma20")) is not None:
            if v > 0.1:
                up += WEIGHTS["volume"]
            elif v < -0.1:
                down += WEIGHTS["volume"]
    net = (up - down) / total
    stage = "BULLISH" if net > STAGE_THRESHOLD else "BEARISH" if net < -STAGE_THRESHOLD else "RANGE"
    return stage, net


class MarketStageDetectorPlugin(PluginBase):
    name = "market_stage_detector"
    version = "1.0.0"

    def __init__(self):
        self._cache: Dict[pd.Timestamp, MarketStage] = {}

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> list:
        return []

    async def detect_market_stage(
        self,
        market_data: pd.DataFrame,
        as_of: datetime,
        lookback_days: int = 60,
        required: Tuple[str, ...] = REQUIRED_COLUMNS,
    ) -> MarketStage:
        if market_data is None or market_data.empty:
            raise ValueError("market_data 为空")
        if not isinstance(market_data.index, pd.DatetimeIndex):
            raise ValueError("market_data 的索引必须是 DatetimeIndex（交易日）")
        as_of = pd.Timestamp(as_of)
        if as_of not in market_data.index:
            lo, hi = market_data.index.min().date(), market_data.index.max().date()
            raise ValueError(f"时点 {as_of.date()} 不在数据范围内（{lo} 至 {hi}）")
        missing = [c for c in required if c not in market_data.columns]
        if missing:
            raise ValueError(f"缺少必需的输入列: {', '.join(missing)}")
        if lookback_days < MIN_LOOKBACK:
            raise ValueError(f"lookback_days 不能小于 {MIN_LOOKBACK}")

        has_volume = "volume" in market_data.columns
        win = market_data.loc[:as_of].sort_index().tail(max(lookback_days, MIN_LOOKBACK))
        row = win.iloc[-1]
        close = win["close"].astype(float)
        ma20, ma60 = close.rolling(20).mean().iloc[-1], close.rolling(60).mean().iloc[-1]
        limit_up, limit_down = float(row["limit_up"]), float(row["limit_down"])
        up, down = float(row["up_count"]), float(row["down_count"])
        indicators = {
            "index_close": float(row["close"]),
            "ma20": float(ma20),
            "ma60": float(ma60),
            "close_vs_ma20": float(row["close"] / ma20 - 1) if ma20 and not pd.isna(ma20) else 0.0,
            "close_vs_ma60": float(row["close"] / ma60 - 1) if ma60 and not pd.isna(ma60) else 0.0,
            "limit_up": limit_up,
            "limit_down": limit_down,
            "limit_ratio": limit_up / (limit_up + limit_down) if (limit_up + limit_down) > 0 else 0.0,
            "up_count": up,
            "down_count": down,
            "up_down_ratio": up / (up + down) if (up + down) > 0 else 0.0,
        }
        if has_volume:
            vol = win["volume"].astype(float)
            vol_ma20 = vol.rolling(20).mean().iloc[-1]
            indicators["volume_vs_ma20"] = float(vol.iloc[-1] / vol_ma20 - 1) if vol_ma20 and not pd.isna(vol_ma20) else 0.0
        stage, net = classify(indicators, has_volume)
        result = MarketStage(
            stage_name=stage, net_score=net, confidence=abs(net), indicators=indicators,
            missing_inputs=() if has_volume else ("volume",), timestamp=as_of.to_pydatetime())
        self._cache[as_of] = result
        return result


async def detect_market_stage(market_data: pd.DataFrame, as_of: datetime, **kwargs) -> MarketStage:
    """便捷函数"""
    return await MarketStageDetectorPlugin().detect_market_stage(market_data, as_of, **kwargs)
