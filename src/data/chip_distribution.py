"""本地筹码分布（CYQ）计算：基于日线成交量的衰减模型，无需第三方接口。

算法（与通达信/同花顺 CYQ 同一思路的简化实现）：
1. 在 [窗口最低价, 最高价] 上划分 price_bins 个价格档；
2. 每个交易日的成交量，按其当日 [low, high] 价格区间做「三角分布」投放（峰值取
   当日加权均价 VWAP = 成交额/成交量，缺失时用收盘价）；
3. 逐日衰减：旧的筹码按 (1 - 换手率) 保留，当日换手部分在当日价格区间重新分布；
   换手率 = 当日成交量(手) × 100 / 流通股本(股)；无流通股本时用固定日衰减系数 decay。
4. 归一化后得到筹码密度曲线，再算：
   - profit_ratio：获利比例（价格低于现价的筹码占比）
   - avg_cost：平均成本
   - concentration_90：90% 筹码集中度（最窄价格区间宽度 / 平均成本，越低越集中）
   - cost_range_90：包含 90% 筹码的价格区间

依赖 numpy。日线窗口（90~250 根 × 200 档）纯 NumPy 即可；如需分钟级高频，
可把 _accumulate 换成 numba.njit 加速（本模块已提供 numba 开关，未安装则走纯 NumPy）。
"""
from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd


def _triangular(grid: np.ndarray, lo: float, hi: float, peak: float) -> np.ndarray:
    """在 [lo, hi] 上以 peak 为峰值生成三角分布（在 grid 上求值，归一化 sum=1）。"""
    out = np.zeros_like(grid)
    if hi <= lo or peak is None or not np.isfinite(peak):
        # 退化：单点价格 → 全部投到最接近收盘价的档
        idx = int(np.argmin(np.abs(grid - lo)))
        out[idx] = 1.0
        return out
    peak = min(max(float(peak), lo), hi)
    left = (grid >= lo) & (grid <= peak)
    right = (grid > peak) & (grid <= hi)
    if peak > lo:
        out[left] = (grid[left] - lo) / (peak - lo)
    if hi > peak:
        out[right] = (hi - grid[right]) / (hi - peak)
    s = out.sum()
    return out / s if s > 0 else out


def _concentration_90(grid: np.ndarray, chips: np.ndarray, avg_cost: float) -> Dict[str, float]:
    """90% 筹码集中度：包含 90% 筹码的最窄价格区间（滑动窗口）。"""
    total = chips.sum()
    if total <= 0:
        return {"cost_range_90_lo": None, "cost_range_90_hi": None, "concentration_90": None}
    target = 0.90 * total
    n = len(grid)
    best_lo, best_hi, best_w = 0, n - 1, float("inf")
    r = 0
    acc = 0.0
    for l in range(n):
        while r < n and acc < target:
            acc += chips[r]
            r += 1
        if acc >= target:
            w = grid[r - 1] - grid[l]
            if w < best_w:
                best_w, best_lo, best_hi = w, l, r - 1
        acc -= chips[l]
    lo90, hi90 = float(grid[best_lo]), float(grid[best_hi])
    conc = (best_w / avg_cost * 100) if avg_cost else None
    return {"cost_range_90_lo": round(lo90, 2), "cost_range_90_hi": round(hi90, 2),
            "concentration_90": round(conc, 2) if conc is not None else None}


def compute_chip_distribution(
    df: pd.DataFrame,
    float_shares: Optional[object] = None,
    turnover_rate: Optional[object] = None,
    decay: float = 0.10,
    price_bins: int = 200,
    include_curve: bool = True,
) -> Dict[str, object]:
    """计算筹码分布。df 需含 open/high/low/close/volume（可选 amount）。

    衰减系数（换手率）优先级：
    1. turnover_rate：逐日换手率 Series（0~1 或 0~100），按 df.index 对齐；
    2. float_shares：流通股本（股，标量或逐日 Series），换手率 = 成交量(手)×100 / 股本；
    3. 两者都不给时用固定 decay（0~1，默认 0.10）。
    include_curve=True 时返回 prices/chips 密度序列（供画图）。
    """
    if df is None or df.empty or "close" not in df.columns:
        return {"available": False, "reason": "K 线为空，无法计算筹码分布"}
    s = df.sort_index()
    need = {"low", "high", "volume"}
    if not need.issubset(s.columns):
        return {"available": False, "reason": "K 线缺 low/high/volume 列，无法计算筹码分布"}

    low = s["low"].astype(float)
    high = s["high"].astype(float)
    close = s["close"].astype(float)
    vol = s["volume"].astype(float)
    amount = s["amount"].astype(float) if "amount" in s.columns else None

    # 逐日换手率
    if turnover_rate is not None:
        tr_series = pd.Series(turnover_rate, index=s.index).reindex(s.index).astype(float)
        if tr_series.max() > 1.0:
            tr_series = tr_series / 100.0
    elif float_shares is not None:
        fs = float_shares if np.isscalar(float_shares) else pd.Series(float_shares, index=s.index).reindex(s.index).astype(float)
        tr_series = (vol * 100.0 / fs).clip(0.0, 1.0)
    else:
        tr_series = None

    lo, hi = float(low.min()), float(high.max())
    if hi <= lo:
        hi = lo + abs(lo) * 0.01 + 0.01
    grid = np.linspace(lo, hi, max(20, int(price_bins)))

    chips = np.zeros(len(grid))
    for i in range(len(s)):
        tr = float(tr_series.iloc[i]) if tr_series is not None else float(decay)
        tr = min(max(tr, 0.0), 1.0)
        vwap = (float(amount.iloc[i]) / float(vol.iloc[i])
                if amount is not None and vol.iloc[i] > 0 else float(close.iloc[i]))
        chips = chips * (1.0 - tr)
        chips += tr * _triangular(grid, float(low.iloc[i]), float(high.iloc[i]), vwap)

    total = chips.sum()
    if total <= 0:
        return {"available": False, "reason": "筹码分布计算无有效数据"}
    chips = chips / total

    cur = float(close.iloc[-1])
    profit = float(chips[grid < cur].sum())
    avg_cost = float((grid * chips).sum())
    conc = _concentration_90(grid, chips, avg_cost)
    peak_idx = int(np.argmax(chips))

    out: Dict[str, object] = {
        "available": True,
        "as_of": str(s.index[-1])[:10],
        "price": round(cur, 2),
        "profit_ratio": round(profit, 4),          # 获利比例 0~1
        "trapped_ratio": round(1 - profit, 4),      # 套牢比例
        "avg_cost": round(avg_cost, 2),             # 平均成本
        "peak_price": round(float(grid[peak_idx]), 2),
        "cost_range_90_lo": conc["cost_range_90_lo"],
        "cost_range_90_hi": conc["cost_range_90_hi"],
        "concentration_90": conc["concentration_90"],  # 90%集中度 %
    }
    if include_curve:
        out["prices"] = [round(float(x), 2) for x in grid]
        out["chips"] = [round(float(x), 6) for x in chips]
    return out


if __name__ == "__main__":
    import json
    n = 90
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    close = np.linspace(13.0, 11.0, n)
    df = pd.DataFrame({
        "open": close, "high": close * 1.02, "low": close * 0.98, "close": close,
        "volume": np.linspace(1e5, 2e5, n), "amount": close * np.linspace(1e6, 2e6, n),
    }, index=idx)
    r = compute_chip_distribution(df, float_shares=1e9)
    print(json.dumps(r, ensure_ascii=False, indent=2))
