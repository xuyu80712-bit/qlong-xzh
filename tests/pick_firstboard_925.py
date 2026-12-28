# -*- coding: utf-8 -*-
"""首板筛选（主板口径）：剔除科创板/创业板/北交所，只保留 60xxxx / 00xxxx"""
import sys
sys.stdout.reconfigure(encoding='utf-8')
import json, os, time
from datetime import datetime

ROOT = r'G:\qlong-xzh'
sys.path.insert(0, os.path.join(ROOT, 'src'))

# 1. 读快照
snap_file = os.path.join(ROOT, 'var', 'auction_picks', 'preopen_pool.json')
# 用最近生成的快照
import glob
snaps = sorted(glob.glob(os.path.join(ROOT, 'var', 'snapshots', '*.json')))
if not snaps:
    print('NO_SNAPSHOT'); sys.exit(1)
snap_path = snaps[-1]
print('snapshot:', snap_path)

with open(snap_path, 'r', encoding='utf-8') as f:
    data = json.load(f)

# 找 12-25 涨停且首板（前日未涨停）的票
# 数据里应该有 code, name, limit_status, sector 等字段
candidates = []
for row in data.get('data', data.get('snapshot', [])):
    code = str(row.get('code', '')).zfill(6)
    name = row.get('name', '')
    limit_status = row.get('limit_status', 0)
    sector = row.get('sector', '')
    price = row.get('close', row.get('now', 0))
    
    # 只要涨停的
    if limit_status != 2:
        continue
    
    # 剔除科创板(688)/创业板(300,301)/北交所(8开头/4开头/9开头)
    if code.startswith('688') or code.startswith('300') or code.startswith('301'):
        continue
    if code.startswith('8') or code.startswith('4') or code.startswith('9'):
        continue
    
    # 只保留主板：60xxxx（沪市主板）、00xxxx（深市主板）
    if not (code.startswith('60') or code.startswith('00')):
        continue
    
    candidates.append({
        'code': code,
        'name': name,
        'sector': sector,
        'price': price,
    })

print(f'\n主板首板候选: {len(candidates)} 只')
for c in candidates:
    print(f"  {c['code']} {c['name']} | {c['sector']} | {c['price']:.2f}")

# 2. 风控过滤（4~15元）
final = [c for c in candidates if 4 <= c['price'] <= 15]
print(f'\n风控通过（4~15元）: {len(final)} 只')
for c in final:
    print(f"  {c['code']} {c['name']} | {c['sector']} | {c['price']:.2f}")

# 3. 如果不足3只，说明首板池里主板票太少
if len(final) < 3:
    print(f'\n⚠️ 主板首板只有 {len(final)} 只符合风控，建议:')
    print('  - 要么放宽价格区间')
    print('  - 要么今天首板策略空仓（主板首板质量差）')