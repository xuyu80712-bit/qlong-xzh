# -*- coding: utf-8 -*-
"""LocModel 辅助工具 DSA（Daily Stock Analysis）决策信号接入。

用途（2026-12-31 起）：晨间盘前把 DSA 的最新观点并入本系统候选池 —— 仅作
“外部观点特征”，而非选股依据；且**不做与主系统胜负对比**。

接入点：
  - 早盘/尾盘出票后，对每只候选查一次 DSA（analysis_history / decision_signals）
  - 若 DSA 有观点：追加到 reasons（作为参考，标注“DSA（外部工具）观点”）
  - 若 DSA 观点为卖出/减仓（action in sell/reduce）→ 追加一条风险提示
  - 无观点 → 不写，不误导

**DSA 状态（2026-12-28 停工，SCHEDULE_ENABLED=false；本地库最后更新 12-28）**：
 - 只有 4 只关注股（002491/000555/002295/002733）+ 2 条大盘复盘有数据
 - 覆盖不到当前涨停池（实测 12-30 涨停池 0 覆盖）
 - 因此本模块只对“恰好命中”的候选生效，不影响出票主逻辑
"""
from __future__ import annotations

from typing import Any, Dict, List


def annotate(code: str) -> Dict[str, Any]:
    """给单只候选补充 DSA 观点（只读）。返回 {available, signal, decision, notes[]}。"""
    from data import dsa

    out: Dict[str, Any] = {"available": False, "signal": None, "decision": None, "notes": []}
    try:
        s = dsa.latest_signal(code)
    except Exception:
        s = None
    if not s:
        return out

    out["available"] = True
    out["signal"] = s
    try:
        out["decision"] = dsa.latest_decision_signal(code)
    except Exception:
        pass

    op = str(s.get("operation_advice") or "")
    trend = str(s.get("trend_prediction") or "")
    summary = str(s.get("analysis_summary") or "")
    created = str(s.get("created_at") or "")[:10]

    # 1) 理由：以“外部参考”的形式追加（不做选股依据，不覆盖本系统逻辑）
    if summary:
        out["notes"].append(
            f"DSA（外部工具·数据 {created}）观点：{op or '—'}/{trend or '—'}；{summary[:80]}")
    # 2) 风险提示：卖出/减仓观点
    action = (out.get("decision") or {}).get("action") or ""
    if action in ("sell", "reduce", "avoid") or op in ("卖出", "减仓", "回避"):
        out["notes"].append(f"DSA 给出「{op or action}」观点 → 本系统将其列为风险提示（不覆盖本系统打分）")
    return out


def apply_to_candidate(cand: Dict[str, Any]) -> Dict[str, Any]:
    """把一个候选 dict（含 reasons/risks 列表）就地补充 DSA 观点。返回补充数量。"""
    d = annotate(str(cand.get("code") or ""))
    if not d["available"]:
        return {"added": 0, "available": False}
    for note in d["notes"]:
        cand.setdefault("reasons", []).append(note)
    cand.setdefault("metrics", {})["dsa_opinion"] = str((d.get("signal") or {}).get("operation_advice") or "")
    return {"added": len(d["notes"]), "available": True}
