"""独立选股系统 · 一键入口

时点表（与用户约定）：
  09:00  自检       → --mode selfcheck
  09:27  早盘推荐   → --mode 0927
  10:00  卖出结算   → --mode settle   （采集 10:00 价 + 结算上一交易日两批出票）
  14:30  尾盘推荐   → --mode 1430
  交易日  每日总结  → --mode summary  （汇总 + 按成功率调整自己的策略）
  手动    进化      → --mode evolve   （默认 dry-run，加 --commit 才写入）
  手动    验证      → --mode verify

统一口径：09:27 与 14:30 出票，都在**次日 10:00** 卖出。
只写 finance-select/ 自己的目录，不修改主系统任何文件。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _ensure_pandas() -> None:
    """定时触发可能用宿主解释器；缺 pandas/httpx 时自动切到装好依赖的 Python 3.12。"""
    try:
        import pandas  # noqa: F401
        import httpx  # noqa: F401
        return
    except ImportError:
        pass
    if os.environ.get("FS_REEXEC") == "1":
        return
    cands = [Path("C:/Users/xzh/AppData/Local/Programs/Python/Python312/python.exe")]
    for name in ("python3.12", "python3", "python"):
        p = shutil.which(name)
        if p:
            cands.append(Path(p))
    for exe in cands:
        if exe.exists() and str(exe).lower() != sys.executable.lower():
            env = dict(os.environ, FS_REEXEC="1")
            code = subprocess.call([str(exe), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
            sys.exit(code)


_ensure_pandas()

from report import cmd_daily, cmd_pick, cmd_verify  # noqa: E402


def cmd_selfcheck(day: str) -> int:
    import selfcheck
    return selfcheck.run(day)


def cmd_settle(day: str) -> int:
    """10:00 卖出结算：采集当日 10:00 价，再结算上一交易日的两批出票。"""
    from core import prev_trading_day
    from report import cmd_verify
    from sellprice import capture, settle_targets

    codes = settle_targets(day)
    if not codes:
        print("[提示] 今日 10:00 没有待结算持仓（上一交易日无出票）")
    else:
        res = capture(codes, day)
        print(f"采集 {len(res['rows'])}/{len(codes)} 只的 10:00 价"
              f"（缺 {len(res['missing'])}，日期不符 {len(res['stale'])}）")
        if res["missing"]:
            print("  缺价：" + ", ".join(res["missing"]))
        if res["stale"]:
            print(f"  分时日期不符（未写入）：{res['stale']}")
    prev = prev_trading_day(day)
    if prev:
        print(f"\n===== 结算 {prev} 的出票（次日 10:00 卖出）=====")
        cmd_verify(prev)
    return 0


def cmd_summary(day: str, commit: bool = True) -> int:
    import summary
    res = summary.build(day, commit=commit)
    print(res["text"])
    return 0


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="独立选股系统 v1（次 日10:00 卖出）")
    ap.add_argument("--mode",
                    choices=["selfcheck", "0927", "1430", "settle", "summary",
                             "daily", "verify", "evolve"],
                    default="daily")
    ap.add_argument("--as-of", dest="as_of", default=None)
    ap.add_argument("--top-n", dest="top_n", type=int, default=3)
    ap.add_argument("--commit", action="store_true",
                    help="evolve/summary：真正写入 config（evolve 默认 dry-run）")
    ap.add_argument("--evolve-start", dest="evolve_start", default="20260701")
    args = ap.parse_args()

    now = datetime.now()
    day = args.as_of or now.strftime("%Y%m%d")

    if args.mode == "selfcheck":
        return cmd_selfcheck(day)
    if args.mode == "settle":
        return cmd_settle(day)
    if args.mode == "summary":
        return cmd_summary(day, commit=True)
    if args.mode == "evolve":
        import evolve
        return evolve.run(dry_run=not args.commit, start=args.evolve_start)
    if args.mode == "verify":
        return cmd_verify(day)
    if args.mode == "daily":
        return cmd_daily(day, "0927" if now.hour < 12 else "1430")
    return cmd_pick(args.mode, day, args.top_n)


if __name__ == "__main__":
    raise SystemExit(main())
