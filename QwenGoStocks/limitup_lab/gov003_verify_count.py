# -*- coding: utf-8 -*-
"""核对"日均信号只数"在不同口径下的取值，定位2.2与4.72的差异。只读。"""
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
A['score'] = (8.0 - A['turnover_rate']).clip(lower=0) * 1.0 + (1.5 - A['vr5']).clip(lower=0) * 6.0

for to in [3, 5, 8]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= 1.5)]
    cnt = s.groupby('trade_date').size().reindex(sorted(A['trade_date'].unique()), fill_value=0)
    print('换手<=%d: 全期日均%.2f 有信号日均%.2f 2024日均%.2f 2025日均%.2f 2026日均%.2f' % (
        to, cnt.mean(), cnt[cnt > 0].mean(),
        cnt[cnt.index.str[:4] == '2024'].mean(), cnt[cnt.index.str[:4] == '2025'].mean(),
        cnt[cnt.index.str[:4] == '2026'].mean()))

s3 = A[(A.turnover_rate <= 3) & (A.vr5 <= 1.5)].copy()
s3['in_range'] = s3['close'].between(4, 15)
allD = sorted(A['trade_date'].unique())
c_in = s3[s3.in_range].groupby('trade_date').size().reindex(allD, fill_value=0)
print('换手<=3 + 收盘价4-15元: 日均%.2f 有信号日均%.2f' % (c_in.mean(), c_in[c_in > 0].mean()))

# 若再要求 封成比等其它条件
print()
print('每日(2026-12)信号只数明细:')
c_m = s3[s3['trade_date'].str[:6] == '202612'].groupby('trade_date').size()
print(dict(c_m))
print()
print('2026年3%档: 日均%.2f 零信号日%d/%d' % (
    c_in[c_in.index.str[:4] == '2026'].mean(),
    (s3[s3.year == '2026'].groupby('trade_date').size().reindex(sorted(A[A.year == '2026']['trade_date'].unique()), fill_value=0) == 0).sum(),
    len(A[A.year == '2026']['trade_date'].unique())))
