"""涨停封板质量因子（基于 Tushare 5 分钟线 stk_mins）。

用分钟线量化「真封板 vs 假封板」，弥补日线只能看换手率的粗颗粒：
- first_seal_time：首次触及涨停价的时间（HHMM，越早越强）
- break_count：首次封板后跌破涨停价的次数（炸板次数，越少越强）
- sealed_vol_ratio：封板后成交量占全天比例（越低=抛压越小、封得越死）
- tail_vol_ratio：最后 30 分钟成交量占全天比例（越低=尾盘惜售）
- seal_score：综合封板质量分（0~100）

数据源：Tushare stk_mins（5min），按 (ts_code, date) 逐日缓存到 var/factor_cache/mins/。
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from src.factor.tushare_data import DEFAULT_CACHE_DIR, call_api

MINS_CACHE_DIR = DEFAULT_CACHE_DIR / "mins"


def _limit_up_price(close: float, ret: float, thr: float) -> float:
    """由当日收盘与涨幅反推涨停价（涨停股 close 即涨停价）。"""
    return round(close, 2)


def fetch_5min(ts_code: str, date: str) -> pd.DataFrame:
    """取单只股票单日 5 分钟线（带缓存）。date 格式 YYYYMMDD。"""
    MINS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = MINS_CACHE_DIR / f"{ts_code.replace('.', '_')}_{date}.parquet"
    if cache.exists():
        try:
            return pd.read_parquet(cache)
        except Exception:
            # 缓存损坏时回退到重新拉取，不因脏缓存中断
            pass
    d = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
    df = call_api(
        "stk_mins",
        {"ts_code": ts_code, "freq": "5min",
         "start_date": f"{d} 09:30:00", "end_date": f"{d} 15:00:00"},
        "ts_code,trade_time,open,high,low,close,vol,amount",
        retries=3,
    )
    if df is not None and not df.empty:
        df.to_parquet(cache)
    return df


def compute_seal_metrics(df: pd.DataFrame, limit_price: float) -> Dict[str, Any]:
    """由 5 分钟线计算封板质量指标。

    limit_price：涨停价（收盘价近似，保留2位）。
    """
    if df is None or df.empty:
        return {"first_seal_time": None, "break_count": None,
                "sealed_vol_ratio": None, "tail_vol_ratio": None,
                "seal_score": None, "bars": 0}
    df = df.copy()
    df["trade_time"] = pd.to_datetime(df["trade_time"])
    df = df.sort_values("trade_time").reset_index(drop=True)
    eps = 0.011  # 涨停价容差（浮点与最小变动价位）
    sealed = df["high"] >= limit_price - eps
    if not sealed.any():
        return {"first_seal_time": None, "break_count": None,
                "sealed_vol_ratio": None, "tail_vol_ratio": None,
                "seal_score": 0.0, "bars": len(df)}

    first_idx = int(sealed[sealed].index[0])
    first_time = int(df.loc[first_idx, "trade_time"].strftime("%H%M"))
    after = df.iloc[first_idx:]
    # 炸板：首次封板后，任一根 5 分钟线收盘跌破涨停价
    breaks = int((after["close"] < limit_price - eps).sum())
    total_vol = float(df["vol"].sum())
    sealed_vol_ratio = float(after["vol"].sum() / total_vol) if total_vol > 0 else 1.0
    tail = df[df["trade_time"] >= pd.Timestamp(df["trade_time"].iloc[-1].date()).replace(hour=14, minute=30)]
    tail_vol_ratio = float(tail["vol"].sum() / total_vol) if total_vol > 0 else 1.0

    # 综合分：封板时间越早越高、炸板越少越高、封板后量占比越低越高
    t_score = max(0.0, min(1.0, (1500 - first_time) / 570.0))  # 09:30=1, 15:00=0
    b_score = 1.0 / (1.0 + breaks * 0.6)
    v_score = max(0.0, min(1.0, 1.0 - sealed_vol_ratio))
    score = round(100 * (0.45 * t_score + 0.35 * b_score + 0.20 * v_score), 1)

    return {
        "first_seal_time": first_time,
        "break_count": breaks,
        "sealed_vol_ratio": round(sealed_vol_ratio, 4),
        "tail_vol_ratio": round(tail_vol_ratio, 4),
        "seal_score": score,
        "bars": len(df),
    }


def batch_seal_metrics(items: List[Dict[str, Any]], workers: int = 4) -> List[Dict[str, Any]]:
    """批量计算封板质量。items: [{'ts_code','date','close','name'}, ...]。"""
    out: List[Dict[str, Any]] = []

    def _one(item: Dict[str, Any]) -> Dict[str, Any]:
        try:
            df = fetch_5min(item["ts_code"], item["date"])
            m = compute_seal_metrics(df, float(item["close"]))
        except Exception as e:
            m = {"error": str(e)[:120], "seal_score": None}
        return {**item, **m}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_one, it) for it in items]
        for fut in as_completed(futs):
            out.append(fut.result())
    return out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="涨停封板质量（5分钟线）")
    ap.add_argument("--date", default="20261225")
    ap.add_argument("--codes", nargs="*", default=None)
    args = ap.parse_args()
    from src.strategy.gain4_pick import pick_gain4_stocks
    r = pick_gain4_stocks(as_of=args.date, top_n=30)
    items = [{"ts_code": x["ts_code"], "date": args.date,
              "close": x["close"], "code": x["code"], "name": x["name"]}
             for x in r["results"]]
    if args.codes:
        items = [x for x in items if x["code"] in args.codes]
    res = batch_seal_metrics(items, workers=4)
    res.sort(key=lambda x: -(x.get("seal_score") or 0))
    print(f"{'代码':<8}{'名称':<10}{'首封':>6}{'炸板':>5}{'封后量比':>9}{'尾盘量比':>9}{'封板分':>8}")
    for x in res:
        print(f"{x['code']:<8}{x['name']:<10}{str(x.get('first_seal_time')):>6}"
              f"{str(x.get('break_count')):>5}{str(x.get('sealed_vol_ratio')):>9}"
              f"{str(x.get('tail_vol_ratio')):>9}{str(x.get('seal_score')):>8}")
