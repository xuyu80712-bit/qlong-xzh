# -*- coding: utf-8 -*-
"""最终策略：按 T 日封板时换手/量比分档，算含炸板的真实打板期望（价格4-15元主板）。"""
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
df["seal"] = main_board & (df["close"] >= limit_px * 0.998)
df["yizi"] = df["seal"] & (df["low"] >= df["close"] - 0.005)   # 全天未打开

g = df.groupby("ts_code", sort=False)
df["nxt_open"] = g["open"].shift(-1)
df["nxt_close"] = g["close"].shift(-1)
df["vol_ma5"] = g["vol"].transform(lambda s: s.shift(1).rolling(5).mean())
df["vr"] = df["vol"] / df["vol_ma5"]

t = df[df["touch"] & (df["close"] >= 4) & (df["close"] <= 15) & df["nxt_open"].notna()].copy()
# 打板买入成本 = 涨停价；卖点 = 次日开盘
t["ret_open"] = (t["nxt_open"] / (t["pre_close"] * 1.1) - 1) * 100  # 主板涨停价 10%
t["err"] = 0

print("=== 全样本（触及涨停即买，次日开盘卖）n=%d ===" % len(t))
print("封板率 %.1f%% | 平均收益 %+.2f%% | 胜率 %.1f%%" % (
    t["seal"].mean() * 100, t["ret_open"].mean(), (t["ret_open"] > 0).mean() * 100))

print("\n=== 一字板占比（买不到）===")
sealed = t[t["seal"]]
print("封板样本中一字板占比 %.1f%%，非一字占 %.1f%%" % (
    sealed["yizi"].mean() * 100, (~sealed["yizi"]).mean() * 100))

print("\n=== 按封板时换手率分档（全部触及涨停样本，含炸板）===")
t["to_bin"] = pd.cut(t["turnover_rate"], [0, 3, 5, 8, 12, 20, 30, 100])
a = t.groupby("to_bin", observed=True).apply(
    lambda s: pd.Series({"n": len(s), "封板率%": s["seal"].mean() * 100,
                         "期望%": s["ret_open"].mean(), "胜率%": (s["ret_open"] > 0).mean() * 100,
                         "一字占%": (s["yizi"].sum() / max(s["seal"].sum(), 1)) * 100}), include_groups=False)
print(a.round(2).to_string())

print("\n=== 按量比分档（全部触及涨停样本）===")
t["vr_bin"] = pd.cut(t["vr"], [0, 1.0, 1.5, 2.0, 3.0, 5.0, 100])
b = t.groupby("vr_bin", observed=True).apply(
    lambda s: pd.Series({"n": len(s), "封板率%": s["seal"].mean() * 100,
                         "期望%": s["ret_open"].mean(), "胜率%": (s["ret_open"] > 0).mean() * 100}), include_groups=False)
print(b.round(2).to_string())

print("\n=== 组合筛选（真实期望）===")
for to in [3, 5, 8]:
    for vr in [1.5, 2.0, 2.5]:
        s = t[(t["turnover_rate"] <= to) & (t["vr"] <= vr)]
        if len(s) < 50: continue
        print(f"换手<={to}% & 量比<={vr}: n={len(s):5d} 封板率={s['seal'].mean()*100:.1f}% "
              f"期望={s['ret_open'].mean():+.2f}% 胜率={(s['ret_open']>0).mean()*100:.1f}% "
              f"一字占={(s['yizi'].sum()/max(s['seal'].sum(),1))*100:.1f}%")

print("\n=== 只用可成交样本（非一字，炸板算亏损）===")
# 打板只能买到非一字封板股 + 炸板股（炸板时也可能在涨停价成交）
tradeable = t[(~t["yizi"])].copy()
print("n=%d 期望=%+.2f%% 胜率=%.1f%%" % (len(tradeable), tradeable["ret_open"].mean(),
                                      (tradeable["ret_open"] > 0).mean() * 100))
s = tradeable[(tradeable["turnover_rate"] <= 5) & (tradeable["vr"] <= 2.0)]
print("换手<=5%% & 量比<=2.0: n=%d 期望=%+.2f%% 胜率=%.1f%%" % (
    len(s), s["ret_open"].mean(), (s["ret_open"] > 0).mean() * 100))

print("\n=== 分年：换手<=5% & 量比<=2.0 & 非一字 ===")
s = tradeable[(tradeable["turnover_rate"] <= 5) & (tradeable["vr"] <= 2.0)].copy()
s["year"] = s["trade_date"].str[:4]
print(s.groupby("year")["ret_open"].agg(n="count", mean="mean", win=lambda x: (x > 0).mean() * 100).round(2).to_string())

print("\n=== 分年：全部触及涨停（基准）===")
t["year"] = t["trade_date"].str[:4]
print(t.groupby("year")["ret_open"].agg(n="count", mean="mean", win=lambda x: (x > 0).mean() * 100).round(2).to_string())

# 2026-12 信号
print("\n=== 2026-12 该组合信号（非一字）===")
s = tradeable[(tradeable["turnover_rate"] <= 5) & (tradeable["vr"] <= 2.0) & (tradeable["trade_date"] >= "20261201")]
print(s[["trade_date", "ts_code", "close", "turnover_rate", "vr", "seal", "ret_open"]].sort_values("trade_date").to_string())
