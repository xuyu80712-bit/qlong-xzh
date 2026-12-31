# -*- coding: utf-8 -*-
"""DEC-003 首份周报数据：只读统计，不改任何原始数据。"""
import os, glob, json
import pandas as pd, numpy as np

RAW = 'G:/qlong-xzh/var/factor_cache/raw'
files = sorted(glob.glob(os.path.join(RAW, '*.parquet')))
df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
df['trade_date'] = df['trade_date'].astype(str).str.replace('-', '').str[:8]
df = df.sort_values(['ts_code', 'trade_date']).reset_index(drop=True)

code = df['ts_code'].astype(str)
df['mb'] = ~code.str.startswith(('300', '301', '688', '689', '8', '4', '9'))
df['lim'] = (df['pre_close'] * 1.1).round(2)
df['touch'] = (df['high'] >= df['lim'] - 0.005) & df['mb']
df['seal'] = (df['close'] >= df['lim'] - 0.005) & df['mb']
df['yizi'] = df['seal'] & (df['open'] >= df['lim'] - 0.005) & (df['low'] >= df['lim'] - 0.005)
df['vr5'] = df.groupby('ts_code', sort=False)['vol'].transform(lambda s: s / s.shift(1).rolling(5).mean())

g = df.groupby('ts_code', sort=False)
for c in ['touch', 'seal', 'yizi', 'lim', 'open', 'high', 'low', 'close', 'turnover_rate', 'vr5', 'trade_date']:
    df['n_' + c] = g[c].shift(-1)
df['n2_open'] = g['open'].shift(-2)

b = df[df['seal'] & df['n_touch'].astype(float).fillna(0).astype(bool)
       & (~df['n_yizi'].astype(float).fillna(1).astype(bool)) & df['n2_open'].notna()].copy()
b['ret'] = (b['n2_open'] / b['n_lim'] - 1) * 100          # T+1涨停价买 -> T+2开盘卖
b['sealB'] = b['n_seal'].astype(float).fillna(0).astype(bool)
b['year'] = b['trade_date'].str[:4]
print('=== 可成交样本(DEC-003窗口) n=%d 胜率%.1f%% 封板率%.1f%% 期望%+.2f%%' % (
    len(b), (b.ret > 0).mean() * 100, b.sealB.mean() * 100, b.ret.mean()))
print('年份分布:', b.year.value_counts().sort_index().to_dict())


def rep(s, label):
    if len(s) < 20:
        print('%-34s n=%5d (样本不足)' % (label, len(s))); return
    print('%-34s n=%5d 胜率%5.1f%% 封板%5.1f%% 期望%+6.2f%% 中位%+5.2f%% 5%%分位%+6.2f%% 最差%+7.2f%%' % (
        label, len(s), (s.ret > 0).mean() * 100, s.sealB.mean() * 100, s.ret.mean(),
        s.ret.median(), s.ret.quantile(0.05), s.ret.min()))
    print('%-34s 分年胜率 %s | 分年期望 %s' % ('', {
        y: round((s[s.year == y].ret > 0).mean() * 100, 1) for y in ['2024', '2025', '2026']},
        {y: round(float(s[s.year == y].ret.mean()), 2) for y in ['2024', '2025', '2026']}))
    print('%-34s 封住档均值%+.2f%% 胜率%.1f%% | 炸板档均值%+.2f%%' % (
        '', s[s.sealB].ret.mean(), (s[s.sealB].ret > 0).mean() * 100, s[~s.sealB].ret.mean()))


print()
print('--- A. v1规则放在DEC-003窗口(信号日特征) ---')
rep(b[(b.turnover_rate <= 8) & (b.vr5 <= 1.5)], 'T日 换手<=8 量比<=1.5')
rep(b[(b.turnover_rate <= 3) & (b.vr5 <= 0.8)], 'T日 换手<=3 量比<=0.8')

print()
print('--- B. v2规则(买入当日特征,盘中可观测) ---')
rep(b[(b.n_turnover_rate <= 8) & (b.n_vr5 <= 1.5)], 'T+1日 换手<=8 量比<=1.5')
rep(b[(b.n_turnover_rate <= 5) & (b.n_vr5 <= 1.0)], 'T+1日 换手<=5 量比<=1.0')
rep(b[(b.n_turnover_rate <= 3) & (b.n_vr5 <= 0.8)], 'T+1日 换手<=3 量比<=0.8')

print()
print('--- C. 4-15元区间外对照 ---')
zone = pd.cut(b['close'], [0, 4, 15, 1000], labels=['<4元', '4-15元', '>15元'])
for lab in ['<4元', '4-15元', '>15元']:
    s = b[zone == lab]
    print('%-8s n=%5d 胜率%5.1f%% 封板%5.1f%% 期望%+6.2f%%' % (
        lab, len(s), (s.ret > 0).mean() * 100, s.sealB.mean() * 100, s.ret.mean()))
