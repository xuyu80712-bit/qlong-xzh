# -*- coding: utf-8 -*-
"""主动监控脚本：拉取今日推荐 3 只 + 关键止损位对照"""
import sys, json
sys.path.insert(0, r'G:\qlong-xzh')
from src.data.tdx_client import TDXClient

client = TDXClient()

# 今日推荐 3 只
targets = {
    '600135': ('乐凯胶片', 7.39, '止损位=今低'),
    '002235': ('安妮股份', 8.00, '止损位'),
    '002491': ('通鼎互联', None, '封死涨停观察'),
}

for code, (name, stop, note) in targets.items():
    try:
        r = client.quotes(code)
        print(f"=== {name} {code} ===")
        print(json.dumps(r, ensure_ascii=False, default=str))
        if stop:
            print(f">>> 止损位 {stop}，现价对照见上")
    except Exception as e:
        print(f"{name} {code} ERROR: {e}")
    print()