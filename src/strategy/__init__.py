"""三步首板擒龙策略：主线识别 + 四维打分 + 风控出票

用法：
    python -m src.strategy
或：
    from src.strategy import run_strategy
    result = run_strategy()   # {'mainlines': [...], 'picks': [...], 'count': N}
"""
import json
import os
from typing import Any, Dict, Optional

from src.data.tdx_client import TDXClient
from src.strategy.mainline import identify_mainlines
from src.strategy.scoring import score_and_pick

DEFAULT_CONFIG: Dict[str, Any] = {
    "mainline": {
        "screener_keywords": ["涨停", "首板", "连板"],
        "limit_up_min": 2,
        "top_sectors": 5,
        "limit_up_weight": 0.6,
        "policy_weight": 0.4,
        "policy_keywords": {
            "机器人": ["机器人", "人形机器人"],
            "新能源": ["光伏", "储能", "锂电"],
            "人工智能": ["AI", "算力", "芯片"],
        },
    },
    "scoring": {
        "weights": {"mainline": 0.4, "technical": 0.25, "funds": 0.25, "safety": 0.1},
        "price_min": 5.0,
        "price_max": 25.0,
        "pe_max": 80.0,
    },
    "risk": {
        "technical_min": 0.0,
        "funds_min": 0.0,
        "breadth_min": 60,
        "exclude_yizi": True,
        "only_first_board": False,
        "turnover_min": 0.03,
        "turnover_max": 0.30,
        "seal_ratio_min": 0.0,
        "float_mcap_min": 10_000_000_000,
        "float_mcap_max": None,
    },
    "timing": {
        "index_ma": 10,
        "breadth_ma": 0,
    },
    "output": {"top_n": 20, "dir": "var/strategy"},
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> None:
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v


def load_config(path: str = "config/strategy.json") -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            _deep_merge(cfg, json.load(f))
    return cfg


def run_strategy(config_path: str = "config/strategy.json", client: Optional[TDXClient] = None) -> Dict[str, Any]:
    cfg = load_config(config_path)
    client = client or TDXClient()

    mainlines, stocks = identify_mainlines(client, cfg)
    picks = score_and_pick(mainlines, stocks, cfg, client)

    out_dir = cfg["output"]["dir"]
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "theme_pool.json"), "w", encoding="utf-8") as f:
        json.dump([{"sector": s, "strength": st} for s, st in mainlines], f, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "picks.json"), "w", encoding="utf-8") as f:
        json.dump(picks, f, ensure_ascii=False, indent=2)

    return {"mainlines": [{"sector": s, "strength": st} for s, st in mainlines],
            "picks": picks, "count": len(picks)}
