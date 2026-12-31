#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""交易日门禁（独立选股系统专用）。

替代已作废的 G:\\stock-dragon-system\\scripts\\check_trade_day.py。

退出码约定（与 cron 任务里的分支一致）：
  0 = 今天是交易日 → 继续执行任务正文
  1 = 非交易日/节假日 → 整条回复只输出 NO_REPLY
  2 = 交易日历不可用或超出覆盖范围 → 只输出一行告警，不编造数据

用法：
  python gate.py            # 默认今天
  python gate.py --day 20261231
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime


def _say(msg: str) -> None:
    """GBK 控制台安全输出（避免 emoji 触发 UnicodeEncodeError）。"""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("gbk", "replace").decode("gbk"))


def main() -> int:
    ap = argparse.ArgumentParser(description="交易日门禁")
    ap.add_argument("--day", default=None, help="YYYYMMDD，默认今天")
    args = ap.parse_args()

    try:
        from core import compact_day, is_trading_day, load_calendar
    except Exception as exc:  # noqa: BLE001
        _say(f"WARN 交易日历不可用：导入 core 失败（{exc}）")
        return 2

    try:
        day = compact_day(args.day) if args.day else datetime.now().strftime("%Y%m%d")
    except Exception as exc:  # noqa: BLE001
        _say(f"WARN 交易日历不可用：日期解析失败（{exc}）")
        return 2

    try:
        cal = load_calendar()
    except Exception as exc:  # noqa: BLE001
        _say(f"WARN 交易日历不可用：读取失败（{exc}）")
        return 2

    if not cal:
        _say("WARN 交易日历不可用：文件为空或不存在")
        return 2

    days = sorted(cal.keys())
    if day < days[0] or day > days[-1]:
        _say(f"WARN 交易日历不可用：{day} 超出覆盖范围（{days[0]}~{days[-1]}）")
        return 2

    try:
        ok = bool(is_trading_day(day))
    except Exception as exc:  # noqa: BLE001
        _say(f"WARN 交易日历不可用：判断失败（{exc}）")
        return 2

    if ok:
        _say(f"OK 交易日 {day}")
        return 0
    _say(f"SKIP 非交易日 {day}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
