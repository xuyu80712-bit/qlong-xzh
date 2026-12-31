# -*- coding: utf-8 -*-
"""GOV-003 补充：3%档+4-15元（可买清单实际池）的压力测试与自相关修正。只读。"""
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
A = df[df['touch'] & (~df['yizi']) & df['n_open'].notna()].copy()
A['ret'] = (A['n_open'] / A['lim'] - 1) * 100
A['score'] = (8.0 - A['turnover_rate']).clip(lower=0) * 1.0 + (1.5 - A['vr5']).clip(lower=0) * 6.0
A['in_range'] = A['close'].between(4, 15)

S = A[(A.turnover_rate <= 3) & (A.vr5 <= 1.5) & A.in_range].sort_values(['trade_date', 'score'], ascending=[True, False])
pool = {d: v['ret'].values for d, v in S.groupby('trade_date')}
days = sorted(pool.keys())
print('可买池(3%档+4-15元): 信号{}笔, 有信号日{}, 总交易日{}'.format(len(S), len(days), A['trade_date'].nunique()))


def sim(fill, slip, n_iter=20000, seed=7):
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(n_iter):
        idx = rng.integers(0, len(days), 20)
        eq = 1.0; streak = 0; skip = False
        for j in idx:
            if skip:
                skip = False; continue
            arr = pool[days[j]]
            pick = rng.choice(arr, size=min(3, len(arr)), replace=False)
            m = rng.random(len(pick)) < fill
            if m.sum() == 0:
                continue
            r = (pick[m] - slip) / 100.0
            day_r = (m.sum() / 3.0) * r.mean()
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
    return np.median(o) * 100, (o > 0).mean() * 100, np.percentile(o, 5) * 100, o.min() * 100


print()
print('=== 压力测试（独立抽样2万次×20交易日）· 可买池 ===')
for fill, slip, lab in [(1.0, 0.0, '理想100%/0'), (0.8, 1.0, '80%/1%'), (0.6, 1.5, '60%/1.5%')]:
    med, ppos, p5, mn = sim(fill, slip)
    print('%-12s 中位%+7.2f%% 正收益概率%5.1f%% 5%%分位%+7.2f%% 最差%+7.2f%%' % (lab, med, ppos, p5, mn))

# 块抽样：连续20交易日块
order = sorted(A['trade_date'].unique())
rng = np.random.default_rng(11)
boot = []
for _ in range(20000):
    start = rng.integers(0, max(1, len(order) - 20))
    blk = order[start:start + 20]
    eq = 1.0; streak = 0; skip = False
    for d in blk:
        if d not in pool:
            continue
        if skip:
            skip = False; continue
        arr = pool[d]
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
    boot.append(eq - 1)
b = np.array(boot)
print()
print('块抽样(连续20日) 中位%+.2f%% 均值%+.2f%% 正收益概率%.1f%% 5%%分位%+.2f%% 最差%+.2f%%' % (
    np.median(b) * 100, b.mean() * 100, (b > 0).mean() * 100, np.percentile(b, 5) * 100, b.min() * 100))
