import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
os.chdir(os.path.join(os.path.dirname(__file__), '..'))
from data.tdx_client import TDXClient

c = TDXClient()
codes = [
    ('603169', '1', '兰石重装'),
    ('002520', '0', '日发精机'),
    ('000590', '0', '古汉医药'),
    ('002491', '0', '通鼎互联'),
    ('002235', '0', '安妮股份'),
]
for code, mkt, name in codes:
    r = c.quotes(code, setcode=mkt)
    if not r:
        print(f"{name:6s} {code}  无数据")
        continue
    hq = r.get('HQInfo', {})
    ext = r.get('ExtInfo', {})
    bsp = r.get('BspInfo', [{}])
    now = hq.get('Now', 0)
    zt = ext.get('ZTPrice', 0)
    dt = ext.get('DTPrice', 0)
    op = hq.get('Open', 0)
    hi = hq.get('MaxP', 0)
    lo = hq.get('MinP', 0)
    yc = hq.get('Close', 0)
    chg = (now - yc) / yc * 100 if yc else 0
    sealed = '涨停封死' if now >= zt and zt > 0 else ('跌停' if now <= dt and dt > 0 else '')
    buy1 = bsp[0].get('BuyV', '?') if bsp else '?'
    print(f"{name:6s} {code}  现价{now:>7.2f}  涨幅{chg:>+6.2f}%  今开{op:>6.2f}  高{hi:>6.2f}  低{lo:>6.2f}  涨停价{zt:>6.2f}  买一{buy1:>8}  {sealed}")