# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 规则配置（JSON 可调，带版本）。

所有阈值集中在此文件，改参数无需改代码。每条规则对应当前版本 v1.0。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

RULES_PATH = Path(__file__).resolve().parent / "rules.json"

DEFAULT_RULES: Dict[str, Any] = {
    "version": "v1.0",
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
        "gap_pct_range": [-2.0, 8.5],
        "min_amount": 30000000,
        "max_turnover": 25.0,
        "min_turnover": 1.0,
        "score_weights": {
            "gap": 30,
            "volume": 25,
            "streak": 15,
            "mainline": 20,
            "hot": 10,
        },
    },
    "tail": {
        "max_streak": 4,
        "min_change_pct": -6.0,
        "max_change_pct": 5.0,
        "min_amount": 30000000,
        "max_turnover": 22.0,
        "min_turnover": 1.2,
        "score_weights": {
            "trend": 30,
            "volume_price": 20,
            "limit_strength": 25,
            "mainline": 15,
            "hot": 10,
        },
    },
    "hot_rank_weight": 0.0,
    "verify": {
        "hit_pct": 3.0,
        "partial_pct": 0.0,
    },
}


def load_rules() -> Dict[str, Any]:
    if not RULES_PATH.exists():
        RULES_PATH.write_text(json.dumps(DEFAULT_RULES, ensure_ascii=False, indent=2), encoding="utf-8")
        return DEFAULT_RULES
    try:
        d = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        merged = json.loads(json.dumps(DEFAULT_RULES))
        _deep_merge(merged, d)
        return merged
    except Exception:
        return DEFAULT_RULES


def _deep_merge(base: dict, over: dict) -> none_type:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v


def save_rules(rules: Dict[str, Any]) -> None:
    RULES_PATH.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
