# -*- coding: utf-8 -*-
"""盘前预检 20261230：验证今日 9:27 任务的数据依赖是否就绪。
1) Tushare token 可用
2) 昨日(20261229) stk_limit 涨停数据已发布
3) 交易日历确认今日 20261230 是交易日
只读检查，不写任何文件。
"""
import sys
sys.path.insert(0, r"G:\qlong-xzh\LocModel")
from auction_pick_927 import ts_query

print("=== 预检 1: 交易日历（今日是否交易日）===")
cal = ts_query("trade_cal", {"exchange": "SSE", "start_date": "20261228", "end_date": "20261231"})
for r in cal:
    print(f"  {r['cal_date']} is_trad={r['is_trad']}")

print("=== 预检 2: 昨日涨停池数据 (stk_limit 20261229) ===")
rows = ts_query("stk_limit", {"trade_date": "20261229"})
print(f"  返回行数: {len(rows)}")
if rows:
    print(f"  字段: {list(rows[0].keys())}")
    # 涨停股 = up_limit 有值且等于 limit 价（口径与 run_morning 一致，这里只做数量级 sanity check）
    n = 0
    for r in rows:
        ul, dl = r.get("up_limit"), r.get("down_limit")
        if ul not in (None, "") and dl not in (None, "") and float(ul) > float(dl):
            n += 1
    print(f"  有涨/跌停价区间的行数: {n}")
    print(f"  样例: {rows[0]}")
else:
    print("  [警告] 20261229 数据为空 —— 9:27 任务将失败！")

print("=== 预检完成 ===")
