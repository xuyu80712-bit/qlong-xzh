"""回测 v2：低开池 09:27 + 尾盘池 14:30（当前线上规则）

输出 data/backtest_v2.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "data" / "backtest_v2.json"


def cfg():
    return json.loads((ROOT / "config" / "rules_v1.json").read_text(encoding="utf-8"))


def main() -> None:
    c = cfg()
    uni = c["universe"]
    df = pd.read_parquet(ROOT / "data" / "panel_features.parquet").sort_values(
        ["ts_code", "trade_date"]).reset_index(drop=True)
    g = df.groupby("ts_code", sort=False)
    prev = {k: g[k].shift(1) for k in ("pct_chg", "vol_ratio", "turnover_rate",
                                       "close_pos", "limit_up", "yizi", "amount")}
    for k in ("limit_up", "yizi"):
        prev[k] = prev[k].fillna(0).astype(bool)
    gap = df["open"] / df["pre_close"] - 1
    df["gap"] = gap
    base = (df["mainboard"] & ~df["is_st"]
            & df["close"].between(uni["price_min"], uni["price_max"])
            & (df["circ_mv"] < uni["circ_mv_max_yi"] * 1e4)
            & df["amount"].notna()
            & ~df["industry"].isin(uni["exclude_sectors"]))

    out = {"version": c["version"], "sample": "20240102~20261230", "modes": {}}

    # ---------------- 09:27 低开池 ----------------
    g9 = c["rules"]["0927"]["gate"]
    m9 = (base & df["gap"].between(*g9["gap"]) & (prev["pct_chg"] > g9["prev_pct_chg_min"])
          & ~prev["limit_up"] & (prev["amount"] < g9["prev_amount_max"]))
    p9 = df[m9].copy()
    p9["prev_pct"] = prev["pct_chg"][m9]
    z = lambda x: ((x - x.mean()) / x.std()).fillna(0)
    p9["_score"] = z(-p9["gap"]) + z(p9["prev_pct"])
    p9 = p9.sort_values(["trade_date", "_score"], ascending=[True, False])
    top9 = p9.groupby("trade_date").head(3)
    out["modes"]["0927"] = _stat(top9, "ret_open2close")
    out["modes"]["0927"]["pool_n"] = int(len(p9))
    out["modes"]["0927"]["pool_per_day"] = round(len(p9) / p9["trade_date"].nunique(), 1)
    out["modes"]["0927"]["random3"] = _random3(p9, "ret_open2close")

    # ---------------- 14:30 尾盘 ----------------
    g14 = c["rules"]["1430"]["gate"]
    m14 = (base & df["pct_chg"].between(*g14["pct_chg"])
           & df["vol_ratio"].between(g14["vol_ratio_min"], g14["vol_ratio_max"])
           & df["turnover_rate"].between(*g14["turnover_rate"])
           & (df["close_pos"] > g14["close_pos_min"])
           & (df["amount"] < g14["amount_max"]))
    p14 = df[m14].copy()
    sc2 = (30 * (p14["circ_mv"] < 3e5) + 20 * p14["circ_mv"].between(3e5, 5e5)
           + 30 * (p14["amount"] < 2e5)
           + 20 * p14["vol_ratio"].between(1.2, 1.8) + 10 * p14["vol_ratio"].between(1.8, 2.5)
           + 15 * p14["turnover_rate"].between(2, 6) + 8 * p14["turnover_rate"].between(6, 8)
           + 10 * p14["close_pos"].between(0.8, 0.95)
           + 6 * (p14["ma5"] > p14["ma20"]) + 4 * (p14["pct_chg"] >= 3))
    p14["_score"] = sc2
    p14 = p14.sort_values(["trade_date", "_score"], ascending=[True, False])
    cnt = p14.groupby("trade_date").size()
    p14["_pool"] = p14["trade_date"].map(cnt)
    top14 = p14.groupby("trade_date").head(3)
    thick = p14[p14["_pool"] >= 40].groupby("trade_date").head(3)
    out["modes"]["1430"] = _stat(top14, "ret_close2n1close")
    out["modes"]["1430"]["pool_n"] = int(len(p14))
    out["modes"]["1430"]["pool_per_day"] = round(len(p14) / p14["trade_date"].nunique(), 1)
    out["modes"]["1430"]["random3"] = _random3(p14, "ret_close2n1close")
    out["modes"]["1430"]["thick_only_pool_ge_40"] = _stat(thick, "ret_close2n1close")

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _random3(pool: pd.DataFrame, col: str) -> dict:
    rng = np.random.default_rng(11)
    vals = []
    for _ in range(10):
        idx = rng.permutation(len(pool))
        s = pool.iloc[idx].groupby("trade_date").head(3)
        vals.append(float(s.groupby("trade_date")[col].mean().mean()))
    return {"mean": round(float(np.mean(vals)), 4), "std": round(float(np.std(vals)), 4)}


def _stat(picks: pd.DataFrame, col: str) -> dict:
    if picks.empty:
        return {}
    daily = picks.groupby("trade_date")[col].mean().dropna()
    cum = (1 + daily).cumprod()
    return {
        "days": int(len(daily)),
        "avg_picks": round(float(picks.groupby("trade_date").size().mean()), 2),
        "win_day": round(float((daily > 0).mean()), 4),
        "mean_day": round(float(daily.mean()), 4),
        "median_day": round(float(daily.median()), 4),
        "cum_ret": round(float(cum.iloc[-1] - 1), 4),
        "max_dd": round(float((cum / cum.cummax() - 1).min()), 4),
        "hit4": round(float((picks["ret_n1high"] >= 0.04).mean()), 4),
        "by_year": {y: round(float(v.mean()), 4) for y, v in daily.groupby(daily.index.str[:4])},
    }


if __name__ == "__main__":
    main()
