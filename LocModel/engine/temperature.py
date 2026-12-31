# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 市场情绪温度。

以“今日全市场涨停家数 + 涨跌家数比”衡量短线赚钱效应，用于：
  1) 早盘/尾盘候选区间自适应
  2) 出票闸门：冷市只出 1~2 只并标注低仓位；极冷只观察

输入全部来自本地缓存（Tushare daily）与东财涨停池：
  - up_ratio  = 上涨家数 / (上涨+下跌)   （全市场）
  - limit_n   = 当日涨停家数（东财涨停池）
  - prev_limit_n / 封住率：昨日涨停今日仍涨停的比例（连板延续性）

输出 level: hot / normal / cold / freeze
"""
from __future__ import annotations

from typing import Any, Dict

from core.data_tushare import fetch_daily_cached


def market_breadth(trade_date: str) -> Dict[str, Any]:
    """全市场涨跌家数比（本地日线缓存）。"""
    try:
        df = fetch_daily_cached(trade_date)
    except Exception:
        df = None
    if df is None or getattr(df, "empty", True) or "pct_chg" not in df:
        return {"up_ratio": None, "median_pct": None}
    up = int((df["pct_chg"] > 0).sum())
    down = int((df["pct_chg"] < 0).sum())
    total = up + down
    return {"up_ratio": round(up / total, 3) if total else None,
            "median_pct": round(float(df["pct_chg"].median()), 2),
            "up": up, "down": down}


def market_temperature(trade_date: str, limit_today: int | None = None,
                       survive_rate: float | None = None) -> Dict[str, Any]:
    """市场温度：breadth 0.5 + 涨停家数 0.3 + 昨涨停封住率 0.2（0~1）。"""
    b = market_breadth(trade_date)
    up_ratio = b.get("up_ratio")
    parts = {}
    score = 0.0
    if up_ratio is not None:
        parts["breadth"] = round(up_ratio, 3)
        score += up_ratio * 0.5
    if limit_today is not None:
        parts["limit_today"] = int(limit_today)
        # 涨停家数 30~100 视为正常，>100 热，<30 冷
        s = min(max((limit_today - 20) / 80.0, 0.0), 1.0)
        parts["limit_score"] = round(s, 2)
        score += s * 0.3
    if survive_rate is not None:
        parts["survive_rate"] = round(survive_rate, 3)
        score += min(max(survive_rate, 0.0), 1.0) * 0.2
    if up_ratio is None and limit_today is None and survive_rate is None:
        level = "unknown"
    elif score >= 0.62:
        level = "hot"
    elif score >= 0.42:
        level = "normal"
    elif score >= 0.28:
        level = "cold"
    else:
        level = "freeze"
    return {"score": round(score, 3), "level": level,
            "label": {"hot": "热", "normal": "温", "cold": "冷", "freeze": "冰点", "unknown": "未知"}.get(level, level),
            **parts, **b}


def position_policy(temp: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    """按温度给出当日出票数量上限与仓位建议（不改阈值本身）。"""
    level = (temp or {}).get("level", "normal")
    top_n = int(rules.get("top_n", 3))
    if level == "hot":
        return {"max_picks": top_n, "position": "正常仓位（单票 ≤10%）",
                "note": "市场情绪热，按规则出满 3 只"}
    if level == "normal":
        return {"max_picks": top_n, "position": "半仓（单票 ≤5%）",
                "note": "市场情绪温，正常出票但仓位减半"}
    if level == "cold":
        return {"max_picks": min(top_n, 2), "position": "轻仓（单票 ≤3%）",
                "note": "市场情绪冷，最多 2 只、仓位减半"}
    if level == "freeze":
        return {"max_picks": 0, "position": "空仓观察",
                "note": "市场冰点，不出票（0 只），只观察"}
    return {"max_picks": top_n, "position": "常规",
            "note": "温度未知（数据缺失），按规则出票并标注"}
