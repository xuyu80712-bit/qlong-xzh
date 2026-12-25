"""P0-05/P0-06/P0-07 整改后独立复核脚本（用 P0-06 给出的真实数值验收）"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd

# 1) 公式解析（P0-05 S4 七表达式 + P0-06 变量校验）
from src.core.dsl_parser import DSLParser, DSLContext, parse_dsl

print("=" * 60)
print("1) 公式解析（P0-05 S4 / P0-06 验收）")
parser = DSLParser()
ctx = DSLContext({"close": "收盘价", "volume": "成交量"})
cases = [
    ("close.pct_change() > 0.05", "有效"),
    ("rsi(close, 14)", "有效"),
    ("close / open", "无效(无 open)"),
    ("close - close.shift(20)", "有效"),
    ("12close", "无效"),
    ("a +", "无效"),
    ("今天天气不错啊", "无效"),
]
for expr, expect in cases:
    p = parser.parse(expr, ctx)
    got = "有效" if p.is_valid else f"无效({';'.join(p.errors)})"
    print(f"  {expr!r:28s} -> {got}  (期望 {expect})")

# rsi 能否真正执行
df = pd.DataFrame({"close": pd.Series(range(1, 50), dtype=float)})
r = parser.parse("rsi(close, 14)", DSLContext({"close": ""}))
try:
    out = r.evaluate(df)
    print(f"  rsi(close,14) 执行成功，返回 {type(out).__name__} 长度 {len(out)}，末值 {out.iloc[-1]:.2f}")
except Exception as e:
    print(f"  rsi(close,14) 执行失败: {e}")

# 2) 评分市值因子（P0-06 2.4：工商银行市值 > 贵州茅台）
print("=" * 60)
print("2) 评分市值因子（真实股本）")
from src.scoring.engine import ScoringEngine

# 构造：贵州茅台 12.50亿股、中国平安 181.08亿股、工商银行 3564.06亿股，同一 as_of
idx = pd.date_range("2026-12-01", periods=30, freq="B")
rows = []
for code, shares, px in [("600519", 12.50e8, 1500.93), ("601318", 181.08e8, 53.0), ("601398", 3564.06e8, 6.9)]:
    for i, d in enumerate(idx):
        rows.append({"date": d, "stock": code, "close": px * (1 + i * 0.0001),
                     "volume": 1e6, "shares": shares})
data = pd.DataFrame(rows).set_index("date")
eng = ScoringEngine()
res = eng.score_universe(data, ["600519", "601318", "601398"], as_of=idx[-1])
caps = {}
for r in res:
    caps[r.universe_id] = r.factor_scores.get("market_cap")
    print(f"  {r.universe_id}: 市值因子={r.factor_scores.get('market_cap'):.3e}  综合分={r.score}")
assert caps.get("601398", 0) > caps.get("600519", 0), "工商银行市值应大于贵州茅台"
print("  => 工商银行市值 > 贵州茅台: 成立")

# 3) 市场阶段（P0-06 2.3 / 验收表）
print("=" * 60)
print("3) 市场阶段检测器（真实涨跌停/涨跌家数）")
from src.plugins.market_stage_detector import MarketStageDetectorPlugin

async def stage_test():
    plug = MarketStageDetectorPlugin()
    idx = pd.date_range("2024-09-01", periods=70, freq="B")
    n = len(idx)
    df = pd.DataFrame({
        "close": [3000 + i * 10 for i in range(n)],
        "limit_up": [100] * n, "limit_down": [10] * n,
        "up_count": [1500] * n, "down_count": [1500] * n,
    }, index=idx)
    # 2024-10-08 强：上涨2077 下跌144，涨停317 跌停0
    df.loc[pd.Timestamp("2024-10-08"), ["limit_up", "limit_down", "up_count", "down_count", "close"]] = [317, 0, 2077, 144, 3490]
    # 2024-10-09 弱：上涨110 下跌2114，涨停17 跌停444
    df.loc[pd.Timestamp("2024-10-09"), ["limit_up", "limit_down", "up_count", "down_count", "close"]] = [17, 444, 110, 2114, 3259]
    for d in ["2024-10-08", "2024-10-09"]:
        r = await plug.detect_market_stage(df, pd.Timestamp(d))
        print(f"  {d} -> {r.stage_name} (net={r.net_score:+.2f})")
    # 缺涨跌停数据应报错
    df2 = df.drop(columns=["limit_up", "limit_down"])
    try:
        await plug.detect_market_stage(df2, pd.Timestamp("2024-10-08"))
        print("  缺涨跌停 -> 未报错（问题）")
    except ValueError as e:
        print(f"  缺涨跌停 -> 报错: {str(e)[:50]}...")

asyncio.run(stage_test())

# 4) 回测无参构造 + 失败处理（P0-05 3.7 / 3.2）
print("=" * 60)
print("4) 回测无参构造 + 失败抛异常")
from src.backtest.rolling import RollingBacktestEngine

eng = RollingBacktestEngine()
print("  无参构造 OK，默认 sample_out_sizes =", eng.params.sample_out_sizes)
# 非法信号应抛 ValueError（而不是返回空列表）
bad = pd.DataFrame({"close": [1.0, 2.0, 3.0]}, index=pd.date_range("2024-01-01", periods=3, freq="B"))
sig = pd.Series([1, 0, 5], index=bad.index)
try:
    eng.run(bad, sig)
    print("  非法信号 -> 未报错（问题）")
except ValueError as e:
    print(f"  非法信号 -> 报错: {str(e)[:50]}...")

# 5) 事件总线连续发布（P0-05：原第10001次 QueueFull）
print("=" * 60)
print("5) 事件总线连续发布 10001 次")
from src.core.event_bus import EventBus, EventType

bus = EventBus()
bus.subscribe(EventType.SIGNAL_GENERATED, lambda e: None)
async def pub():
    for _ in range(10001):
        await bus.publish(EventType.SIGNAL_GENERATED, {"x": 1})
    print("  10001 次发布全部成功，无 QueueFull")
asyncio.run(pub())

print("=" * 60)
print("复核脚本执行完毕")
