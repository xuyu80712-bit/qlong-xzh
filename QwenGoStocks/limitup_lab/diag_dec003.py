# -*- coding: utf-8 -*-
"""诊断：核对 DEC-003 窗口样本口径（是否含 T+1 一字板导致胜率虚高）。"""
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
sh = ['touch', 'seal', 'yizi', 'lim', 'open', 'close', 'turnover_rate', 'vr5']
for c in sh:
    df['n_' + c] = g[c].shift(-1)
df['n2_open'] = g['open'].shift(-2)

base = df[df['seal']].copy()
# T+1 是否可成交
nt = base['n_touch'].fillna(False).astype(bool)
ny = base['n_yizi'].fillna(True).astype(bool)
base['ok'] = nt & (~ny) & base['n2_open'].notna()
print('T日封板 %d | T+1触及 %d | T+1一字 %d | 可成交 %d' % (
    len(base), nt.sum(), (nt & ny).sum(), base['ok'].sum()))

for tag, sub in [('可成交(剔T+1一字)', base[base['ok']]), ('含T+1一字(错)', base[nt & base['n2_open'].notna()])]:
    s = sub.copy()
    s['ret'] = (s['n2_open'] / s['n_lim'] - 1) * 100
    s['sealB'] = s['n_seal'].fillna(False).astype(bool)
    for pl, p in [('全价', s), ('4-15元', s[(s['close'] >= 4) & (s['close'] <= 15)])]:
        print('%-16s %-8s n=%5d 胜率%5.1f%% 封板%5.1f%% 期望%+6.2f%%' % (
            tag, pl, len(p), (p.ret > 0).mean() * 100, p.sealB.mean() * 100, p.ret.mean()))
        q = p[(p.turnover_rate <= 8) & (p.vr5 <= 1.5)]
        print('%-16s %-8s [换手<=8 量比<=1.5] n=%5d 胜率%5.1f%% 封板%5.1f%% 期望%+6.2f%%' % (
            '', '', len(q), (q.ret > 0).mean() * 100, q.sealB.mean() * 100, q.ret.mean()))
