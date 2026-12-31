"""因子方向诊断：在候选池内部看每个特征与次日收益的关系（分五档）。

避免「拍脑袋打分」，先确认方向再加权。
输出 data/research_diag.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "data" / "panel_features.parquet"
OUT = ROOT / "data" / "research_diag.json"


def main() -> None:
    df = pd.read_parquet(FEAT).sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    g = df.groupby("ts_code", sort=False)
    prev = {c: g[c].shift(1) for c in ("pct_chg", "vol_ratio", "turnover_rate", "close_pos",
                                       "limit_up", "yizi", "amount", "circ_mv")}
    for c in ("limit_up", "yizi"):
        prev[c] = prev[c].fillna(0).astype(bool)
    gap = df["open"] / df["pre_close"] - 1
    base = (df["mainboard"] & ~df["is_st"] & df["close"].between(4, 15)
            & (df["circ_mv"] < 2.5e6) & df["amount"].notna())

    # 尾盘基础池
    e0 = base & df["pct_chg"].between(2, 5) & (df["vol_ratio"] > 1.2) \
        & df["turnover_rate"].between(3, 15) & (df["close_pos"] > 0.6)
    pool = df[e0].copy()
    pool["prev_chg"] = prev["pct_chg"][e0]
    pool["prev_vr"] = prev["vol_ratio"][e0]
    pool["prev_to"] = prev["turnover_rate"][e0]
    pool["prev_amt"] = prev["amount"][e0]
    pool["prev_cp"] = prev["close_pos"][e0]
    pool["prev_lu"] = prev["limit_up"][e0]
    pool["ma5_gt_ma20"] = (pool["ma5"] > pool["ma20"]).astype(float)
    pool["above_ma5"] = (pool["close"] > pool["ma5"]).astype(float)
    pool["ret"] = pool["ret_close2n1close"]
    pool["ex"] = pool["ret_close2n1close_ex"]

    feats = ["circ_mv", "amount", "turnover_rate", "vol_ratio", "pct_chg", "close_pos",
             "pe_ttm", "pb", "prev_chg", "prev_vr", "prev_to", "prev_amt", "prev_cp",
             "ma5_gt_ma20", "above_ma5", "lu_10d"]
    out = {}
    for f in feats:
        if f not in pool.columns:
            continue
        s = pool[[f, "ret", "ex"]].dropna()
        if len(s) < 500 or s[f].nunique() < 4:
            continue
        try:
            q = pd.qcut(s[f], 5, labels=False, duplicates="drop")
        except ValueError:
            continue
        rec = {"n": int(len(s)), "corr": round(float(s[f].corr(s["ret"])), 4),
               "corr_ex": round(float(s[f].corr(s["ex"])), 4), "quintile_mean": {}}
        for i in sorted(pd.Series(q).unique()):
            rec["quintile_mean"][str(int(i))] = round(float(s.loc[q == i, "ret"].mean()), 5)
        rec["quintile_ex"] = {str(int(i)): round(float(s.loc[q == i, "ex"].mean()), 5)
                              for i in sorted(pd.Series(q).unique())}
        out[f] = rec

    # 09:27 池
    s_prev = base & prev["pct_chg"].between(5, 9.5) & ~prev["limit_up"]
    a0 = s_prev & gap.between(0.0, 0.04) & (prev["amount"] < 3e5)
    ap = df[a0].copy()
    ap["gap"] = gap[a0]
    ap["prev_chg"] = prev["pct_chg"][a0]
    ap["prev_amt"] = prev["amount"][a0]
    ap["prev_cp"] = prev["close_pos"][a0]
    ap["prev_to"] = prev["turnover_rate"][a0]
    ap["prev_vr"] = prev["vol_ratio"][a0]
    ap["ret"] = ap["ret_open2close"]
    out_0927 = {}
    # ⚠️ 09:27 只能用「盘前可见」字段：T-1 全部 + 当日竞价高开 gap。
    # 当日 pct_chg / close_pos / amount / vol_ratio / turnover_rate 是盘中结果，
    # 用它打分等于偷看答案（实测 corr 0.97），必须排除。
    for f in ["circ_mv", "pe_ttm", "pb", "gap", "prev_chg", "prev_amt", "prev_cp",
              "prev_to", "prev_vr", "lu_10d"]:
        if f not in ap.columns:
            continue
        s = ap[[f, "ret"]].dropna()
        if len(s) < 500 or s[f].nunique() < 4:
            continue
        try:
            q = pd.qcut(s[f], 5, labels=False, duplicates="drop")
        except ValueError:
            continue
        rec = {"n": int(len(s)), "corr": round(float(s[f].corr(s["ret"])), 4),
               "quintile_mean": {str(int(i)): round(float(s.loc[q == i, "ret"].mean()), 5)
                                 for i in sorted(pd.Series(q).unique())}}
        out_0927[f] = rec

    OUT.write_text(json.dumps({"1430": out, "0927": out_0927}, ensure_ascii=False, indent=2),
                   encoding="utf-8")

    for tag, dd in (("14:30", out), ("09:27", out_0927)):
        print(f"\n=== {tag} 因子方向（五分档，Q0=最小）===")
        for f, rec in dd.items():
            print(f"{f:<14} corr={rec['corr']:+.3f}  " +
                  " ".join(f"{k}:{v:+.4f}" for k, v in rec["quintile_mean"].items()))


if __name__ == "__main__":
    main()
