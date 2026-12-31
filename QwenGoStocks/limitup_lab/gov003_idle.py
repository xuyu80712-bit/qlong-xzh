# -*- coding: utf-8 -*-
"""GOV-003 必答②：3%档日均信号只数、资金空置率、对月度收益的影响。只读。"""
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
df['n_open'] = df.groupby('ts_code', sort=False)['open'].shift(-1)
df['year'] = df['trade_date'].str[:4]

A = df[df['touch'] & (~df['yizi']) & df['n_open'].notna()].copy()
A['ret'] = (A['n_open'] / A['lim'] - 1) * 100
A['win'] = A['ret'] > 0
A['big_loss'] = A['ret'] <= -6
A['score'] = (8.0 - A['turnover_rate']).clip(lower=0) * 1.0 + (1.5 - A['vr5']).clip(lower=0) * 6.0

print('=== ① 每日信号只数分布（3%档：换手<=3 且 量比<=1.5） ===')
for to in [3, 5, 8]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= 1.5)].sort_values(['trade_date', 'score'], ascending=[True, False])
    cnt = s.groupby('trade_date').size()
    all_days = sorted(A['trade_date'].unique())
    cnt = cnt.reindex(all_days, fill_value=0)
    # 每日满额仓位 = 3只。资金占用 = min(n,3)/3
    used = np.minimum(cnt.values, 3) / 3.0
    idle = 1 - used
    empty = (cnt.values == 0)
    under3 = (cnt.values < 3)
    print('换手<=%d 档: 交易日%d 有信号日%d(%.1f%%) 零信号日%d(%.1f%%) 不足3只日%d(%.1f%%)' % (
        to, len(cnt), (cnt > 0).sum(), (cnt > 0).mean() * 100,
        empty.sum(), empty.mean() * 100, under3.sum(), under3.mean() * 100))
    print('    日均信号 %.2f 只 | 日均信号(有信号日) %.2f 只 | 资金占用均值 %.1f%% | 空置率均值 %.1f%%' % (
        cnt.mean(), cnt[cnt > 0].mean(), used.mean() * 100, idle.mean() * 100))
    print('    只数分布: 0只%d日, 1只%d日, 2只%d日, >=3只%d日' % (
        (cnt == 0).sum(), (cnt == 1).sum(), (cnt == 2).sum(), (cnt >= 3).sum()))
    print('    分年 空置率: 2024 %.1f%% | 2025 %.1f%% | 2026 %.1f%%' % tuple(
        (1 - np.minimum(cnt[cnt.index.str[:4] == y].values, 3) / 3.0).mean() * 100 for y in ['2024', '2025', '2026']))
    print()


def run_month(pool, order_days):
    eq = 1.0; streak = 0; skip = False
    for d in order_days:
        if d not in pool:
            continue
        if skip:
            skip = False; continue
        arr = pool[d]
        if len(arr) == 0:
            continue
        pick = arr[:3]
        day_r = (len(pick) / 3.0) * (np.mean(pick) / 100.0)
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
    return eq - 1


print('=== ② 月度收益影响（真实日历月36个月） ===')
for to in [3, 5, 8]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= 1.5)].sort_values(['trade_date', 'score'], ascending=[True, False])
    pool = {d: v['ret'].values for d, v in s.groupby('trade_date')}
    order = sorted(pool.keys())
    monthly = {}
    for d in order:
        monthly.setdefault(d[:6], []).append(d)
    rets = np.array([run_month(pool, monthly[k]) for k in sorted(monthly)])
    # 对照：不设"不足3只就留现金"假设，改为每日仍满仓3只（缺信号时用当日该档全部样本均值填充？不可，故改为每日用满额3只的均值口径）
    print('换手<=%d: 36月 均值%+.2f%% 中位%+.2f%% 最差%+.2f%% 5%%分位%+.2f%% 正收益%d/36' % (
        to, rets.mean() * 100, np.median(rets) * 100, rets.min() * 100, np.percentile(rets, 5) * 100, (rets > 0).sum()))


print()
print('=== ③ 空置率的代价：3%档 vs 满仓假设（不限制只数上限时的收益对比） ===')
s3 = A[(A.turnover_rate <= 3) & (A.vr5 <= 1.5)].sort_values(['trade_date', 'score'], ascending=[True, False])
pool3 = {d: v['ret'].values for d, v in s3.groupby('trade_date')}
order3 = sorted(pool3.keys())
monthly = {}
for d in order3:
    monthly.setdefault(d[:6], []).append(d)
# 实际：只用前3只且不足3只留现金
actual = []
# 对照：每日取该档全部信号（不截断到3只），按均值×1/3权重（即满仓3份分给全部信号）
full = []
for k in sorted(monthly):
    actual.append(run_month(pool3, monthly[k]))
    eq = 1.0; streak = 0; skip = False
    for d in monthly[k]:
        arr = pool3[d]
        n = len(arr)
        # 3份资金平均分配给 n 只（同花顺等权，总仓位恒为 1.0）
        w = min(n, 3)
        pick = arr[:3] if n >= 3 else arr
        day_r = (w / 3.0) * (np.mean(pick) / 100.0) * (3.0 / max(w, 1)) if n >= 3 else (n / 3.0) * (np.mean(arr) / 3.0) * 3.0 / 3.0
        # 简化：若 n<3，则把 1/3 仓位分成 n 份，总占用 n/3，平均每只 = mean(arr)
        day_r = (n if n < 3 else 3) / 3.0 * (np.mean(arr) / 100.0)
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
    full.append(eq - 1)
a = np.array(actual); f = np.array(full)
print('实际(前3只, 不足3只留现金): 均值%+.2f%% 中位%+.2f%% 最差%+.2f%% 正收益%d/36' % (
    a.mean() * 100, np.median(a) * 100, a.min() * 100, (a > 0).sum()))
print('对照(信号全用, 总仓恒定):  均值%+.2f%% 中位%+.2f%% 最差%+.2f%% 正收益%d/36' % (
    f.mean() * 100, np.median(f) * 100, f.min() * 100, (f > 0).sum()))
print('差(实际-对照) 均值 %+.2f pct' % ((a.mean() - f.mean()) * 100))

print()
print('=== ④ 零信号日复盘（3%档） ===')
s3all = A[(A.turnover_rate <= 3) & (A.vr5 <= 1.5)]
days_with = set(s3all['trade_date'].unique())
alld = sorted(A['trade_date'].unique())
zeros = [d for d in alld if d not in days_with]
print('零信号日共 %d 个，占 %.1f%%，集中在: %s' % (len(zeros), len(zeros) / len(alld) * 100, ', '.join(zeros[:12])))
