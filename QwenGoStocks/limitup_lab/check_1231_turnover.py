# -*- coding: utf-8 -*-
"""核对 2026-12-31 档案换手分布（只读）。"""
import json

a = json.load(open('G:/qlong-xzh/var/limitup_archive/2026-12-31.json', encoding='utf-8'))
rows = a['rows']


def mb(c):
    return c.startswith(('600', '601', '603', '605', '000', '001', '002', '003'))


print('涨停总数', len(rows))
low = [r for r in rows if r.get('turnover_pct') is not None and r['turnover_pct'] <= 3.0]
print('换手<=3% 共', len(low), '只:')
for r in sorted(low, key=lambda x: x['turnover_pct']):
    print('  {} {} 收{:.2f} 换手{:.2f} 量比{:.2f} 首封{} 主板{} 一字{} {}'.format(
        r['code'], r['name'], r['price'], r['turnover_pct'], r['vol_ratio'], r.get('first_seal_time'),
        mb(r['code']), str(r.get('first_seal_time', '')).startswith('09:25'), r.get('board_stage')))

print()
for to in [1.0, 2.0, 3.0, 3.5, 4.0, 5.0, 8.0]:
    hit = [r for r in rows if mb(r['code']) and r['chg_pct'] >= 9.5 and 'ST' not in r['name']
           and r['turnover_pct'] <= to and r['vol_ratio'] <= 1.5
           and not str(r.get('first_seal_time', '')).startswith('09:25') and r['code'] != '002987']
    print('换手<={}% +量比<=1.5+主板+非ST+非一字+剔京北方: {}只 {}'.format(
        to, len(hit), [(r['code'], r['name'], r['turnover_pct']) for r in hit]))
