# -*- coding: utf-8 -*-
"""DEC-003 周报定稿数据：只读统计。"""
import os, glob, json
import pandas as pd, numpy as np

RAW = 'G:/qlong-xzh/var/factor_cache/raw'
df = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(RAW, '*.parquet')))], ignore_index=True)
df['trade_date'] = df['trade_date'].astype(str).str.replace('-', '').str[:8]
df = df.sort_values(['ts_code', 'trade_date']).reset_index(drop=True)
code = df['ts_code'].astype(str)
df['mb'] = ~code.str.startswith(('300', '301', '688', '689', '8', '4', '9'))
df['lim'] = (df['pre_close'] * 1.1).round(2)
df['touch'] = ((df['high'] >= df['lim'] - 0.005) & df['mb']).astype(bool)
df['seal'] = ((df['close'] >= df['lim'] - 0.005) & df['mb']).astype(bool)
df['yizi'] = (df['seal'] & (df['open'] >= df['lim'] - 0.005) & (df['low'] >= df['lim'] - 0.005)).astype(bool)
df['vr5'] = df.groupby('ts_code', sort=False)['vol'].transform(lambda s: s / s.shift(1).rolling(5).mean())
g = df.groupby('ts_code', sort=False)
for c in ['touch', 'seal', 'yizi', 'lim', 'open', 'close', 'turnover_rate', 'vr5', 'high']:
    df['n_' + c] = g[c].shift(-1)
df['n2_open'] = g['open'].shift(-2)
df['year'] = df['trade_date'].str[:4]

# ---------- 窗口A：封板日涨停价买入 -> 次日开盘卖（订单原文口径对应） ----------
A = df[df['seal'] & (~df['yizi']) & df['n_open'].notna()].copy()
A['ret'] = (A['n_open'] / A['lim'] - 1) * 100
A['sealA'] = True
print('=== 窗口A 可成交(封板且非一字) n=%d 胜率%.1f%% 期望%+.2f%%' % (len(A), (A.ret > 0).mean() * 100, A.ret.mean()))
for to in [3, 5, 8]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= 1.5)]
    print(' 换手<=%d 量比<=1.5: n=%5d 胜率%5.1f%% 期望%+5.2f%% 中位%+5.2f%% 5%%分位%+6.2f%% 最差%+7.2f%% | 分年 %s' % (
        to, len(s), (s.ret > 0).mean() * 100, s.ret.mean(), s.ret.median(), s.ret.quantile(0.05), s.ret.min(),
        {y: (int((s.year == y).sum()), round((s[s.year == y].ret > 0).mean() * 100, 1),
             round(float(s[s.year == y].ret.mean()), 2)) for y in ['2024', '2025', '2026']}))

# ---------- 区间外事后表现（窗口A, 换手<=8 量比<=1.5） ----------
print()
print('=== 区间外事后表现（窗口A, 换手<=8 量比<=1.5, 可成交） ===')
base = A[(A.turnover_rate <= 8) & (A.vr5 <= 1.5)]
for lo, hi, nm in [(0, 4, '<4元'), (4, 15, '4-15元'), (15, 9999, '>15元')]:
    s = base[(base.close >= lo) & (base.close < hi)]
    print(' %-8s n=%5d 胜率%5.1f%% 期望%+6.2f%% 中位%+5.2f%%' % (
        nm, len(s), (s.ret > 0).mean() * 100, s.ret.mean(), s.ret.median()))

