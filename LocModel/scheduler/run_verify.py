# -*- coding: utf-8 -*-
"""LocModel 每日 10:00 卖出验证 + 每日总结 + 自我进化（由 Windows 任务计划调用）。

用户口径（2026-12-31）：
  - 早盘 9:27 出票 → 次日 10:00 卖出
  - 尾盘 14:30 出票 → 次日 10:00 卖出
  - 每天总结，修改自己的策略
  - 主系统不得修改

本脚本：
  1. verify：把 pending 记录按次日 10:00 卖出价验证（写入 ledger）
  2. stats：统计每个槽位/评分档的胜率与收益
  3. evolution：样本足够时自动调整本系统规则（只改 LocModel/config/rules.json）
  4. 写 daily/summary_{date}.md 与 suggestions/self_record_{date}.md
日志：logs/verify_YYYYMMDD.log
"""
from __future__ import annotations

import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

from config import LOG_DIR, DAILY_DIR  # noqa: E402
from core import verify, stats, ledger, evolution  # noqa: E402


def _log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    with open(LOG_DIR / f"verify_{datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _daily_summary(today: str) -> None:
    """每天总结：当天早盘/尾盘出票 + 当天验证结果 + 统计。"""
    from config import PICKS_DIR, TAIL_DIR
    lines = [f"# LocModel 每日总结 {today}", ""]
    for label, fp in (("早盘 9:27", PICKS_DIR / f"{today}_927.json"),
                      ("尾盘 14:30", TAIL_DIR / f"{today}_1430.json")):
        lines.append(f"## {label}")
        try:
            d = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else None
        except Exception:
            d = None
        if not d:
            lines.append("- 无产出文件")
            continue
        picks = d.get("picks") or []
        temp = (d.get("temperature") or {})
        lines.append(f"- 市场温度：{temp.get('label')}（score {temp.get('score')}）")
        if not picks:
            lines.append(f"- 无推荐：{d.get('note') or '空仓'}")
        for p in picks:
            lines.append(f"- {p.get('rank')}. {p.get('name')} {p.get('code')} 评分{p.get('score')} "
                         f"参考价{p.get('ref_price')}")
            for r in (p.get("reasons") or [])[:2]:
                lines.append(f"  - {r}")
        lines.append("")
    s = stats.build_stats()
    lines.append("## 统计（本系统自己的样本）")
    lines.append(f"- 总记录：{s.get('total_records', 0)}")
    for slot, st in (s.get("slots") or {}).items():
        lines.append(f"- {slot}: n={st['n']} 胜率={st['win_rate']} 平均收益={st['avg_ret']}%")
    plan = evolution.plan_evolution()
    lines.append(f"- 进化判断：{plan.get('note')}")
    lines.append("")
    DAILY_DIR.mkdir(exist_ok=True)
    (DAILY_DIR / f"summary_{today}.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    today = datetime.now().strftime("%Y%m%d")
    _log(f"=== 10:00 卖出验证 + 每日总结 {today} ===")
    try:
        r = verify.verify_pending()
        fp = verify.write_verify_report(r.get("batches") or [], today)
        _log(f"验证 {r.get('verified', 0)} 条 → {fp}")
    except Exception:
        _log("验证异常:\n" + traceback.format_exc())
    try:
        s = stats.build_stats()
        for slot, st in (s.get("slots") or {}).items():
            _log(f"  {slot}: n={st['n']} win={st['win_rate']} avg={st['avg_ret']}%")
        plan = evolution.plan_evolution()
        _log(f"样本 {plan['sample']} | {plan['note']}")
        res = evolution.apply_evolution(confirm=True)
        for a in res.get("applied") or []:
            _log(f"规则调整: {a['key']} {a['old']} -> {a['new']}")
        _daily_summary(today)
        _log(f"每日总结 → {DAILY_DIR / f'summary_{today}.md'}")
    except Exception:
        _log("总结异常:\n" + traceback.format_exc())
    _log("完成")


if __name__ == "__main__":
    main()
