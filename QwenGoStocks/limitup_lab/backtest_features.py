# -*- coding: utf-8 -*-
"""盘口特征验证：涨停档案(封板成功样本) x 次日行情。样本小，仅作方向性证据。"""
import os, json, glob
import pandas as pd
import numpy as np

ARCH = r"G:/qlong-xzh/var/limitup_archive"
RAW = r"G:/qlong-xzh/var/factor_cache/raw"

# 次日映射（12-25->12-28, 12-28->12-29, 12-29->12-30, 12-30->12-31）
pairs = [("2026-12-25", "20261228"), ("2026-12-28", "20261229"),
         ("2026-12-29", "20261230"), ("2026-12-30", "20261231")]

rows = []
for d, nd in pairs:
    a = json.load(open(os.path.join(ARCH, d + ".json"), encoding="utf-8"))
    px = pd.read_parquet(os.path.join(RAW, nd + ".parquet"))
    px["code"] = px["ts_code"].str[:6]
    px = px.set_index("code")
    for x in a["rows"]:
        c = x["code"]
        if c not in px.index:
            continue
        o = px.loc[c, "open"]; cl = px.loc[c, "close"]; h = px.loc[c, "high"]
        if pd.isna(o):
            continue
        gap = (o / x["price"] - 1) * 100
        hold = (cl / x["price"] - 1) * 100
        rows.append(dict(date=d, code=c, name=x["name"], price=x["price"],
                         turnover=x["turnover_pct"], vr=x["vol_ratio"],
                         seal=x["seal_amount_yi"], amount=x["amount_yi"],
                         ratio=(x["seal_amount_yi"] / x["amount_yi"] * 100) if x["amount_yi"] else np.nan,
                         t=x["first_seal_time"], stage=x["board_stage"],
                         gap=gap, hold=hold, nxt_high=(h / x["price"] - 1) * 100))

df = pd.DataFrame(rows)
print("配对样本 n=%d（4个交易日）" % len(df))
print("次日开盘相对涨停价: 均值 %+.2f%% 胜率 %.1f%%" % (df["gap"].mean(), (df["gap"] > 0).mean() * 100))
print("次日收盘相对涨停价: 均值 %+.2f%% 胜率 %.1f%%" % (df["hold"].mean(), (df["hold"] > 0).mean() * 100))

def tt(g):
    g = g.copy()
    g["time_bin"] = pd.cut(g["t"].str[:2].astype(int),
                           [0, 9, 10, 11, 13, 14, 15],
                           labels=["09:25", "09:30-10", "10-11", "11-13", "13-14", "14-15"])
    print("\n=== 按首次封板时间 ===")
    print(g.groupby("time_bin", observed=True).agg(n=("gap", "size"), 次日开盘=("gap", "mean"),
                                                   胜率=("gap", lambda s: (s > 0).mean() * 100)).round(2).to_string())

tt(df)

print("\n=== 按封单额(亿) ===")
df["seal_bin"] = pd.cut(df["seal"], [0, 0.2, 0.5, 1, 3, 100])
print(df.groupby("seal_bin", observed=True).agg(n=("gap", "size"), 次日开盘=("gap", "mean"),
                                                胜率=("gap", lambda s: (s > 0).mean() * 100)).round(2).to_string())

print("\n=== 按封成比(封单/成交,%) ===")
df["r_bin"] = pd.cut(df["ratio"], [0, 2, 5, 10, 20, 100])
print(df.groupby("r_bin", observed=True).agg(n=("gap", "size"), 次日开盘=("gap", "mean"),
                                             胜率=("gap", lambda s: (s > 0).mean() * 100)).round(2).to_string())

print("\n=== 按换手率 ===")
df["to_bin"] = pd.cut(df["turnover"], [0, 3, 5, 8, 12, 100])
print(df.groupby("to_bin", observed=True).agg(n=("gap", "size"), 次日开盘=("gap", "mean"),
                                              胜率=("gap", lambda s: (s > 0).mean() * 100)).round(2).to_string())

print("\n=== 按量比 ===")
df["vr_bin"] = pd.cut(df["vr"], [0, 1, 1.5, 2.5, 100])
print(df.groupby("vr_bin", observed=True).agg(n=("gap", "size"), 次日开盘=("gap", "mean"),
                                              胜率=("gap", lambda s: (s > 0).mean() * 100)).round(2).to_string())

print("\n=== 按板级 ===")
print(df.groupby("stage").agg(n=("gap", "size"), 次日开盘=("gap", "mean"),
                              胜率=("gap", lambda s: (s > 0).mean() * 100)).round(2).to_string())
