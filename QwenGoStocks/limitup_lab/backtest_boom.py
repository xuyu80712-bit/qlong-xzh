# -*- coding: utf-8 -*-
"""炸板样本：盘中触及涨停但收盘未封住。量化打板的真实风险。"""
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
limit_px = df["pre_close"] * 1.098
df["touch"] = main_board & (df["high"] >= limit_px)
df["close_limit"] = main_board & (df["close"] >= limit_px * 0.998)
df["boom"] = df["touch"] & (~df["close_limit"])

g = df.groupby("ts_code", sort=False)
df["nxt_open"] = g["open"].shift(-1)
df["nxt_close"] = g["close"].shift(-1)
df["nxt_open_ret"] = (df["nxt_open"] / df["close"] - 1) * 100

b = df[df["boom"]].copy()
b = b[(b["close"] >= 4) & (b["close"] <= 15) & b["nxt_open"].notna()].copy()
print("炸板样本 n=%d" % len(b))

# 打板成本 = 涨停价，当日收盘亏损
b["loss_if_board"] = (b["close"] / limit_px - 1) * 100
print("炸板当日：打板买入(涨停价)到收盘 均值 %.2f%% 中位 %.2f%% 最差 %.2f%%" % (
    b["loss_if_board"].mean(), b["loss_if_board"].median(), b["loss_if_board"].min()))
print("炸板次日：开盘相对今日收盘 均值 %+.2f%% 胜率 %.1f%%" % (
    b["nxt_open_ret"].mean(), (b["nxt_open_ret"] > 0).mean() * 100))
b["total_1d"] = (b["nxt_open"] / limit_px - 1) * 100
print("炸板组合：打板买入→次日开盘卖 均值 %+.2f%% 中位 %+.2f%% 胜率 %.1f%%" % (
    b["total_1d"].mean(), b["total_1d"].median(), (b["total_1d"] > 0).mean() * 100))

# 触及涨停的总数 vs 封住
touch = df[df["touch"] & (df["close"] >= 4) & (df["close"] <= 15)]
print("\n盘中触及涨停(4-15元)总数 n=%d，其中封住 %.1f%%、炸板 %.1f%%" % (
    len(touch), df.loc[touch.index, "close_limit"].mean() * 100,
    (~df.loc[touch.index, "close_limit"]).mean() * 100))

# 真实打板期望：封住(+2.02%) 与 炸板(total_1d) 加权
p_seal = df.loc[touch.index, "close_limit"].mean()
seal_ret = 2.02
boom_ret = b["total_1d"].mean()
print("\n=== 真实打板期望（触及涨停即买入）===")
print("封板率 %.1f%%, 封住收益 %+.2f%%, 炸板收益 %+.2f%%" % (p_seal * 100, seal_ret, boom_ret))
print("加权期望 = %.1f%%*%.2f%% + %.1f%%*%.2f%% = %+.2f%%" % (
    p_seal * 100, seal_ret, (1 - p_seal) * 100, boom_ret,
    p_seal * seal_ret + (1 - p_seal) * boom_ret))

# 用低换手筛选后炸板率是否更低
print("\n=== 炸板率是否与换手/量比相关（封板率对比）===")
seal = df[df["touch"] & (df["close"] >= 4) & (df["close"] <= 15)].copy()
seal["is_seal"] = seal["close_limit"]
seal["to_bin"] = pd.cut(seal["turnover_rate"], [0, 3, 5, 8, 15, 25, 100])
print(seal.groupby("to_bin", observed=True)["is_seal"].agg(n="count", seal_rate=lambda s: s.mean() * 100).round(1).to_string())
