# -*- coding: utf-8 -*-
"""GOV-002 复核：窗口改回(T日涨停价买→T+1开盘卖)后的KPI + 自相关修正。只读。"""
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
df['year'] = df['trade_date'].str[:4]

# 窗口A（GOV-002裁定恢复）：T日涨停价买 -> T+1开盘卖；可成交=触及涨停且非一字
A = df[df['touch'] & (~df['yizi']) & df['n_open'].notna()].copy()
A['ret'] = (A['n_open'] / A['lim'] - 1) * 100
A['win'] = A['ret'] > 0
A['big_loss'] = A['ret'] <= -6
A['score'] = (8.0 - A['turnover_rate']).clip(lower=0) * 1.0 + (1.5 - A['vr5']).clip(lower=0) * 6.0

print('=== ① 窗口A KPI体检（可成交={}笔） ==='.format(len(A)))
for to in [3, 5, 8]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= 1.5)]
    print('换手<=%d 量比<=1.5: n=%5d 胜率%5.1f%% 封板率%5.1f%% 期望%+6.2f%% 中位%+5.2f%% 最差%+7.2f%% 亏损>=6%%占比%5.2f%%' % (
        to, len(s), s.win.mean() * 100, s.seal.mean() * 100, s.ret.mean(), s.ret.median(), s.ret.min(),
        s.big_loss.mean() * 100))
    print('    分年 胜率/封板/亏损>=6%:', {y: (round(s[s.year == y].win.mean() * 100, 1),
                                        round(s[s.year == y].seal.mean() * 100, 1),
                                        round(s[s.year == y].big_loss.mean() * 100, 2)) for y in ['2024', '2025', '2026']})

# 纪律模拟器：给定池(按日)，每日至多3只
def run_path(days_pool, order_days, pick_mode='top', seed=None):
    eq = 1.0; streak = 0; skip = False
    for d in order_days:
        if d not in days_pool:
            continue
        if skip:
            skip = False; continue
        arr = days_pool[d]
        if len(arr) == 0:
            continue
        if pick_mode == 'top':
            pick = arr[:3]
        else:
            rng = np.random.default_rng(seed + hash(d) % 10**8)
            pick = rng.choice(arr, size=min(3, len(arr)), replace=False)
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


for to in [3, 5]:
    s = A[(A.turnover_rate <= to) & (A.vr5 <= 1.5)].sort_values(['trade_date', 'score'], ascending=[True, False])
    pool = {d: v['ret'].values for d, v in s.groupby('trade_date')}
    order = sorted(pool.keys())
    # (a) 真实日历月：按真实时间顺序，每日取得分前3
    monthly = {}
    for d in order:
        key = d[:6]
        monthly.setdefault(key, []).append(d)
    mon_rets = []
    for k in sorted(monthly):
        mon_rets.append(run_path(pool, monthly[k], 'top'))
    mr = np.array(mon_rets)
    print()
    print('=== ② 换手<=%d 真实日历月（%d个月, 每日按得分取前3, 全纪律） ===' % (to, len(mr)))
    print('  月度收益: 均值%+.2f%% 中位%+.2f%% 最差%+.2f%% 5%%分位%+.2f%% 正收益月占比%.1f%%' % (
        mr.mean() * 100, np.median(mr) * 100, mr.min() * 100, np.percentile(mr, 5) * 100, (mr > 0).mean() * 100))
    print('  正收益月 %d / %d；月度明细(前12): %s' % (
        (mr > 0).sum(), len(mr), [round(x * 100, 1) for x in mr[:12]]))
    # (b) 块抽样：连续20交易日块 ×2万
    rng = np.random.default_rng(11)
    n = len(order); boot = []
    for _ in range(20000):
        start = rng.integers(0, max(1, n - 20))
        blk = order[start:start + 20]
        boot.append(run_path(pool, blk, 'top'))
    b = np.array(boot)
    print('  块抽样(连续20交易日, 2万次): 中位%+.2f%% 均值%+.2f%% 正收益概率%.1f%% 5%%分位%+.2f%% 最差%+.2f%%' % (
        np.median(b) * 100, b.mean() * 100, (b > 0).mean() * 100, np.percentile(b, 5) * 100, b.min() * 100))
    # (c) 独立抽样(原方法) + 压力测试
    days = list(pool.keys())
    for fill, slip, lab in [(1.0, 0.0, '理想100%/0'), (0.8, 1.0, '80%/1%'), (0.6, 1.5, '60%/1.5%')]:
        rng2 = np.random.default_rng(7); out = []
        for _ in range(20000):
            idx = rng2.integers(0, len(days), 20)
            eq = 1.0; streak = 0; skip = False
            for j in idx:
                if skip:
                    skip = False; continue
                arr = pool[days[j]]
                pick = rng2.choice(arr, size=min(3, len(arr)), replace=False)
                m = rng2.random(len(pick)) < fill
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
        print('  独立抽样 %-12s 中位%+7.2f%% 正收益概率%5.1f%% 5%%分位%+7.2f%%' % (
            lab, np.median(o) * 100, (o > 0).mean() * 100, np.percentile(o, 5) * 100))
