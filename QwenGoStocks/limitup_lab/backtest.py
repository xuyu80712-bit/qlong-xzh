# -*- coding: utf-8 -*-
"""涨停股买入方式统计 v2：修连板判定、分缺口档、算四种买法。只读 factor_cache。"""
import os, glob
import pandas as pd
import numpy as np

RAW = r"G:/qlong-xzh/var/factor_cache/raw"
OUT = r"G:/qlong-xzh/QwenGoStocks/limitup_lab/out"
os.makedirs(OUT, exist_ok=True)

files = sorted(glob.glob(os.path.join(RAW, "*.parquet")))
df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "").str[:8]
df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)

code = df["ts_code"].astype(str)
main_board = ~code.str.startswith(("300", "301", "688", "689", "8", "4", "9"))
df["is_limit"] = main_board & (df["pct_chg"] >= 9.8) & (df["close"] >= df["pre_close"] * 1.098)

# 连板：按代码累积连续涨停
df["lu_streak"] = 0
lim = df["is_limit"].values
code_vals = df["ts_code"].values
streak = 0
out = np.zeros(len(df), dtype=np.int32)
prev_code = None
for i in range(len(df)):
    if code_vals[i] != prev_code:
        prev_code = code_vals[i]
        streak = 0
    if lim[i]:
        streak += 1
        out[i] = streak
    else:
        streak = 0
df["lu_streak"] = out

g = df.groupby("ts_code", sort=False)
df["nxt_open"] = g["open"].shift(-1)
df["nxt_high"] = g["high"].shift(-1)
df["nxt_low"] = g["low"].shift(-1)
df["nxt_close"] = g["close"].shift(-1)
df["nxt_pct"] = g["pct_chg"].shift(-1)

df["gap_pct"] = (df["nxt_open"] / df["close"] - 1) * 100
df["board_close_pct"] = (df["nxt_close"] / df["close"] - 1) * 100   # T日涨停价买入 -> 次日收盘
df["open_buy_pct"] = (df["nxt_close"] / df["nxt_open"] - 1) * 100   # 次日竞价买 -> 次日收盘
df["dip_buy_pct"] = (df["nxt_close"] / df["nxt_low"] - 1) * 100     # 次日最低价买 -> 次日收盘
df["dip_from_open"] = (df["nxt_low"] / df["nxt_open"] - 1) * 100
df["spike_from_open"] = (df["nxt_high"] / df["nxt_open"] - 1) * 100

lu = df[df["is_limit"]].copy()
lu = lu[(lu["close"] >= 4) & (lu["close"] <= 15)]
lu = lu[lu["nxt_close"].notna()].copy()
# 次日开盘即涨停（一字）无法买入
lu["can_buy_open"] = lu["gap_pct"] < (9.8 - 0.3)
print("4-15元涨停样本 n=%d, 覆盖交易日=%d" % (len(lu), lu["trade_date"].nunique()))

def agg(s):
    s = s.dropna()
    if not len(s):
        return "n=0"
    return (f"n={len(s):5d} 均值={s.mean():+6.2f}% 中位={s.median():+6.2f}% "
            f"胜率={(s > 0).mean() * 100:5.1f}%")

lu["stage"] = np.where(lu["lu_streak"] == 1, "首板", np.where(lu["lu_streak"] == 2, "2板", "3板+"))

print("\n===== 全部样本，按次日开盘缺口分档 =====")
bins = [-99, -3, 0, 2, 4, 6, 9.5, 99]
lu["gap_bin"] = pd.cut(lu["gap_pct"], bins)
for b, sub in lu.groupby("gap_bin", observed=True):
    print(f"缺口{b}: 竞价买→收盘 {agg(sub['open_buy_pct'])} | 打板持有到次日收盘 {agg(sub['board_close_pct'])}")

print("\n===== 按板级 =====")
for st, sub in lu.groupby("stage"):
    print(f"{st}: 竞价买→收盘 {agg(sub['open_buy_pct'])} | 打板→次日收盘 {agg(sub['board_close_pct'])}")

print("\n===== 竞价买入(可成交样本)按板级+缺口 =====")
sub2 = lu[lu["can_buy_open"]]
for st, sub in sub2.groupby("stage"):
    print(f"{st} 全部: {agg(sub['open_buy_pct'])}")
    for b, ss in sub.groupby("gap_bin", observed=True):
        print(f"   缺口{b}: {agg(ss['open_buy_pct'])}")

print("\n===== 次日盘中低吸（最低价买->收盘）参考 =====")
print(agg(lu["dip_buy_pct"]))
print("次日盘中相对开盘的平均最大回撤: %.2f%%" % lu["dip_from_open"].mean())
print("次日盘中相对开盘的平均最大冲高: %.2f%%" % lu["spike_from_open"].mean())
print("次日盘中跌破开盘(可低吸)的比例: %.1f%%" % (lu["dip_from_open"] < -1).mean() * 100)

print("\n===== 分年稳定性：首板 竞价买→收盘 =====")
lu["year"] = lu["trade_date"].str[:4]
a = lu[lu["stage"] == "首板"].groupby("year")["open_buy_pct"].agg(n="count", mean="mean", win=lambda s: (s > 0).mean() * 100)
print(a.round(2).to_string())
b = lu[lu["stage"] == "首板"].groupby("year")["board_close_pct"].agg(n="count", mean="mean", win=lambda s: (s > 0).mean() * 100)
print("\n首板 打板→次日收盘 分年:")
print(b.round(2).to_string())

print("\n===== 一字板(次日开盘即涨停)统计 =====")
print("样本占比: %.1f%%" % ((~lu["can_buy_open"]).mean() * 100))

lu.to_pickle(os.path.join(OUT, "lu15_v2.pkl"))
print("\nsaved pkl")
