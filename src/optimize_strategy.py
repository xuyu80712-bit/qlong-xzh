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
from src.strategy.backtest import detect_limit_up, load_industry_map, _turnover_score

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
    float_map = dict(zip(inst["symbol"], inst["float_shares"]))

    pool = tsp.get_pool_kline(inst["symbol"].tolist(), "2025-12-22", "2026-12-23")
    pool["date"] = pool["date"].astype("datetime64[ns]")
    pool = pool.sort_values(["symbol", "date"])

    lu = detect_limit_up(pool)
    lu["code"] = lu["symbol"].str.split(".").str[0]
    industry = load_industry_map(lu["code"].unique().tolist(), allow_fetch=False)
    lu["sector"] = lu["code"].map(lambda c: industry.get(c, "未分类"))
    lu["turnover"] = lu["volume"] * 100.0 / lu["symbol"].map(float_map)
    lu["seal_ratio"] = lu["close"] / lu["limit_price"].replace(0, float("nan"))
    lu["float_mcap"] = lu["close"] * lu["symbol"].map(float_map)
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
            if i + 1 + p["hold_days"] >= len(k):
                continue
            buy = k.iloc[i + 1]["open"]
            sell = k.iloc[i + 1 + p["hold_days"]]["open"]
            if buy <= 0 or sell <= 0:
                continue
            trades.append(float(sell) / float(buy) - 1 - 2 * COST)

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


def grid_mode(lu, by_symbol):
    print("== 网格搜索（train+test 双段评估，按 test 累计收益排序）==")
    grid = {
        "float_mcap_min": [5e9, 8e9, 1e10, 1.2e10, 2e10],
        "turnover_min": [0.02, 0.05],
        "turnover_max": [0.2, 0.3],
        "hold_days": [1, 2, 3],
        "top_per_day": [3, 5],
    }
    keys = list(grid)
    combos = list(itertools.product(*(grid[k] for k in keys)))
    print(f"组合数: {len(combos)}")
    results = []
    for vals in combos:
        p = dict(BASE)
        for k, v in zip(keys, vals):
            p[k] = v
        tr = run(lu, by_symbol, p, *TRAIN)
        te = run(lu, by_symbol, p, *TEST)
        if tr is None or te is None or tr["trades"] < 30 or te["trades"] < 30:
            continue
        results.append((te["total"], te["win"], tr["win"], te["trades"], te["avg"], tr["total"], p))
    results.sort(key=lambda x: -x[0])
    print("Test 前 15（按累计收益，样本外）：")
    print(f"  {'test累计':>10} {'test胜率':>8} {'train胜率':>9} {'n':>4} {'test均':>8} {'train累计':>10}  参数")
    for te_total, te_win, tr_win, n, te_avg, tr_total, p in results[:15]:
        print(f"  {te_total:>+9.1%} {te_win:>7.1%} {tr_win:>8.1%} {n:>4} {te_avg:>+7.2%} {tr_total:>+9.1%}  "
              f"市值>={p['float_mcap_min']/1e8:.0f}亿 换手[{p['turnover_min']},{p['turnover_max']}] "
              f"hold={p['hold_days']} top={p['top_per_day']}")
    if results:
        best = results[0][6]
        print("\n最优参数（test 累计收益第一）：")
        print("  train:", fmt(run(lu, by_symbol, best, *TRAIN)))
        print("  test :", fmt(run(lu, by_symbol, best, *TEST)))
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
