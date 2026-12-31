# -*- coding: utf-8 -*-
"""补：字面考核窗口(T日选股→T+1涨停价买→T+2开盘卖)的月度正收益概率。只读。"""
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
for c in ['touch', 'seal', 'yizi', 'lim', 'open', 'close', 'turnover_rate', 'vr5']:
    df['n_' + c] = g[c].shift(-1)
df['n2_open'] = g['open'].shift(-2)
df['year'] = df['trade_date'].str[:4]

B = df[df['seal'] & df['n_touch'].fillna(False) & (~df['n_yizi'].fillna(True)) & df['n2_open'].notna()].copy()
B['ret'] = (B['n2_open'] / B['n_lim'] - 1) * 100
B['sealB'] = B['n_seal'].fillna(False).astype(bool)
s = B[(B.turnover_rate <= 8) & (B.vr5 <= 1.5)]
print('B窗口 换手<=8 量比<=1.5: n=%d 信号日=%d 日均%.2f只 胜率%.1f%% 封板%.1f%% 期望%+.2f%%' % (
    len(s), s.trade_date.nunique(), s.groupby('trade_date').size().mean(),
    (s.ret > 0).mean() * 100, s.sealB.mean() * 100, s.ret.mean()))
print(' 分年:', {y: (int((s.year == y).sum()), round((s[s.year == y].ret > 0).mean() * 100, 1),
                 round(float(s[s.year == y].ret.mean()), 2)) for y in ['2024', '2025', '2026']})
print(' 日收益分布: 正%%=%.1f 中位%+.2f 5%%分位%+.2f 最差%+.2f' % (
    (s.ret > 0).mean() * 100, s.ret.median(), s.ret.quantile(0.05), s.ret.min()))
for lo, hi, nm in [(0, 4, '<4元'), (4, 15, '4-15元'), (15, 9999, '>15元')]:
    q = B[(B.turnover_rate <= 8) & (B.vr5 <= 1.5) & (B.close >= lo) & (B.close < hi)]
    print(' [B窗口] %-8s n=%5d 胜率%5.1f%% 封板%5.1f%% 期望%+6.2f%%' % (
        nm, len(q), (q.ret > 0).mean() * 100, q.sealB.mean() * 100, q.ret.mean()))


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
    print(' %-34s 中位%+7.2f%% 均值%+7.2f%% 正收益概率%5.1f%% 5%%分位%+7.2f%% 最差%+7.2f%%' % (
        label, np.median(o) * 100, o.mean() * 100, (o > 0).mean() * 100, np.percentile(o, 5) * 100, o.min() * 100))


print()
print('=== B窗口 蒙特卡洛（每日≤3只, 单票1/3, 单日-6%停手, 连亏2日空仓1日, 20交易日×2万次） ===')
mc(s, '换手<=8 量比<=1.5')
s5 = B[(B.turnover_rate <= 3) & (B.vr5 <= 0.8)]
mc(s5, '换手<=3 量比<=0.8')
