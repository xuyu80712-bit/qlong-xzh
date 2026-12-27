"""Tushare 日线面板取数与本地断点缓存。

数据源与已连接的 Tushare MCP 同源（http://api.tushare.pro），
令牌从 var/settings.json 的 tushare_token 读取，不写入代码或日志。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

API_URL = "https://api.tushare.pro"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR = PROJECT_ROOT / "var" / "factor_cache"
MAX_CALLS_PER_MIN = 170  # Tushare 接口常见上限 200 次/分钟，留余量


class _RateLimiter:
    """按接口名做滑动窗口限速，避免多线程并发触发 40203。"""

    def __init__(self, max_per_min: int = MAX_CALLS_PER_MIN):
        self.max_per_min = max_per_min
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def acquire(self, key: str) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                hits = self._hits[key]
                while hits and now - hits[0] > 60.0:
                    hits.popleft()
                if len(hits) < self.max_per_min:
                    hits.append(now)
                    return
                wait = 60.0 - (now - hits[0]) + 0.2
            time.sleep(wait)


_LIMITER = _RateLimiter()


def _write_cache(path: Path, df: pd.DataFrame) -> None:
    """原子写 parquet 缓存（tmp + os.replace），避免脏读与半写文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp)
    os.replace(tmp, path)


def _read_cache(path: Path) -> pd.DataFrame:
    """读 parquet 缓存；文件不存在或损坏时返回空 DataFrame。"""
    try:
        return pd.read_parquet(path)
    except (OSError, ValueError):
        return pd.DataFrame()


def _token() -> str:
    settings = PROJECT_ROOT / "var" / "settings.json"
    with settings.open(encoding="utf-8") as fh:
        token = json.load(fh).get("tushare_token", "")
    if not token:
        raise ValueError("var/settings.json 缺少 tushare_token")
    return token


def call_api(api_name: str, params: dict, fields: str = "", retries: int = 8) -> pd.DataFrame:
    """调用 Tushare HTTP API，按接口限速并对 40203 限频做长退避重试。"""
    payload = json.dumps(
        {"api_name": api_name, "token": _token(), "params": params, "fields": fields}
    ).encode("utf-8")
    last_err = None
    for attempt in range(retries):
        _LIMITER.acquire(api_name)
        try:
            req = urllib.request.Request(
                API_URL, data=payload, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=40) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            code = body.get("code")
            if code != 0:
                raise RuntimeError(f"{api_name} 返回错误 code={code} msg={body.get('msg')}")
            data = body.get("data") or {}
            cols = data.get("fields", [])
            items = data.get("items", [])
            return pd.DataFrame(items, columns=cols)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            last_err = exc
            msg = str(exc)
            if "40203" in msg or "频率超限" in msg:
                time.sleep(62)
            elif "每分钟" in msg or "频次" in msg or "limit" in msg.lower() or isinstance(
                exc, (urllib.error.URLError, TimeoutError, json.JSONDecodeError)
            ):
                time.sleep(min(2 ** attempt, 12))
            else:
                raise
    raise RuntimeError(f"{api_name} 重试 {retries} 次仍失败: {last_err}")


def trade_dates(start: str, end: str, cache_dir: Path = DEFAULT_CACHE_DIR) -> list[str]:
    """交易日列表（YYYYMMDD）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / "trade_dates.json"
    if cache.exists():
        dates = json.loads(cache.read_text(encoding="utf-8"))
        covered = [d for d in dates if start <= d <= end]
        if covered and covered[0] == start and covered[-1] == end:
            return covered
    raw = call_api(
        "trade_cal",
        {"exchange": "SSE", "start_date": start, "end_date": end, "is_open": "1"},
        "exchange,cal_date,is_open",
    )
    dates = sorted(raw["cal_date"].astype(str).tolist())
    cache.write_text(json.dumps(dates), encoding="utf-8")
    return dates


def stock_basic(cache_dir: Path = DEFAULT_CACHE_DIR) -> pd.DataFrame:
    """上市股票基础信息（含上市日期、名称、行业）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / "stock_basic.parquet"
    if cache.exists():
        return _read_cache(cache)
    df = call_api(
        "stock_basic",
        {},  # 不按 list_status 过滤，纳入已退市/暂停上市，避免幸存者偏差
        "ts_code,symbol,name,area,industry,market,list_date,delist_date",
    )
    _write_cache(cache, df)
    return df


def index_daily(ts_code: str, start: str, end: str, cache_dir: Path = DEFAULT_CACHE_DIR) -> pd.DataFrame:
    """指数日线（默认 000300.SH 沪深300）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / f"index_{ts_code}_{start}_{end}.parquet"
    if cache.exists():
        return _read_cache(cache)
    df = call_api(
        "index_daily",
        {"ts_code": ts_code, "start_date": start, "end_date": end},
        "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
    )
    _write_cache(cache, df)
    return df


def _fetch_one_day(date: str, cache_dir: Path) -> pd.DataFrame:
    """单日全市场行情 + 复权因子 + 市值，逐日缓存支持断点续跑。"""
    raw_dir = cache_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    cache = raw_dir / f"{date}.parquet"
    if cache.exists():
        return _read_cache(cache)

    daily = call_api(
        "daily",
        {"trade_date": date},
        "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
    )
    if daily.empty:
        return pd.DataFrame()
    adj = call_api("adj_factor", {"trade_date": date}, "ts_code,trade_date,adj_factor")
    basic = call_api(
        "daily_basic",
        {"trade_date": date},
        "ts_code,trade_date,close,turnover_rate,pe_ttm,pb,total_mv,circ_mv",
    )
    df = daily.merge(adj, on=["ts_code", "trade_date"], how="left")
    df = df.merge(
        basic.drop(columns=["close"], errors="ignore"),
        on=["ts_code", "trade_date"],
        how="left",
    )
    for col in (
        "open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount",
        "adj_factor", "turnover_rate", "pe_ttm", "pb", "total_mv", "circ_mv",
    ):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float32")
    _write_cache(cache, df)
    return df


def build_panel(
    start: str,
    end: str,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    workers: int = 6,
    verbose: bool = True,
) -> pd.DataFrame:
    """并发拉取并拼接日线面板，返回按 (trade_date, ts_code) 排序的 DataFrame。"""
    dates = trade_dates(start, end, cache_dir)
    frames = []
    done = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_fetch_one_day, d, cache_dir): d for d in dates}
        for fut in as_completed(futures):
            d = futures[fut]
            try:
                part = fut.result()
                if not part.empty:
                    frames.append(part)
            except Exception as exc:
                raise RuntimeError(f"取数失败 {d}: {exc}") from exc
            done += 1
            if verbose and done % 100 == 0:
                print(f"  取数进度 {done}/{len(dates)}，耗时 {time.time() - t0:.1f}s", flush=True)
    panel = pd.concat(frames, ignore_index=True)
    panel["trade_date"] = panel["trade_date"].astype(str)
    panel = panel.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    if verbose:
        print(f"  面板完成：{len(panel):,} 行，{panel['ts_code'].nunique()} 只股票，耗时 {time.time() - t0:.1f}s", flush=True)
    return panel