# ---------- 窗口B：DEC-003字面口径（T日选股 -> T+1涨停价买 -> T+2开盘卖） ----------
print()
print('=== 窗口B 字面口径（T日档案选股, T+1涨停价买, T+2开盘卖） ===')
B = df[df['seal'] & df['n_touch'].fillna(False) & (~df['n_yizi'].fillna(True)) & df['n2_open'].notna()].copy()
B['ret'] = (B['n2_open'] / B['n_lim'] - 1) * 100
B['sealB'] = B['n_seal'].fillna(False).astype(bool)
q = B[(B.turnover_rate <= 8) & (B.vr5 <= 1.5)]
q15 = q[(q.close >= 4) & (q.close <= 15)]
print(' 全部可成交 n=%d 胜率%.1f%% 封板%.1f%% 期望%+.2f%%' % (len(B), (B.ret > 0).mean() * 100, B.sealB.mean() * 100, B.ret.mean()))
print(' 换手<=8 量比<=1.5(全价) n=%d 胜率%.1f%% 封板%.1f%% 期望%+.2f%%' % (len(q), (q.ret > 0).mean() * 100, q.sealB.mean() * 100, q.ret.mean()))
print(' 换手<=8 量比<=1.5(4-15元) n=%d 胜率%.1f%% 封板%.1f%% 期望%+.2f%% 封住档均值%+.2f%%' % (
    len(q15), (q15.ret > 0).mean() * 100, q15.sealB.mean() * 100, q15.ret.mean(), q15[q15.sealB].ret.mean()))


def mc(sub, label, N=20000, fill=1.0, slip=0.0, seed=11):
    """按仓位纪律蒙特卡洛：每日最多3只、单票1/3、单日亏6%停手、连亏2日空仓1日。"""
    pool = {d: v['ret'].values for d, v in sub.groupby('trade_date')}
    days = list(pool.keys())
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(N):
        idx = rng.integers(0, len(days), 20)
        eq = 1.0; streak = 0; skip = False
        for j in idx:
            if skip:
                skip = False; continue
            arr = pool[days[j]]
            pick = rng.choice(arr, size=min(3, len(arr)), replace=False)
            # 成交率：逐只伯努利，未成交则资金空置
            filled = rng.random(len(pick)) < fill
            if filled.sum() == 0:
                continue
            r = (pick[filled] - slip) / 100.0
            day_r = (filled.sum() / 3.0) * r.mean()
            if day_r <= -0.06:
                day_r = -0.06
            eq *= (1 + day_r)
            if day_r <= -0.06:
                skip = True; streak = 0
            elif day_r < 0:
                streak += 1
                if streak >= 2:
                    skip = True; streak = 0
            else:
                streak = 0
        out.append(eq - 1)
    o = np.array(out)
    print(' %-42s 月收益中位%+7.2f%% 均值%+7.2f%% 正收益概率%5.1f%% 5%%分位%+7.2f%% 最差%+7.2f%%' % (
        label, np.median(o) * 100, o.mean() * 100, (o > 0).mean() * 100, np.percentile(o, 5) * 100, o.min() * 100))
    return o


print()
print('=== 蒙特卡洛：月度正收益概率（窗口A, 换手<=8 量比<=1.5, 可成交） ===')
s = A[(A.turnover_rate <= 8) & (A.vr5 <= 1.5)]
print(' 信号日=%d 日均只数=%.2f 有信号交易日占比=%.0f%%' % (
    s.trade_date.nunique(), s.groupby('trade_date').size().mean(), s.trade_date.nunique() / df.trade_date.nunique() * 100))
mc(s, '理想成交 100%/滑点0')
mc(s, '成交率80% 滑点1%', fill=0.8, slip=1.0)
mc(s, '成交率60% 滑点1.5%', fill=0.6, slip=1.5)
s5 = A[(A.turnover_rate <= 5) & (A.vr5 <= 1.5)]
print()
print('=== 蒙特卡洛：收紧版 换手<=5 (信号日=%d 日均%.2f只) ===' % (s5.trade_date.nunique(), s5.groupby('trade_date').size().mean()))
mc(s5, '理想成交 100%/滑点0')
mc(s5, '成交率80% 滑点1%', fill=0.8, slip=1.0)
mc(s5, '成交率60% 滑点1.5%', fill=0.6, slip=1.5)
