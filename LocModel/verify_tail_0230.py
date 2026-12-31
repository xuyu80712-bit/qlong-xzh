# -*- coding: utf-8 -*-
"""14:32 尾盘核验 v3：腾讯行情接口（TDX 配额耗尽的备用源）"""
import sys, io, urllib.request
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

codes = [
    ('sh600579', '600579', '中化装备'),
    ('sh600120', '600120', '浙江东方'),
    ('sz002104', '002104', '恒宝股份'),
    ('sz002491', '002491', '通鼎互联'),
    ('sz002235', '002235', '安妮股份'),
    ('sh603169', '603169', '兰石重装'),
    ('sz002520', '002520', '日发精机'),
    ('sz002212', '002212', '天融信'),
    ('sz000695', '000695', '滨海能源'),
    ('sh600135', '600135', '乐凯胶片'),
]

q = ','.join(c[0] for c in codes)
req = urllib.request.Request(f'https://qt.gtimg.cn/q={q}',
                             headers={'Referer': 'https://gu.qq.com/'})
raw = urllib.request.urlopen(req, timeout=10).read().decode('gbk', errors='replace')

for line in raw.strip().split(';'):
    line = line.strip()
    if not line or '=' not in line:
        continue
    key, data = line.split('=', 1)
    f = data.strip('"').split('~')
    # f[1]=名称 f[3]=现价 f[4]=昨收 f[5]=今开 f[31]=涨跌 f[32]=涨跌% f[33]=高 f[34]=低 f[37]=成交额(万) f[38]=换手
    try:
        name, price, pre, op = f[1], float(f[3]), float(f[4]), float(f[5])
        chg = float(f[32])
        hi, lo = float(f[33]), float(f[34])
        amt_w = float(f[37]) if f[37] else 0
        hs = f[38] if len(f) > 38 else '?'
        lp = round(pre * 1.1, 2)
        at_limit = abs(price - lp) < 0.005
        one_word = (abs(op - lp) < 0.005)
        status = '★封死涨停' if at_limit else ('一字板开盘' if one_word else '')
        print(f"{name}({key[2:]}): {price} {chg:+.2f}% 开{op} 高{hi} 低{lo} 涨停{lp} 额{amt_w/10000:.2f}亿 换手{hs}% {status}")
    except (IndexError, ValueError) as e:
        print(f"{key}: 解析失败 {e} | 原始: {data[:120]}")