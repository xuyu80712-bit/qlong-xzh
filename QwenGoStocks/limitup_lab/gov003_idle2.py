# -*- coding: utf-8 -*-
"""GOV-003 必答②：3%档（含4-15元可交易范围）日均信号、资金空置率、月度收益影响。只读。"""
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
A['in_range'] = A['close'].between(4, 15)

allD = sorted(A['trade_date'].unique())

print('=== 3%档 含/不含 4-15 元过滤 对比 ===')
for lab, mask in [('3%档全池', (A.turnover_rate <= 3) & (A.vr5 <= 1.5)),
                  ('3%档+4-15元', (A.turnover_rate <= 3) & (A.vr5 <= 1.5) & A.in_range),
                  ('5%档+4-15元', (A.turnover_rate <= 5) & (A.vr5 <= 1.5) & A.in_range),
                  ('8%档+4-15元', (A.turnover_rate <= 8) & (A.vr5 <= 1.5) & A.in_range)]:
    s = A[mask]
    cnt = s.groupby('trade_date').size().reindex(allD, fill_value=0)
    used = np.minimum(cnt.values, 3) / 3.0
    print('%-12s n=%5d 日均%.2f只 有信号日均%.2f只 零信号日%d(%.1f%%) 不足3只日%d(%.1f%%) 资金占用%.1f%% 空置%.1f%%' % (
        lab, len(s), cnt.mean(), cnt[cnt > 0].mean(),
        (cnt == 0).sum(), (cnt == 0).mean() * 100,
        (cnt < 3).sum(), (cnt < 3).mean() * 100,
        used.mean() * 100, (1 - used.mean()) * 100))
    print('              胜率%.1f%% 期望%+.2f%% 亏损>=6%%占比%.2f%% | 分年空置: ' % (
        s.win.mean() * 100, s.ret.mean(), s.big_loss.mean() * 100), end='')
    print(' '.join('%s %.1f%%' % (y, (1 - np.minimum(cnt[cnt.index.str[:4] == y].values, 3) / 3.0).mean() * 100)
                  for y in ['2024', '2025', '2026']))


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


print()
print('=== 月度收益（真实36个日历月，纪律完整） ===')
for lab, mask in [('3%档全池', (A.turnover_rate <= 3) & (A.vr5 <= 1.5)),
                  ('3%档+4-15元', (A.turnover_rate <= 3) & (A.vr5 <= 1.5) & A.in_range),
                  ('5%档+4-15元', (A.turnover_rate <= 5) & (A.vr5 <= 1.5) & A.in_range),
                  ('8%档+4-15元', (A.turnover_rate <= 8) & (A.vr5 <= 1.5) & A.in_range)]:
    s = A[mask].sort_values(['trade_date', 'score'], ascending=[True, False])
    pool = {d: v['ret'].values for d, v in s.groupby('trade_date')}
    monthly = {}
    for d in sorted(pool):
        monthly.setdefault(d[:6], []).append(d)
    rets = np.array([run_month(pool, monthly[k]) for k in sorted(monthly)])
    print('%-12s 均值%+.2f%% 中位%+.2f%% 最差%+.2f%% 5%%分位%+.2f%% 正收益%d/%d' % (
        lab, rets.mean() * 100, np.median(rets) * 100, rets.min() * 100,
        np.percentile(rets, 5) * 100, (rets > 0).sum(), len(rets)))

print()
print('=== 空置率对收益的拖累：3%档+4-15元 ===')
s = A[(A.turnover_rate <= 3) & (A.vr5 <= 1.5) & A.in_range].sort_values(['trade_date', 'score'], ascending=[True, False])
pool = {d: v['ret'].values for d, v in s.groupby('trade_date')}
monthly = {}
for d in sorted(pool):
    monthly.setdefault(d[:6], []).append(d)
act, ideal = [], []
for k in sorted(monthly):
    act.append(run_month(pool, monthly[k]))
    # 理想满仓：每日按 3 只满仓（若不足 3 只，按当日实际只数但仓位放大到 1.0 的假设——仅作上限测算）
    eq = 1.0; streak = 0; skip = False
    for d in monthly[k]:
        arr = pool[d]; n = len(arr)
        pick = arr[:3]
        day_r = (np.mean(pick) / 100.0) * 1.0   # 满仓假设：资金全额占用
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
    ideal.append(eq - 1)
a = np.array(act); i = np.array(ideal)
print('实际(不足3只留现金) 均值%+.2f%% 中位%+.2f%% 最差%+.2f%%' % (a.mean() * 100, np.median(a) * 100, a.min() * 100))
print('满仓(资金全额占用) 均值%+.2f%% 中位%+.2f%% 最差%+.2f%%' % (i.mean() * 100, np.median(i) * 100, i.min() * 100))
print('空置代价 均值 %+.2f pct / 中位 %+.2f pct' % ((a.mean() - i.mean()) * 100, (np.median(a) - np.median(i)) * 100))
print()
print('零信号日（3%档+4-15元）共 %d 个，占 %.1f%%' % (
    sum(1 for d in allD if d not in pool), (1 - len(pool) / len(allD)) * 100))
