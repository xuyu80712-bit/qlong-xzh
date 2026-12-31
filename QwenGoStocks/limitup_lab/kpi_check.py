# -*- coding: utf-8 -*-
"""DEC-003 首份周报：KPI 诚实体检（可成交样本，无前视）。只读。"""
import os, glob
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
df['n_open'] = g['open'].shift(-1)
df['n2_open'] = g['open'].shift(-2)
df['n_touch'] = g['touch'].shift(-1)
df['n_seal'] = g['seal'].shift(-1)
df['n_yizi'] = g['yizi'].shift(-1)
df['n_lim'] = g['lim'].shift(-1)
df['year'] = df['trade_date'].str[:4]

# 窗口A（现行回测口径，无前视）：触及涨停 且 非一字 才能买到，买价=涨停价，卖=次日开盘
A = df[df['touch'] & (~df['yizi']) & df['n_open'].notna()].copy()
A['ret'] = (A['n_open'] / A['lim'] - 1) * 100
A['win'] = A['ret'] > 0
print('=== 窗口A 可成交(触及涨停且非一字) n=%d' % len(A))
print('  全部: 胜率%.1f%% 封板率%.1f%% 期望%+.2f%% 最差%+.2f%%' % (
    A.win.mean() * 100, A.seal.mean() * 100, A.ret.mean(), A.ret.min()))
for to, vr in [(8, 1.5), (5, 1.5), (3, 1.5)]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= vr)]
    print('  换手<=%d 量比<=%.1f: n=%5d 胜率%5.1f%% 封板率%5.1f%% 期望%+6.2f%% 中位%+5.2f%% 最差%+7.2f%% | 亏损>=6%%占比%.1f%%' % (
        to, vr, len(s), s.win.mean() * 100, s.seal.mean() * 100, s.ret.mean(), s.ret.median(),
        s.ret.min(), (s.ret <= -6).mean() * 100))
    print('      分年: %s' % {y: (int((s.year == y).sum()), round((s[s.year == y].win).mean() * 100, 1),
                                 round(float(s[s.year == y].ret.mean()), 2)) for y in ['2024', '2025', '2026']})
    print('      分年封板率: %s' % {y: round(s[s.year == y].seal.mean() * 100, 1) for y in ['2024', '2025', '2026']})

print()
print('=== 区间外事后表现（窗口A, 换手<=8 量比<=1.5） ===')
base = A[(A.turnover_rate <= 8) & (A.vr5 <= 1.5)]
for lo, hi, nm in [(0, 4, '<4元'), (4, 15, '4-15元'), (15, 9999, '>15元')]:
    s = base[(base.close >= lo) & (base.close < hi)]
    print('  %-7s n=%5d 胜率%5.1f%% 封板%5.1f%% 期望%+6.2f%%' % (
        nm, len(s), s.win.mean() * 100, s.seal.mean() * 100, s.ret.mean()))

print()
print('=== 窗口B 字面口径（T日选股→T+1涨停价买→T+2开盘卖, 买日须触及且非一字） ===')
B = df[df['touch'] & (~df['yizi']) & df['n_touch'].fillna(False) & (~df['n_yizi'].fillna(True)) & df['n2_open'].notna()].copy()
B['ret'] = (B['n2_open'] / B['n_lim'] - 1) * 100
B['sealB'] = B['n_seal'].fillna(False).astype(bool)
sB = B[(B.turnover_rate <= 8) & (B.vr5 <= 1.5)]
print('  换手<=8 量比<=1.5: n=%d 胜率%.1f%% 封板%.1f%% 期望%+.2f%%' % (
    len(sB), (sB.ret > 0).mean() * 100, sB.sealB.mean() * 100, sB.ret.mean()))


def mc(sub, label, N=20000, seed=11):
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
            day_r = (len(pick) / 3.0) * (pick / 100).mean()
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
    print('  %-30s 信号日=%3d 日均%5.2f只 | 中位%+7.2f%% 均值%+7.2f%% 正收益概率%5.1f%% 5%%分位%+7.2f%% 最差%+7.2f%%' % (
        label, len(days), sub.groupby('trade_date').size().mean(),
        np.median(o) * 100, o.mean() * 100, (o > 0).mean() * 100, np.percentile(o, 5) * 100, o.min() * 100))


print()
print('=== 蒙特卡洛（窗口A, 20交易日×2万次, 每日<=3只、单票1/3、单日-6%停手、连亏2日空仓1日） ===')
mc(base, '换手<=8 量比<=1.5')
mc(A[(A.turnover_rate <= 5) & (A.vr5 <= 1.5)], '换手<=5 量比<=1.5')
print()
print('=== 蒙特卡洛（窗口B 字面口径, 同一纪律） ===')
mc(sB, '窗口B 换手<=8 量比<=1.5')
