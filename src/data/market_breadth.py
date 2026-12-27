"""全市场宽度数据：涨跌家数 / 涨跌停 / 板块领涨领跌（Tushare 全市场日线）。

纯函数 compute_breadth 可离线单测；fetch_market_breadth 负责从 Tushare 拉数，
token 缺失或上游失败时返回 available=False，不抛错、不编造。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import pandas as pd


def compute_breadth(daily: pd.DataFrame,
                    basic: Optional[pd.DataFrame] = None) -> Dict[str, Any]:
    """从全市场日线（含 pct_chg）计算宽度；basic 提供 industry 时顺带算板块领涨领跌。

    涨跌停用 9.8% 阈值近似（主板 10%），20%/30%/5% 品种会略偏，仅作参考。
    """
    if daily is None or daily.empty or "pct_chg" not in daily.columns:
        return {"available": False, "reason": "缺少 pct_chg 列"}

    pct = pd.to_numeric(daily["pct_chg"], errors="coerce")
    out: Dict[str, Any] = {
        "available": True,
        "up_count": int((pct > 0).sum()),
        "down_count": int((pct < 0).sum()),
        "flat_count": int((pct == 0).sum()),
        "limit_up_count": int((pct >= 9.8).sum()),
        "limit_down_count": int((pct <= -9.8).sum()),
    }

    if (basic is not None and not basic.empty
            and "ts_code" in basic.columns and "industry" in basic.columns):
        merged = daily.merge(basic[["ts_code", "industry"]], on="ts_code", how="left")
        merged["pct"] = pd.to_numeric(merged["pct_chg"], errors="coerce")
        g = merged.groupby("industry")["pct"].agg(["mean", "count"])
        g = g[g["count"] >= 3]  # 至少 3 只，避免单票噪声
        out["sectors_top"] = [
            {"name": str(idx), "change_pct": round(float(row["mean"]), 2)}
            for idx, row in g.sort_values("mean", ascending=False).head(5).iterrows()
        ]
        out["sectors_bottom"] = [
            {"name": str(idx), "change_pct": round(float(row["mean"]), 2)}
            for idx, row in g.sort_values("mean").head(5).iterrows()
        ]
    return out


def fetch_market_breadth(trade_date: str) -> Dict[str, Any]:
    """从 Tushare 拉全市场日线并计算宽度。trade_date 格式 YYYYMMDD。"""
    try:
        from src.factor.tushare_data import call_api, stock_basic
        daily = call_api("daily", {"trade_date": trade_date}, "ts_code,trade_date,pct_chg")
        if daily is None or daily.empty:
            return {"available": False, "reason": f"Tushare daily 无 {trade_date} 数据"}
        basic = None
        try:
            basic = stock_basic()
        except Exception:
            basic = None
        result = compute_breadth(daily, basic)
        result["trade_date"] = trade_date
        return result
    except Exception as e:
        return {"available": False, "reason": str(e)[:100]}
