# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 早盘 9:27 包装器（Windows 任务计划调用）。

与旧版 auction_pick_927.py（已废弃，存在 4 个 bug）的区别：
  - 明确 trade_date（运行日），不再用“上一交易日”当文件名
  - 行情：腾讯 qt.gtimg.cn（主）→ 东财 push2（备），TDX 配额耗尽不影响
  - 一字板剔除（买不进）、高开区间过滤、Top3 硬约束
  - 每条推荐写理由到 ledger + picks/{trade_date}_927.json
"""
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
    with open(LOG_DIR / f"morning_{TODAY}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main() -> None:
    log(f"=== 早盘 9:27 选股启动（运行日 {TODAY}）===")
    try:
        from engine import morning
        r = morning.run_morning(TODAY)
        log(f"完成: status={r.get('status')} picks={len(r.get('picks') or [])}")
    except Exception:
        log("选股异常:\n" + traceback.format_exc())


if __name__ == "__main__":
    main()
