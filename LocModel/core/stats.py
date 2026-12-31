# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 统计与改进意见。

统计维度（全部来自 ledger）：
  - 每个槽位（morning_927 / tail_1430）的胜率、平均收益、命中率（hit）
  - 按评分区间、按连板/类型、按主线归属
  - 与主系统同槽位（gain4 / endday_flow）的对比（若可读）
改进意见：仅当某种模式样本>=5 且胜率显著偏离时才给出，并写入 suggestions/。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List

from config import LEDGER_DIR
from core import ledger


def _summary(recs: List[dict]) -> Dict[str, Any]:
    vals = [r for r in recs if r.get("verify") and r["verify"].get("result")]
    if not vals:
        return {"n": 0, "win_rate": None, "avg_ret": None, "hit_rate": None}
    rets = [float(r["verify"].get("ret_pct", r["verify"].get("ret_close_pct", 0.0)) or 0.0) for r in vals]
    wins = sum(1 for x in rets if x > 0)
    hits = sum(1 for r in vals if r["verify"]["result"] == "hit")
    n = len(vals)
    return {"n": n, "win_rate": round(wins / n, 3),
            "hit_rate": round(hits / n, 3),
            "avg_ret": round(sum(rets) / n, 2)}


def build_stats() -> Dict[str, Any]:
    recs = ledger.list_records()
    by_slot: Dict[str, List[dict]] = {}
    for r in recs:
        by_slot.setdefault(r.get("slot", "?"), []).append(r)
    out = {"generated_at": datetime.now().isoformat(timespec="seconds"),
           "total_records": len(recs), "slots": {}}
    for slot, rs in by_slot.items():
        out["slots"][slot] = _summary(rs)
    # 按评分分档
    vals = [r for r in recs if r.get("verify") and r["verify"].get("result")]
    tiers = {"score>=55": [], "55>score>=45": [], "score<45": []}
    for r in vals:
        s = float(r.get("score") or 0)
        key = "score>=55" if s >= 55 else ("55>score>=45" if s >= 45 else "score<45")
        tiers[key].append(r)
    out["score_tiers"] = {k: _summary(v) for k, v in tiers.items()}
    # 主线归属
    ml = [r for r in vals if (r.get("reasons") or []) and any("主线" in x or "题材" in x for x in r["reasons"])]
    out["mainline"] = _summary(ml)
    out["no_mainline"] = _summary([r for r in vals if r not in ml])
    return out


def build_suggestions(stats: Dict[str, Any]) -> List[str]:
    """基于统计给出可执行的规则调整建议（样本>=5 才提）。"""
    out: List[str] = []
    for slot, s in (stats.get("slots") or {}).items():
        if s["n"] >= 5 and s["win_rate"] is not None:
            if s["win_rate"] < 0.4:
                out.append(f"[{slot}] 胜率 {s['win_rate']:.0%}（n={s['n']}）偏低 → 建议收紧入场阈值（gap/换手上限），或暂停该槽位 1 周观察")
            elif s["win_rate"] >= 0.6:
                out.append(f"[{slot}] 胜率 {s['win_rate']:.0%}（n={s['n']}）良好 → 可维持当前规则，考虑小幅放宽候选范围")
    for tier, s in (stats.get("score_tiers") or {}).items():
        if s["n"] >= 5 and s["win_rate"] is not None and s["win_rate"] < 0.4:
            out.append(f"[评分档 {tier}] 胜率 {s['win_rate']:.0%}（n={s['n']}）→ 该档评分区分度不足，考虑调整打分权重")
    ml = stats.get("mainline") or {}
    nm = stats.get("no_mainline") or {}
    if ml.get("n", 0) >= 5 and nm.get("n", 0) >= 5:
        if ml["win_rate"] < nm["win_rate"]:
            out.append(f"[主线] 有主线样本胜率 {ml['win_rate']:.0%} < 无主线 {nm['win_rate']:.0%} → 主线加分可能无效，建议降权")
        else:
            out.append(f"[主线] 有主线样本胜率 {ml['win_rate']:.0%} ≥ 无主线 {nm['win_rate']:.0%} → 主线加分有效，保留")
    if not out:
        out.append("[样本不足] 尚未积累足够已验证样本（每档需≥5），暂不改规则，先继续记录")
    return out


def write_suggestions() -> str:
    stats = build_stats()
    sugg = build_suggestions(stats)
    from config import SUGGEST_DIR
    fp = SUGGEST_DIR / f"suggestions_{datetime.now():%Y%m%d}.md"
    lines = [f"# LocModel 改进意见 {datetime.now():%Y-%m-%d %H:%M}", "",
             "## 统计", "", f"- 总记录：{stats['total_records']}",
             "", "### 槽位", "", "| 槽位 | 已验证样本 | 胜率 | 命中率(≥3%) | 平均收益 |",
             "|---|---|---|---|---|"]
    for slot, s in (stats.get("slots") or {}).items():
        lines.append(f"| {slot} | {s['n']} | {s['win_rate']} | {s['hit_rate']} | {s['avg_ret']} |")
    lines += ["", "### 评分档", "", "| 档位 | 样本 | 胜率 | 平均收益 |", "|---|---|---|---|"]
    for k, s in (stats.get("score_tiers") or {}).items():
        lines.append(f"| {k} | {s['n']} | {s['win_rate']} | {s['avg_ret']} |")
    lines += ["", "## 改进意见（系统可执行）", ""]
    for x in sugg:
        lines.append(f"- {x}")
    lines += ["", "> 以上意见只在样本足够时给出；未达样本量一律标注“样本不足”，不改规则。", ""]
    fp.write_text("\n".join(lines), encoding="utf-8")
    return str(fp)
