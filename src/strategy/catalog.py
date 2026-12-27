"""选股策略目录：9 大类策略（源自益盟操盘手策略库），供选股器与工具目录发现。

数据在 config/strategy_catalog.json；本模块只做加载与轻量查询，不依赖行情源。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

_CATALOG_PATH = Path(__file__).resolve().parents[2] / "config" / "strategy_catalog.json"


def load_catalog(path: Optional[str] = None) -> Dict[str, Any]:
    """读取策略目录 JSON，返回 {name, description, categories:[...]}。"""
    p = Path(path) if path else _CATALOG_PATH
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def list_categories(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """返回策略大类列表，每条含 id/name/description/sub_strategies/mapping。"""
    return load_catalog(path).get("categories", [])


def category_names(path: Optional[str] = None) -> List[str]:
    return [c["name"] for c in list_categories(path)]


def flatten(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """把 9 大类 + 子策略拍平成一张策略表，便于检索与展示。"""
    rows: List[Dict[str, Any]] = []
    for cat in list_categories(path):
        for sub in cat.get("sub_strategies", []):
            rows.append({
                "category": cat["name"],
                "category_id": cat["id"],
                "name": sub.get("name"),
                "desc": sub.get("desc"),
                "module": cat.get("mapping", {}).get("module"),
                "endpoint": cat.get("mapping", {}).get("endpoint"),
                "status": cat.get("mapping", {}).get("status"),
            })
    return rows
