# -*- coding: utf-8 -*-
"""打板可成交性与 T 日特征分层（只用 T 日及之前信息，无前视）。"""
import os, glob
import pandas as pd
import numpy as np

RAW = r"G:/qlong-xzh/var/factor_cache/raw"
OUT = r"G:/qlong-xzh/QwenGoStocks/limitup_lab/out"

files = sorted(glob.glob(os.path.join(RAW, "*.parquet")))
df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "").str[:8]
df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)

code = df["ts_code"].astype(str)
main_board = ~code.str.startswith(("300", "301", "688", "689", "8", "4", "9"))
df["is_limit"] = main_board & (df["pct_chg"] >= 9.8) & (df["close"] >= df["pre_close"] * 1.098)

# 连板
lim = df["is_limit"].values
cv = df["ts_code"].values
out = np.zeros(len(df), dtype=np.int32)
s = 0; pc = None
for i in range(len(df)):
    if cv[i] != pc:
        pc = cv[i]; s = 0
    if lim[i]:
        s += 1; out[i] = s
    else:
        s = 0
df["lu_streak"] = out

g = df.groupby("ts_code", sort=False)
df["nxt_open"] = g["open"].shift(-1)
df["nxt_close"] = g["close"].shift(-1)
df["nxt_low"] = g["low"].shift(-1)
df["nxt_high"] = g["high"].shift(-1)
df["nxt_open_ret"] = (df["nxt_open"] / df["close"] - 1) * 100
df["nxt_close_ret"] = (df["nxt_close"] / df["close"] - 1) * 100
# 量比代理：当日成交量 / 前 5 日均量
df["vol_ma5"] = g["vol"].transform(lambda s: s.shift(1).rolling(5).mean())
df["vr"] = df["vol"] / df["vol_ma5"]
# 前一日涨幅、前5日涨幅
df["prev_pct"] = g["pct_chg"].shift(1)
df["ma5"] = g["close"].transform(lambda s: s.rolling(5).mean())

lu = df[df["is_limit"]].copy()
lu = lu[(lu["close"] >= 4) & (lu["close"] <= 15)].copy()
lu = lu[lu["nxt_open"].notna()].copy()

# 涨停价：T日收盘价就是涨停价（近似）
limit_px = lu["close"]
# 是否一字：当日最低价 == 收盘价（全天未打开）
lu["yizi"] = lu["low"] >= limit_px - 0.005
# 是否"炸过板再回封"：最低价明显低于涨停价
lu["opened"] = lu["low"] < limit_px * 0.97

print("样本 n=%d（4-15元涨停）" % len(lu))
print("一字板(全天未打开)占比: %.1f%%" % (lu["yizi"].mean() * 100))
print("盘中跌破涨停价3%%以上的(有低吸机会)占比: %.1f%%" % (lu["opened"].mean() * 100))

print("\n=== 打板买入(涨停价成交)，次日开盘卖：全部 vs 排除一字 ===")
for name, sub in [("全部", lu), ("排除一字", lu[~lu["yizi"]])]:
    r = sub["nxt_open_ret"].dropna()
    print(f"{name}: n={len(r)} 均值={r.mean():+.2f}% 中位={r.median():+.2f}% 胜率={(r>0).mean()*100:.1f}% "
          f"平均盈利={r[r>0].mean():+.2f}% 平均亏损={r[r<=0].mean():+.2f}%")

# 按板级，排除一字
print("\n=== 排除一字后，按连板数 ===")
sub = lu[~lu["yizi"]]
for st, ss in sub.groupby(sub["lu_streak"].clip(upper=4)):
    r = ss["nxt_open_ret"].dropna()
    print(f"连板{st}: n={len(r):5d} 均值={r.mean():+.2f}% 胜率={(r>0).mean()*100:.1f}% 次日再涨停率={(ss['nxt_close']/ss['close']>=1.098).mean()*100:.1f}%")

# 按换手率分层
print("\n=== 按 T 日换手率分层（排除一字）===")
sub = lu[~lu["yizi"]].copy()
sub["to_bin"] = pd.cut(sub["turnover_rate"], [0, 3, 5, 10, 20, 40, 100])
print(sub.groupby("to_bin", observed=True)["nxt_open_ret"].agg(
    n="count", mean="mean", win=lambda s: (s > 0).mean() * 100).round(2).to_string())

# 按量比分层
print("\n=== 按 T 日量比分层（排除一字）===")
sub["vr_bin"] = pd.cut(sub["vr"], [0, 0.8, 1.2, 1.8, 2.5, 4, 100])
print(sub.groupby("vr_bin", observed=True)["nxt_open_ret"].agg(
    n="count", mean="mean", win=lambda s: (s > 0).mean() * 100).round(2).to_string())

# 按流通市值分层
print("\n=== 按流通市值(亿)分层（排除一字）===")
sub["mv_bin"] = pd.cut(sub["circ_mv"] / 1e4, [0, 30, 60, 100, 200, 500, 100000])
print(sub.groupby("mv_bin", observed=True)["nxt_open_ret"].agg(
    n="count", mean="mean", win=lambda s: (s > 0).mean() * 100).round(2).to_string())

# 按前一日涨幅（低位首板 vs 高位）
print("\n=== 按前一日涨幅分层（排除一字）===")
sub["prev_bin"] = pd.cut(sub["prev_pct"], [-11, 0, 3, 6, 9.8, 11])
print(sub.groupby("prev_bin", observed=True)["nxt_open_ret"].agg(
    n="count", mean="mean", win=lambda s: (s > 0).mean() * 100).round(2).to_string())

# 炸过板（盘中打开）vs 未炸
print("\n=== 炸过板 vs 未炸板（排除一字）===")
for name, ss in sub.groupby(sub["opened"]):
    r = ss["nxt_open_ret"].dropna()
    print(f"{'炸板' if name else '未炸板'}: n={len(r)} 均值={r.mean():+.2f}% 胜率={(r>0).mean()*100:.1f}%")

# 综合组合：首板+排除一字+换手>5+量比>1.5
print("\n=== 组合筛选（排除一字）===")
combos = [
    ("首板 全部", sub[sub["lu_streak"] == 1]),
    ("首板+换手<5%", sub[(sub["lu_streak"] == 1) & (sub["turnover_rate"] < 5)]),
    ("首板+换手5-15%", sub[(sub["lu_streak"] == 1) & (sub["turnover_rate"] >= 5) & (sub["turnover_rate"] <= 15)]),
    ("首板+量比>1.5", sub[(sub["lu_streak"] == 1) & (sub["vr"] > 1.5)]),
    ("首板+流通<60亿", sub[(sub["lu_streak"] == 1) & (sub["circ_mv"] / 1e4 < 60)]),
    ("连板2+", sub[sub["lu_streak"] >= 2]),
]
for name, ss in combos:
    r = ss["nxt_open_ret"].dropna()
    if len(r) == 0:
        continue
    print(f"{name}: n={len(r):5d} 均值={r.mean():+.2f}% 中位={r.median():+.2f}% 胜率={(r>0).mean()*100:.1f}%")
