# -*- coding: utf-8 -*-
"""LocModel 自我进化记录生成器（替代旧的对主系统改进意见生成器）。

用户决定（2026-12-31）：先只做记录、不比对主系统，用自己的实战成绩进化自己的规则。
本脚本不再读取主系统任何产物，只基于自己的 ledger 生成记录文档。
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

from config import SUGGEST_DIR
from core import evolution, stats


def main() -> None:
    s = stats.build_stats()
    plan = evolution.plan_evolution()
    lines = [f"# LocModel 自我记录 {datetime.now():%Y-%m-%d}", "",
             "## 统计（只用本系统自己的样本）", "",
             f"- 总记录：{s.get('total_records', 0)}",
             f"- 已验证样本：{plan['sample']}",
             f"- 进化判断：{plan['note']}"]
    for slot, st in (s.get("slots") or {}).items():
        lines.append(f"- {slot}: n={st['n']} 胜率={st['win_rate']} 平均收益={st['avg_ret']}")
    for p in plan.get("proposals") or []:
        lines.append(f"- 建议：{p.get('target')} → {p.get('action')}（n={p.get('sample')}，胜率 {p.get('win_rate')}）")
    fp = SUGGEST_DIR / f"self_record_{datetime.now():%Y%m%d}.md"
    fp.write_text("\n".join(lines), encoding="utf-8")
    print(fp)


if __name__ == "__main__":
    main()
