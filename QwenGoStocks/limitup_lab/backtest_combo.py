# -*- coding: utf-8 -*-
"""多因子组合筛选 + 时间前后切分验证（防过拟合）。"""
import os, glob
import pandas as pd
import numpy as np

RAW = r"G:/qlong-xzh/var/factor_cache/raw"
files = sorted(glob.glob(os.path.join(RAW, "*.parquet")))
df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "").str[:8]
df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)

code = df["ts_code"].astype(str)
main_board = ~code.str.startswith(("300", "301", "688", "689", "8", "4", "9"))
df["is_limit"] = main_board & (df["pct_chg"] >= 9.8) & (df["close"] >= df["pre_close"] * 1.098)

lim = df["is_limit"].values; cv = df["ts_code"].values
out = np.zeros(len(df), dtype=np.int32); s = 0; pc = None
for i in range(len(df)):
    if cv[i] != pc: pc = cv[i]; s = 0
    if lim[i]: s += 1; out[i] = s
    else: s = 0
df["lu_streak"] = out

g = df.groupby("ts_code", sort=False)
df["nxt_open"] = g["open"].shift(-1)
df["nxt_close"] = g["close"].shift(-1)
df["nxt_open_ret"] = (df["nxt_open"] / df["close"] - 1) * 100
df["nxt_close_ret"] = (df["nxt_close"] / df["close"] - 1) * 100
df["vol_ma5"] = g["vol"].transform(lambda s: s.shift(1).rolling(5).mean())
df["vr"] = df["vol"] / df["vol_ma5"]

lu = df[df["is_limit"]].copy()
lu = lu[(lu["close"] >= 4) & (lu["close"] <= 15) & lu["nxt_open"].notna()].copy()
lu["yizi"] = lu["low"] >= lu["close"] - 0.005
sub = lu[~lu["yizi"]].copy()
sub["half"] = np.where(sub["trade_date"] < "20260101", "A_2024_2025", "B_2026")

print("可成交样本 n=%d" % len(sub))

def show(name, s):
    r = s["nxt_open_ret"].dropna()
    if not len(r):
        print(f"{name}: n=0"); return
    print(f"{name}: n={len(r):5d} 均值={r.mean():+.2f}% 中位={r.median():+.2f}% 胜率={(r>0).mean()*100:.1f}% "
          f"PF={(r[r>0].sum()/abs(r[r<=0].sum())) if (r<=0).any() else 9:.2f}")

print("\n=== 单条件阈值扫描（对次日开盘收益）===")
for thr in [3, 5, 8, 15]:
    show(f"换手<={thr}%", sub[sub["turnover_rate"] <= thr])
for thr in [1.2, 1.5, 2.0, 2.5]:
    show(f"量比<={thr}", sub[sub["vr"] <= thr])
for lo in [0, 30, 50, 100]:
    show(f"流通市值>{lo}亿", sub[sub["circ_mv"] / 1e4 > lo])

print("\n=== 组合：换手/量比双低 ===")
for to in [5, 8, 12]:
    for vr in [1.5, 2.0, 2.5]:
        ss = sub[(sub["turnover_rate"] <= to) & (sub["vr"] <= vr)]
        show(f"换手<={to}% & 量比<={vr}", ss)

print("\n=== 最优组合的时间切分检验 ===")
best = sub[(sub["turnover_rate"] <= 8) & (sub["vr"] <= 2.0)]
show("全部期", best)
for h, ss in best.groupby("half"):
    show(h, ss)
print("\n分年:")
best = best.copy(); best["year"] = best["trade_date"].str[:4]
print(best.groupby("year")["nxt_open_ret"].agg(n="count", mean="mean", win=lambda s: (s > 0).mean() * 100).round(2).to_string())

print("\n=== 加上板级约束 ===")
for st, ss in best.groupby(best["lu_streak"].clip(upper=3)):
    show(f"连板{st}", ss)

print("\n=== 该组合在 2026-12 实际信号（最近）===")
recent = best[best["trade_date"] >= "20261201"].sort_values("trade_date")
print(recent[["trade_date", "ts_code", "close", "turnover_rate", "vr", "lu_streak", "nxt_open_ret"]].to_string())
