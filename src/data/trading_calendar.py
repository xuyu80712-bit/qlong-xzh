"""交易日历（交易所口径）。

数据源：Tushare trade_cal（上交所），按自然年整年拉取一次并缓存到 var/trading_calendar.json。
日历不可用时各函数返回 None / 空表，由调用方决定兜底（调度器以行情日期做二次校验）。
"""
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "var" / "trading_calendar.json"


def _day_key(day: Optional[str]) -> str:
    return day or datetime.now().strftime("%Y%m%d")


def _load_cache() -> Dict[str, Dict[str, int]]:
    if not CACHE.exists():
        return {}
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _fetch_year(year: int) -> Dict[str, int]:
    from src.factor.tushare_data import call_api

    df = call_api("trade_cal", {"start_date": f"{year}0101", "end_date": f"{year}1231"},
                  "exchange,cal_date,is_open", retries=1)
    if df is None or df.empty:
        return {}
    return {str(d): int(o) for d, o in zip(df["cal_date"], df["is_open"])}


def calendar_days(year: int, allow_fetch: bool = True) -> Dict[str, int]:
    """该自然年的 {YYYYMMDD: 1 开市 / 0 休市}；取不到返回空表。"""
    cache = _load_cache()
    year_key = str(year)
    if year_key not in cache:
        if not allow_fetch:
            return {}
        days = _fetch_year(year)
        if not days:
            return {}
        cache[year_key] = days
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(cache), encoding="utf-8")
    return cache[year_key]


def is_trading_day(day: Optional[str] = None) -> Optional[bool]:
    """day 为 YYYYMMDD，默认今天；日历不可用返回 None。"""
    key = _day_key(day)
    flag = calendar_days(int(key[:4])).get(key)
    return None if flag is None else bool(flag)


def prev_trading_day(day: Optional[str] = None) -> Optional[str]:
    """day 之前最近一个交易日（YYYYMMDD）；日历不可用返回 None。"""
    key = _day_key(day)
    year = int(key[:4])
    days = calendar_days(year)
    if key[4:] <= "0110":  # 年初：上一交易日可能落在上一年
        days = {**calendar_days(year - 1), **days}
    earlier = sorted(d for d, is_open in days.items() if is_open and d < key)
    return earlier[-1] if earlier else None
