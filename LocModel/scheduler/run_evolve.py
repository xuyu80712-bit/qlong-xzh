# -*- coding: utf-8 -*-
"""LocModel 自我进化执行器（15:50 由 Windows 任务计划调用）。

读取本系统自己的 ledger 已验证样本（次日 10:00 卖出），调用 evolution.plan/apply，
写 evolution/EVOLUTION.md 与 evolution/evolution_log.json。

**不读主系统选股结果，不做对比。** 样本不足时只记录、不改参数。
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

from config import LOG_DIR  # noqa: E402
from core import evolution  # noqa: E402


def _log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG_DIR / f"evolution_{datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def main() -> None:
    _log("=== 自我进化（15:50）===")
    plan = evolution.plan_evolution()
    _log(f"样本 {plan['sample']} | allowed={plan['allowed']} | {plan['note']}")
    result = evolution.apply_evolution(confirm=True)
    for a in result.get("applied") or []:
        _log(f"规则调整: {a['key']} {a['old']} -> {a['new']}（{a['why'].get('action')}）")
    if not result.get("applied"):
        _log("无可落地调整（样本不足或无需变动）")
    fp = evolution.write_evolution_doc()
    _log(f"进化日志 → {fp}")


if __name__ == "__main__":
    main()
