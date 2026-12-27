"""三步首板擒龙 参数优化脚本（TSP 本地数据，不联网行业）
用法：python src/optimize_strategy.py [--mode factor|grid]
"""
import argparse
import itertools
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd

from src.data.tsp_local import TSPLocalDataSource
from src.strategy.backtest import detect_limit_up, load_industry_map, round_trip_return, _turnover_score

TRAIN = ("2025-12-22", "2026-06-30")
TEST = ("2026-07-01", "2026-12-23")

BASE = {
    "only_first_board": False,
    "turnover_min": 0.0,
    "turnover_max": 1.0,
    "float_mcap_min": 0.0,
    "float_mcap_max": None,
    "exclude_yizi": True,
    "price_min": 5.0,
    "price_max": 25.0,
    "hold_days": 1,
    "top_per_day": 5,
}
WEIGHTS = {"mainline": 0.4, "technical": 0.25, "funds": 0.25, "safety": 0.1}
COST = 0.001
SLIPPAGE = 0.0
STAMP_TAX = 0.0005


def tech_score(streak):
    """技术维度：连板趋势加分，高位（>=4板）折价防追高"""
    if streak == 1:
        return 0.6
    if streak == 2:
        return 0.8
    if streak == 3:
        return 1.0
    return 0.7


def build(tsp):
    inst = tsp.get_instruments()
    inst["code"] = inst["code"].astype(str)

    pool = tsp.get_pool_kline(inst["symbol"].tolist(), "2025-12-22", "2026-12-23")
    pool["date"] = pool["date"].astype("datetime64[ns]")
    pool = pool.sort_values(["symbol", "date"])

    lu = detect_limit_up(pool)
    lu["code"] = lu["symbol"].str.split(".").str[0]
    industry = load_industry_map(lu["code"].unique().tolist(), allow_fetch=False)
    lu["sector"] = lu["code"].map(lambda c: industry.get(c, "未分类"))
    fs = tsp.float_shares_for(lu)   # 优先历史流通股本，缺失回退当前股本
    lu["turnover"] = lu["volume"] * 100.0 / fs
    lu["seal_ratio"] = lu["close"] / lu["limit_price"].replace(0, float("nan"))
    lu["float_mcap"] = lu["close"] * fs
    lu["is_yizi"] = ((lu["open"] == lu["high"]) & (lu["high"] == lu["low"])
                     & (lu["low"] == lu["close"]))

    by_symbol = {s: g.sort_values("date").reset_index(drop=True)
                 for s, g in pool.groupby("symbol", sort=False)}
    return lu, by_symbol


def run(lu, by_symbol, p, start, end):
    d = lu[(lu["date"] >= pd.Timestamp(start)) & (lu["date"] <= pd.Timestamp(end))].copy()
    if p["exclude_yizi"]:
        d = d[~d["is_yizi"]]
    if p["only_first_board"]:
        d = d[d["kind"] == "首板"]
    d = d[(d["turnover"] >= p["turnover_min"]) & (d["turnover"] <= p["turnover_max"])]
    d = d[d["float_mcap"] >= p["float_mcap_min"]]
    if p["float_mcap_max"]:
        d = d[d["float_mcap"] <= p["float_mcap_max"]]
    d = d[(d["close"] >= p["price_min"]) & (d["close"] <= p["price_max"])]

    trades = []
    for T, day in d.groupby("date"):
        sector_count = day["sector"].value_counts()
        rows = []
        for _, r in day.iterrows():
            tech = tech_score(int(r["streak"]))
            main = min(1.0, int(sector_count.get(r["sector"], 0)) / 10.0)
            funds = _turnover_score(float(r["turnover"]), p["turnover_min"], p["turnover_max"])
            score = (WEIGHTS["mainline"] * main + WEIGHTS["technical"] * tech
                     + WEIGHTS["funds"] * funds + WEIGHTS["safety"] * 1.0)
            rows.append((r["symbol"], r["code"], r["sector"], score, tech))
        rows.sort(key=lambda x: (-x[3], -x[4]))
        for sym, code, sector, score, tech in rows[:p["top_per_day"]]:
            k = by_symbol.get(sym)
            if k is None:
                continue
            pos = k.index[k["date"] == T]
            if len(pos) == 0:
                continue
            i = int(pos[0])
            rt = round_trip_return(k, i, p["hold_days"], sym, is_st=False,
                                   cost=COST, slippage=SLIPPAGE, stamp_tax=STAMP_TAX)
            if rt is None:
                continue
            trades.append(rt[0])

    if not trades:
        return None
    rets = pd.Series(trades)
    return {"trades": len(trades), "win": float((rets > 0).mean()),
            "avg": float(rets.mean()), "total": float((rets + 1).prod() - 1)}


def fmt(m):
    if m is None:
        return "无成交"
    return f"n={m['trades']:5d}  胜率={m['win']:.1%}  均收益={m['avg']:+.2%}  累计={m['total']:+.1%}"


