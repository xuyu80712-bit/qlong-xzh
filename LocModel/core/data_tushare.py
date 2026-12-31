# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 交易日历缓存与主数据（本地只读）。

主数据 = Tushare 日线（Lazy 拉取并缓存到 data/cache/），只需盘后一次。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from config import CACHE_DIR, TRADING_CALENDAR
from data import is_trade_day, next_trade_day, prev_trade_day, ts_limit, ts_query


# ---------------------------------------------------------------- 交易日历
def load_calendar() -> dict:
    try:
        return json.loads(TRADING_CALENDAR.read_text(encoding="utf-8"))
    except Exception:
        return {}


def trade_days_between(start: str, end: str) -> List[str]:
    cal = load_calendar()
    out = []
    for y, m in cal.items():
        for d, v in m.items():
            if str(v) == "1" and start <= d <= end:
                out.append(d)
    return sorted(out)


def prev_n_trade_days(date8: str, n: int) -> List[str]:
    """date8 之前的 n 个交易日（不含 date8）。"""
    out = []
    d = date8
    for _ in range(n):
        d = prev_trade_day(d)
        out.append(d)
    return out


# ---------------------------------------------------------------- Tushare 日线缓存
def _cache_file(name: str) -> Path:
    return CACHE_DIR / name


def fetch_daily_cached(trade_date: str, max_age_hours: float = 12.0) -> pd.DataFrame:
    """某交易日全市场日线（Tushare daily），本地缓存。"""
    fp = _cache_file(f"daily_{trade_date}.json")
    if fp.exists():
        age = (time.time() - fp.stat().st_mtime) / 3600
        if age <= max_age_hours:
            try:
                return pd.read_json(fp, dtype={"ts_code": str})
            except Exception:
                pass
    rows = ts_query("daily", {"trade_date": trade_date})
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    if not df.empty:
        df.to_json(fp, orient="records", force_ascii=False)
    return df


def fetch_limit_cached(trade_date: str) -> Dict[str, float]:
    fp = _cache_file(f"limit_{trade_date}.json")
    if fp.exists():
        try:
            return json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        rows = ts_limit(trade_date)
    except Exception:
        rows = []
    out = {str(r["ts_code"])[:6]: float(r.get("up_limit") or 0) for r in rows}
    fp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


# ---------------------------------------------------------------- 个股 K 线
def build_kline(code: str, end_date: str, window: int = 30) -> pd.DataFrame:
    """单只个股近 window 个交易日的日线（按日期升序）。用 Tushare daily 批量窗口缓存。"""
    code = code.split(".")[0].zfill(6)
    # 读缓存窗口
    frames = []
    d = end_date
    for _ in range(window):
        fail = 0
        fp = _cache_file(f"daily_{d}.json")
        if fp.exists():
            df = pd.read_json(fp, dtype={"ts_code": str})
            sub = df[df["ts_code"].str.startswith(code)]
            if not sub.empty:
                frames.append(sub)
        d = prev_trade_day(d)
    if not frames:
        return pd.DataFrame()
    k = pd.concat(frames).sort_values("trade_date")
    return k


def build_window(end_date: str, window: int = 30) -> pd.DataFrame:
    """全市场近 window 交易日的日线（用于尾盘均线/趋势）。一次拉取全市场更省。
    注意：end_date 当日也包含在内（窗口为 end_date 往前 window 个交易日）。"""
    days = []
    d = end_date
    for _ in range(window):
        days.append(d)
        d = prev_trade_day(d)
    days = sorted(days)
    frames = []
    for dd in days:
        fp = _cache_file(f"daily_{dd}.json")
        if fp.exists():
            try:
                df = pd.read_json(fp, dtype={"ts_code": str})
                df["ts_code"] = df["ts_code"].astype(str)
                frames.append(df)
                continue
            except Exception:
                pass
        try:
            rows = ts_query("daily", {"trade_date": dd})
        except Exception:
            rows = []
        if rows:
            df = pd.DataFrame(rows)
            df.to_json(fp, orient="records", force_ascii=False)
            df["ts_code"] = df["ts_code"].astype(str)
            frames.append(df)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames).sort_values(["ts_code", "trade_date"])
