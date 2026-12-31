"""09:00 自检

开盘前跑一遍，确认选股系统当天能正常出票。任何一项失败都要如实报告，
不静默、不假装正常。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import httpx

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

DISCLAIMER = ("免责声明：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
              "市场有风险，投资需谨慎。")


def _check(name: str, fn) -> Dict[str, Any]:
    try:
        ok, detail = fn()
        return {"name": name, "ok": bool(ok), "detail": str(detail)}
    except Exception as e:
        return {"name": name, "ok": False, "detail": f"{type(e).__name__}: {e}"}


def run(day: str) -> int:
    from core import (PANEL_DIR, compact_day, is_trading_day, load_basic,
                      load_calendar, prev_trading_day)
    from sellprice import available_days, fetch_minute

    day = compact_day(day)
    items: List[Dict[str, Any]] = []

    items.append(_check("交易日历", lambda: (len(load_calendar()) > 0,
                                             f"{len(load_calendar())} 天")))
    items.append(_check("今日是否交易日", lambda: (is_trading_day(day) is not False,
                                                   str(is_trading_day(day)))))
    items.append(_check("日线面板", lambda: (
        len(sorted(PANEL_DIR.glob("*.parquet"))) > 0,
        f"{len(sorted(PANEL_DIR.glob('*.parquet')))} 个文件")))
    items.append(_check("基础信息", lambda: (len(load_basic()) > 0, f"{len(load_basic())} 条")))
    items.append(_check("上一交易日", lambda: (prev_trading_day(day) is not None,
                                               str(prev_trading_day(day)))))

    def _tx():
        r = httpx.get("https://qt.gtimg.cn/q=sh000001", timeout=8)
        return r.status_code == 200 and "~" in r.text, f"HTTP {r.status_code}"

    def _minute():
        m = fetch_minute("603969.SH")
        return (m is not None and "price_1000" in (m or {})), \
               ("分时可用" if m else "分时不可用")

    items.append(_check("腾讯实时行情", _tx))
    items.append(_check("腾讯分时（10:00 价源）", _minute))

    # 10:00 采集覆盖情况（历史缺失要明说）
    have = available_days()
    items.append(_check("10:00 价采集覆盖", lambda: (
        len(have) > 0, f"{len(have)} 天：{have[-3:]}" if have else
        "尚无历史（腾讯分时无历史，需每日 10:00 实盘抓取）")))

    fails = [i for i in items if not i["ok"]]

    lines = [f"# 自检 · {day} {datetime.now().strftime('%H:%M')}", ""]
    lines.append("| 检查项 | 结果 | 详情 |")
    lines.append("|---|---|---|")
    for i in items:
        lines.append(f"| {i['name']} | {'OK' if i['ok'] else 'FAIL'} | {i['detail']} |")
    lines.append("")
    if fails:
        lines.append(f"**[异常] {len(fails)} 项**，今日出票可能受影响："
                     + "、".join(f["name"] for f in fails))
    else:
        lines.append("**全部通过**，09:27 与 14:30 可正常出票。")
    lines.append("")
    lines.append(DISCLAIMER)
    text = "\n".join(lines)

    out = ROOT / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"自检_{day}.md").write_text(text, encoding="utf-8")
    print(text)
    return 0 if not fails else 1


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="09:00 自检")
    ap.add_argument("--as-of", dest="as_of", default=None)
    args = ap.parse_args()
    return run(args.as_of or datetime.now().strftime("%Y%m%d"))


if __name__ == "__main__":
    raise SystemExit(main())
