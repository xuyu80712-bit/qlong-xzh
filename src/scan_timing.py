"""择时开关扫描：大盘指数 MA 与涨停家数趋势 MA 对胜率的影响"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.data.tsp_local import TSPLocalDataSource
from src.strategy import load_config
from src.strategy.backtest import run_historical_backtest

tsp = TSPLocalDataSource()
base = load_config("config/strategy.json")

SEG = [("全年", "2025-12-22", "2026-12-23"),
       ("H1", "2025-12-22", "2026-06-30"),
       ("H2", "2026-07-01", "2026-12-23")]


def run(cfg, hold=1, top=3):
    out = []
    for name, s, e in SEG:
        r = run_historical_backtest(tsp, s, e, cfg, hold_days=hold, top_per_day=top, fetch_industry=False)
        out.append((name, r))
    return out


def line(tag, cfg):
    res = run(cfg)
    parts = [f"{tag:<28s}"]
    for name, r in res:
        if r["win_rate"] is None:
            parts.append(f"{name}:无成交")
        else:
            parts.append(f"{name}: n={r['trades']:3d} 胜率={r['win_rate']:.1%} 均={r['avg_return']:+.2%}")
    print("  ".join(parts))


print("== 单开：大盘指数择时 index_ma ==")
for im in [0, 5, 10, 20, 30, 60]:
    cfg = json.loads(json.dumps(base))
    cfg["timing"]["index_ma"] = im
    cfg["timing"]["breadth_ma"] = 0
    line(f"index_ma={im}", cfg)

print("\n== 单开：涨停家数趋势 breadth_ma ==")
for bm in [0, 3, 5, 10, 20]:
    cfg = json.loads(json.dumps(base))
    cfg["timing"]["index_ma"] = 0
    cfg["timing"]["breadth_ma"] = bm
    line(f"breadth_ma={bm}", cfg)

print("\n== 组合 ==")
for im, bm in [(10, 5), (20, 5), (20, 10), (30, 5), (10, 10)]:
    cfg = json.loads(json.dumps(base))
    cfg["timing"]["index_ma"] = im
    cfg["timing"]["breadth_ma"] = bm
    line(f"index={im},breadth={bm}", cfg)
