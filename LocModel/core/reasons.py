# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 每日理由/记录文档生成。

每次出票（早盘 9:27 / 尾盘 14:30）后，把当日结果写成人类可读的 Markdown：
  daily/YYYYMMDD_morning.md   早盘 3 只 + 完整理由 + 风险
  daily/YYYYMMDD_tail.md      尾盘 3 只 + 完整理由 + 风险
  daily/YYYYMMDD_summary.md   全天汇总（含市场温度与仓位建议）
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import DAILY_DIR, PICKS_DIR, TAIL_DIR


def _load(path: Path) -> Optional[dict]:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


def _render(payload: dict, title: str) -> str:
    lines = [f"# {title}", ""]
    lines.append(f"- 交易日：{payload.get('trade_date')}")
    lines.append(f"- 生成时间：{payload.get('generated_at')}")
    temp = payload.get("temperature") or {}
    if temp:
        lines.append(f"- 市场温度：{temp.get('label')}（score {temp.get('score')}，"
                     f"up_ratio {temp.get('up_ratio')}，涨停 {temp.get('limit_today')} 家）")
    pol = payload.get("policy") or {}
    if pol:
        lines.append(f"- 仓位建议：{pol.get('position')}（{pol.get('note')}）")
    if payload.get("note"):
        lines.append(f"- 备注：{payload['note']}")
    lines.append("")
    picks = payload.get("picks") or []
    if not picks:
        lines += ["## 今日无推荐", "", "（空仓也是策略：数据不足/规则不满足时不硬凑）", ""]
        return "\n".join(lines)
    for p in picks:
        lines.append(f"## {p.get('rank')}. {p.get('name')}（{p.get('code')}） 评分 {p.get('score')}")
        lines.append("")
        lines.append(f"- 参考价：{p.get('ref_price')}（{p.get('ref_basis')}）")
        m = p.get("metrics") or {}
        if m:
            lines.append("- 关键指标：" + "，".join(f"{k}={v}" for k, v in m.items()))
        lines.append("")
        lines.append("**选股理由**：")
        for r in (p.get("reasons") or []):
            lines.append(f"- {r}")
        risks = p.get("risks") or []
        if risks:
            lines.append("")
            lines.append("**风险提示**：")
            for r in risks:
                lines.append(f"- {r}")
        lines.append("")
    lines.append("> 以上为量化规则生成的研究记录，不构成投资建议。")
    return "\n".join(lines)


def write_daily_docs(trade_date: str) -> List[str]:
    """把当日早盘、尾盘出票结果渲染成 daily/*.md。返回生成的文件路径列表。"""
    out = []
    m = _load(PICKS_DIR / f"{trade_date}_927.json")
    if m is not None:
        fp = DAILY_DIR / f"{trade_date}_morning.md"
        fp.write_text(_render(m, f"LocModel 早盘 9:27 选股 {trade_date}"), encoding="utf-8")
        out.append(str(fp))
    t = _load(TAIL_DIR / f"{trade_date}_1430.json")
    if t is not None:
        fp = DAILY_DIR / f"{trade_date}_tail.md"
        fp.write_text(_render(t, f"LocModel 尾盘 14:30 选股 {trade_date}"), encoding="utf-8")
        out.append(str(fp))
    if m is not None or t is not None:
        lines = [f"# LocModel 每日汇总 {trade_date}", ""]
        for payload, label in ((m, "早盘 9:27"), (t, "尾盘 14:30")):
            if payload is None:
                continue
            lines.append(f"## {label}")
            lines.append(f"- 市场温度：{(payload.get('temperature') or {}).get('label')}")
            picks = payload.get("picks") or []
            if not picks:
                lines.append("- 无推荐（空仓）")
            for p in picks:
                lines.append(f"- {p.get('rank')}. {p.get('name')} {p.get('code')} 评分{p.get('score')} 价{p.get('ref_price')}")
            lines.append("")
        fp = DAILY_DIR / f"{trade_date}_summary.md"
        fp.write_text("\n".join(lines), encoding="utf-8")
        out.append(str(fp))
    return out
