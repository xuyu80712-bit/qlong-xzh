# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 规则参数 v1.1（经 2026-12-28~30 本地回测校准）。"""
from __future__ import annotations

from typing import Any, Dict

RULES_V1_1: Dict[str, Any] = {
    "version": "v1.1-20261231",
    "price_min": 4.0,
    "price_max": 15.0,
    "top_n": 3,
    "min_main_board": ["600", "601", "603", "605", "000", "001", "002", "003"],
    "exclude_prefix": ["300", "301", "688", "689", "920", "43", "83", "87"],
    "exclude_name_keywords": ["ST", "退"],
    "exclude_industries": ["银行", "证券", "保险", "多元金融"],
    "morning": {
        "min_streak": 1,
        "max_streak": 2,
        "gap_pct_range": [-1.0, 8.5],
        "min_amount": 30000000,
        "max_turnover": 25.0,
        "min_turnover": 1.0,
        "score_weights": {"gap": 30, "volume": 25, "streak": 15, "mainline": 20, "hot": 10},
    },
    "tail": {
        "max_streak": 4,
        "min_change_pct": -6.0,
        "max_change_pct": 5.0,
        "min_amount": 30000000,
        "max_turnover": 25.0,
        "min_turnover": 1.2,
        "score_weights": {"trend": 30, "volume_price": 20, "limit_strength": 25, "mainline": 15, "hot": 10},
    },
    "verify": {"hit_pct": 3.0, "partial_pct": 0.0},
    "temperature": {
        "hot": {"gap_lo": -1.0, "gap_hi": 9.5, "max_picks": 3},
        "normal": {"gap_lo": -1.0, "gap_hi": 8.5, "max_picks": 3},
        "cold": {"gap_lo": 0.0, "gap_hi": 5.0, "max_picks": 2},
        "freeze": {"gap_lo": 0.0, "gap_hi": 3.0, "max_picks": 0},
    },
}
