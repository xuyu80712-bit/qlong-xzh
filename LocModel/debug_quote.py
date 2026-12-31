import sys, os, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
os.chdir(os.path.join(os.path.dirname(__file__), '..'))
from data.tdx_client import TDXClient

c = TDXClient()
r = c.quotes('603169', setcode='1')
print("type:", type(r))
if r:
    d = r[0] if isinstance(r, list) else r
    print("keys:", list(d.keys())[:30])
    print("full:", json.dumps(d, ensure_ascii=False, default=str)[:2000])
else:
    print("empty response")