def factor_mode(lu, by_symbol):
    print("== 单信号敏感度（train: %s ~ %s）==" % TRAIN)
    tests = [
        ("基线(排除一字板, 价格5-25)", BASE),
        ("+流通市值>=50亿", {**BASE, "float_mcap_min": 5e9}),
        ("+流通市值>=100亿", {**BASE, "float_mcap_min": 1e10}),
        ("+流通市值>=200亿", {**BASE, "float_mcap_min": 2e10}),
        ("+换手率3-20%", {**BASE, "turnover_min": 0.03, "turnover_max": 0.20}),
        ("+只做首板", {**BASE, "only_first_board": True}),
        ("+市值50亿+换手3-20%", {**BASE, "float_mcap_min": 5e9, "turnover_min": 0.03, "turnover_max": 0.20}),
        ("+市值100亿+换手3-20%", {**BASE, "float_mcap_min": 1e10, "turnover_min": 0.03, "turnover_max": 0.20}),
    ]
    for name, p in tests:
        print(f"{name:34s} {fmt(run(lu, by_symbol, p, *TRAIN))}")


def _walk_forward_windows(lu, n_folds: int = 4):
    """按 lu 的日期范围生成扩展窗口 walk-forward 的 (train, test) 区间。

    每折 train = 起始日 ~ test 前一日（扩展窗口），test = 一个等分区间；共 n_folds 折。
    选参只用 train 段，test 段才是真正的样本外。
    """
    dates = pd.to_datetime(lu["date"]).sort_values()
    if dates.empty or n_folds < 1:
        return []
    s, e = dates.iloc[0], dates.iloc[-1]
    span = e - s
    if span <= pd.Timedelta(days=n_folds + 1):
        n_folds = 1
    windows = []
    for k in range(1, n_folds + 1):
        test_start = s + (span * k // (n_folds + 1))
        test_end = (s + (span * (k + 1) // (n_folds + 1)) - pd.Timedelta(days=1)
                    if k < n_folds else e)
        train_end = test_start - pd.Timedelta(days=1)
        windows.append(((str(s.date()), str(train_end.date())),
                        (str(test_start.date()), str(test_end.date()))))
    return windows


def grid_mode(lu, by_symbol):
    print("== 网格搜索（滚动 walk-forward：选参只用训练段，测试段作样本外）==")
    grid = {
        "float_mcap_min": [5e9, 8e9, 1e10, 1.2e10, 2e10],
        "turnover_min": [0.02, 0.05],
        "turnover_max": [0.2, 0.3],
        "hold_days": [1, 2, 3],
        "top_per_day": [3, 5],
    }
    keys = list(grid)
    combos = list(itertools.product(*(grid[k] for k in keys)))
    windows = _walk_forward_windows(lu)
    print(f"组合数: {len(combos)}，walk-forward 折数: {len(windows)}")

    scored = []
    for vals in combos:
        p = dict(BASE)
        for k, v in zip(keys, vals):
            p[k] = v
        tr_totals, te_totals, te_wins, te_avgs, ns = [], [], [], [], []
        for (ts, te) in windows:
            tr = run(lu, by_symbol, p, *ts)
            te_ = run(lu, by_symbol, p, *te)
            if tr is None or te_ is None:
                continue
            tr_totals.append(tr["total"])
            te_totals.append(te_["total"])
            te_wins.append(te_["win"])
            te_avgs.append(te_["avg"])
            ns.append(te_["trades"])
        if not tr_totals or sum(ns) < 30:
            continue
        # 选参标准 = 训练段平均累计收益；测试段仅作样本外汇报，不参与排序
        train_key = float(pd.Series(tr_totals).mean())
        scored.append((train_key, float(pd.Series(te_totals).mean()),
                       float(pd.Series(te_wins).mean()), float(pd.Series(te_avgs).mean()),
                       sum(ns), p))
    scored.sort(key=lambda x: -x[0])

    print("训练段前 15（按累计收益；test 列为样本外参考，未参与选参）：")
    print(f"  {'train累计':>10} {'test累计':>10} {'test胜率':>8} {'test均':>8} {'n':>5}  参数")
    for train_total, te_total, te_win, te_avg, n, p in scored[:15]:
        print(f"  {train_total:>+9.1%} {te_total:>+9.1%} {te_win:>7.1%} {te_avg:>+7.2%} {n:>5}  "
              f"市值>={p['float_mcap_min']/1e8:.0f}亿 换手[{p['turnover_min']},{p['turnover_max']}] "
              f"hold={p['hold_days']} top={p['top_per_day']}")
    if scored:
        best = scored[0][5]
        print("\n最优参数（训练段平均累计收益第一）：")
        for (ts, te) in windows:
            print("  train:", fmt(run(lu, by_symbol, best, *ts)))
        for (ts, te) in windows:
            print("  test :", fmt(run(lu, by_symbol, best, *te)))
        print("  best =", json.dumps(best, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="factor", choices=["factor", "grid"])
    args = ap.parse_args()
    tsp = TSPLocalDataSource()
    lu, by_symbol = build(tsp)
    if args.mode == "factor":
        factor_mode(lu, by_symbol)
    else:
        grid_mode(lu, by_symbol)
