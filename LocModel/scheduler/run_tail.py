# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 尾盘 14:30 包装器（Windows 任务计划调用）。"""
import sys
import traceback
from datetime import datetime
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

from config import LOG_DIR  # noqa: E402

TODAY = datetime.now().strftime("%Y%m%d")


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    with open(LOG_DIR / f"tail_{TODAY}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main() -> None:
    log(f"=== 尾盘 14:30 选股启动（运行日 {TODAY}）===")
    try:
        from engine import tail
        r = tail.run_tail(TODAY)
        log(f"完成: status={r.get('status')} picks={len(r.get('picks') or [])}")
    except Exception:
        log("选股异常:\n" + traceback.format_exc())


if __name__ == "__main__":
    main()
