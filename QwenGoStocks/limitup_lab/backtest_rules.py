# -*- coding: utf-8 -*-
"""可执行规则回测：T+1 条件低吸 / 打板卖点。无前视偏差（触发价成交）。"""
import os
import pandas as pd
import numpy as np

OUT = r"G:/qlong-xzh/QwenGoStocks/limitup_lab/out"
lu = pd.read_pickle(os.path.join(OUT, "lu15_v2.pkl"))
print("样本 n=%d 交易日=%d" % (len(lu), lu["trade_date"].nunique()))

# 1) 打板(涨停价买入) 的卖点比较：次日开盘卖 vs 次日收盘卖
print("\n=== 打板买入后两个卖点 ===")
for st, sub in lu.groupby("stage"):
    print(f"{st}: n={len(sub)} 次日开盘卖 {sub['gap_pct'].mean():+.2f}% (胜率{(sub['gap_pct']>0).mean()*100:.1f}%) | "
          f"次日收盘卖 {sub['board_close_pct'].mean():+.2f}% (胜率{(sub['board_close_pct']>0).mean()*100:.1f}%)")

# 2) T+1 条件低吸：开盘后价格跌到 昨收*x% 才买，收盘卖
print("\n=== T+1 条件低吸（触发价买入，收盘卖出，成本含）===")
for x in [0, -1, -2, -3, -5]:
    trig = lu["close"] * (1 + x / 100)
    hit = lu["nxt_low"] <= trig
    px = np.minimum(trig, lu["nxt_open"])   # 若开盘已低于触发价，则以开盘价成交
    ret = (lu["nxt_close"] / px - 1) * 100
    r = ret[hit]
    print(f"触发线 {x:>3}%: 触发率 {hit.mean()*100:5.1f}% | 触发样本 n={len(r):5d} 均值 {r.mean():+.2f}% 胜率 {(r>0).mean()*100:.1f}%")

# 3) T+1 低吸后持有到 T+2 收盘
print("\n=== 低吸后持有到 T+2 收盘（需 T+2 数据）===")
# 用 factor_cache 取 T+2 收盘
import glob
RAW = r"G:/qlong-xzh/var/factor_cache/raw"
files = sorted(glob.glob(os.path.join(RAW, "*.parquet")))
df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "").str[:8]
df = df.sort_values(["ts_code", "trade_date"])
df["t2_close"] = df.groupby("ts_code")["close"].shift(-2)
m = df[["ts_code", "trade_date", "t2_close"]].rename(columns={"trade_date": "d0"})
lu = lu.merge(m, left_on=["ts_code", "trade_date"], right_on=["ts_code", "d0"], how="left")
for x in [-2, -3, -5]:
    trig = lu["close"] * (1 + x / 100)
    hit = lu["nxt_low"] <= trig
    px = np.minimum(trig, lu["nxt_open"])
    ret = (lu["t2_close"] / px - 1) * 100
    r = ret[hit].dropna()
    print(f"触发线 {x:>3}%: 触发率 {hit.mean()*100:5.1f}% | 持有到T+2 均值 {r.mean():+.2f}% 胜率 {(r>0).mean()*100:.1f}% (n={len(r)})")

# 4) 次日开盘缺口与"打板到次日开盘"收益的关系（选股能力验证）
print("\n=== 打板收益(次日开盘卖) 按板级 ===")
print(lu.groupby("stage")["gap_pct"].agg(n="count", mean="mean", win=lambda s: (s > 0).mean() * 100).round(2).to_string())