zone2 = pd.cut(b[(b.n_turnover_rate <= 8) & (b.n_vr5 <= 1.5)]['close'], [0, 4, 15, 1000], labels=['<4元', '4-15元', '>15元'])
s2 = b[(b.n_turnover_rate <= 8) & (b.n_vr5 <= 1.5)]
for lab in ['<4元', '4-15元', '>15元']:
    s = s2[zone2 == lab]
    print('[v2规则内] %-8s n=%5d 胜率%5.1f%% 期望%+6.2f%%' % (
        lab, len(s), (s.ret > 0).mean() * 100, s.ret.mean()))

print()
print('--- D. 蒙卡：月度正收益概率(v2主规则 换手<=8 量比<=1.5) ---')
for nm, sub in [('v2主规则', s2), ('v2收紧', b[(b.n_turnover_rate <= 5) & (b.n_vr5 <= 1.0)])]:
    pool = {d: v['ret'].values for d, v in sub.groupby('trade_date')}
    days = list(pool.keys())
    rng = np.random.default_rng(7); N = 20000
    mr = []; trig = 0
    for i in range(N):
        idx = rng.integers(0, len(days), 20)
        eq = 1.0; streak = 0; skip = False; hit = False
        for j in idx:
            if skip:
                skip = False; continue
            arr = pool[days[j]]; k = min(3, len(arr))
            pick = rng.choice(arr, size=k, replace=False)
            day_r = (k / 3.0) * (pick / 100).mean()
            if day_r <= -0.06:
                day_r = -0.06; hit = True
            eq *= (1 + day_r)
            if day_r <= -0.06:
                skip = True; streak = 0
            elif day_r < 0:
                streak += 1
                if streak >= 2:
                    skip = True; streak = 0
            else:
                streak = 0
        mr.append(eq - 1)
        if hit: trig += 1
    mr = np.array(mr)
    print('%s 信号日=%d 日均只数=%.2f | 月收益中位%+.2f%% 均值%+.2f%% 正收益概率%.1f%% 5%%分位%+.2f%% 最差%+.2f%% 月内触发过停手%.1f%%' % (
        nm, len(days), sub.groupby('trade_date').size().mean(), np.median(mr) * 100, mr.mean() * 100,
        (mr > 0).mean() * 100, np.percentile(mr, 5) * 100, mr.min() * 100, trig / N * 100))

print()
print('--- E. 12-31 档案：DEC-003 口径名单 ---')
arc = json.load(open('G:/qlong-xzh/var/limitup_archive/2026-12-31.json', encoding='utf-8'))
rows = arc['rows']
print('档案涨停数 %d' % len(rows))
cand = []
for r in rows:
    c = str(r['code'])
    if c[:3] in ('300', '301', '688', '689') or c[0] in ('8', '4', '9'):
        continue
    nm = str(r.get('name', ''))
    if 'ST' in nm or '退' in nm:
        continue
    to = r.get('turnover_pct'); vr = r.get('vol_ratio')
    ft = str(r.get('first_seal_time', ''))
    seal_amt = r.get('seal_amount_yi') or 0
    amt = r.get('amount_yi') or 0
    sealr = (seal_amt / amt * 100) if amt else 0
    price = float(r.get('price', 0))
    if to is None or vr is None:
        continue
    tag = '区间外' if (price < 4 or price > 15) else '区间内'
    cand.append(dict(code=c, name=nm, price=price, limit=round(price * 1.1, 2), to=float(to), vr=float(vr),
                     sealr=sealr, ft=ft, seal=seal_amt, stage=r.get('board_stage'), tag=tag,
                     ind=r.get('sw_industry', ''), yizi=(ft.startswith('09:25'))))
print('主板非ST候选 %d 只' % len(cand))
for c in sorted(cand, key=lambda x: (x['to'], x['vr'])):
    print('%-7s %-6s %6.2f->%6.2f 换手%5.2f 量比%5.2f 封成比%6.1f%% 首封%-8s %s 一字%s %s %s' % (
        c['code'], c['name'], c['price'], c['limit'], c['to'], c['vr'], c['sealr'], c['ft'],
        c['stage'], c['yizi'], c['tag'], c['ind']))
hit = [c for c in cand if not c['yizi'] and c['to'] <= 8 and c['vr'] <= 1.5]
print('v1硬过滤(换手<=8 量比<=1.5 非一字) 命中 %d 只:' % len(hit))
for c in hit:
    score = (8 - c['to']) * 1 + (1.5 - c['vr']) * 6 + min(c['sealr'], 40) * 0.25 + (1 if '首板' in str(c['stage']) else 0)
    print('  %s %s 打板价%.2f 换手%.2f 量比%.2f 封成比%.1f 得分%.2f %s' % (
        c['code'], c['name'], c['limit'], c['to'], c['vr'], c['sealr'], score, c['tag']))
