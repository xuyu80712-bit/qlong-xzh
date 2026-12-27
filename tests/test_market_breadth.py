"""全市场宽度单测：compute_breadth 纯函数。"""
from __future__ import annotations

import pandas as pd

from src.data.market_breadth import compute_breadth


def test_compute_breadth_counts():
    daily = pd.DataFrame({
        "ts_code": [f"{i:06d}" for i in range(10)],
        "pct_chg": [10.0, 5.0, -9.9, 1.0, 0.0, -1.0, -2.0, 0.5, -0.5, 3.0],
    })
    r = compute_breadth(daily)
    assert r["available"] is True
    assert r["up_count"] == 5        # 10,5,1,0.5,3
    assert r["down_count"] == 4      # -9.9,-1,-2,-0.5
    assert r["flat_count"] == 1      # 0.0
    assert r["limit_up_count"] == 1  # 10.0
    assert r["limit_down_count"] == 1  # -9.9


def test_compute_breadth_with_industry_sectors():
    daily = pd.DataFrame({
        "ts_code": ["000001", "000002", "000003", "600001", "600002", "600003"],
        "pct_chg": [5.0, 4.0, 3.0, -3.0, -4.0, -5.0],
    })
    basic = pd.DataFrame({
        "ts_code": ["000001", "000002", "000003", "600001", "600002", "600003"],
        "industry": ["白酒", "白酒", "白酒", "银行", "银行", "银行"],
    })
    r = compute_breadth(daily, basic)
    assert r["sectors_top"][0]["name"] == "白酒"
    assert r["sectors_top"][0]["change_pct"] == 4.0
    assert r["sectors_bottom"][0]["name"] == "银行"


def test_compute_breadth_empty_or_missing_col():
    assert compute_breadth(pd.DataFrame())["available"] is False
    assert compute_breadth(pd.DataFrame({"ts_code": ["a"]}))["available"] is False
