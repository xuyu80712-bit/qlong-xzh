# -*- coding: utf-8 -*-
"""LocModel 自我进化（v1.3，2026-12-31 起）。

用户口径：
  - 早盘 9:27 / 尾盘 14:30 出票 → 次日 10:00 卖出
  - 每天总结，修改自己的策略
  - 主系统不得修改

进化规则（只用本系统自己的 ledger 已验证样本，不读主系统选股结果）：
  1. 样本纪律：每个槽位独立判断；该槽位已验证样本 < MIN_SLOT_SAMPLE 时只记录不调参。
  2. 每个槽位维护一个"阈值"（gap 上沿 / 涨幅上沿 / 换手上限等）：
     - 胜率 < LOSE_WIN_RATE：收紧（把入场阈值往保守方向挪一档）
     - 胜率 > WIN_WIN_RATE：放宽（往进取方向挪一档）
  3. 单次调整幅度 ≤ MAX_STEP（相对），并夹在 BOUNDS 内，避免过拟合。
  4. 每次调整写入 evolution/evolution_log.json 与 evolution/EVOLUTION.md。
  5. 只改 LocModel/config/rules.json，绝不改主系统。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

EVOLVE_DIR = Path(__file__).resolve().parent.parent / "evolution"
EVOLVE_DIR.mkdir(parents=True, exist_ok=True)
EVOLVE_LOG = EVOLVE_DIR / "evolution_log.json"

MIN_SLOT_SAMPLE = 10      # 单个槽位至少 10 个已验证样本才允许调参
LOSE_WIN_RATE = 0.40      # 胜率低于此 → 收紧
WIN_WIN_RATE = 0.60       # 胜率高于此 → 放宽
MAX_STEP = 0.20           # 单次调整幅度上限（相对）


def _load_log() -> List[dict]:
    try:
        if EVOLVE_LOG.exists():
            return json.loads(EVOLVE_LOG.read_text(encoding="utf-8"))
    except Exception:
        pass
    return []


def _save_log(rows: List[dict]) -> None:
    EVOLVE_LOG.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


def _verified() -> List[dict]:
    from core import ledger
    return [r for r in ledger.list_records() if r.get("verify") and r["verify"].get("result")]


def _ret(r: dict) -> float:
    v = r.get("verify") or {}
    return float(v.get("ret_pct", v.get("ret_close_pct", 0.0)) or 0.0)


def _win_rate(rs: List[dict]) -> float:
    if not rs:
        return 0.0
    return sum(1 for r in rs if _ret(r) > 0) / len(rs)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def plan_evolution() -> Dict[str, Any]:
    """算出本日允许的调整建议（不落地）。返回 {allowed, sample, proposals[], note}。"""
    vals = _verified()
    n = len(vals)
    if n < MIN_SLOT_SAMPLE:
        return {"allowed": False, "sample": n, "proposals": [],
                "note": f"已验证样本 {n} < {MIN_SLOT_SAMPLE}，只记录不调参"}

    proposals: List[dict] = []
    for slot in ("morning_927", "tail_1430"):
        rs = [r for r in vals if r.get("slot") == slot]
        if len(rs) < MIN_SLOT_SAMPLE:
            continue
        wr = _win_rate(rs)
        avg = sum(_ret(r) for r in rs) / len(rs)
        if wr < LOSE_WIN_RATE:
            action = "tighten"
        elif wr > WIN_WIN_RATE:
            action = "loosen"
        else:
            action = "hold"
        proposals.append({"target": slot, "sample": len(rs), "win_rate": round(wr, 3),
                          "avg_ret": round(avg, 2), "action": action})

    # 评分档有效性（跨槽位）
    tiers: Dict[str, List[dict]] = {}
    for r in vals:
        s = float(r.get("score") or 0)
        key = "high" if s >= 55 else ("mid" if s >= 45 else "low")
        tiers.setdefault(key, []).append(r)
    for k, rs in tiers.items():
        if len(rs) >= MIN_SLOT_SAMPLE:
            wr = _win_rate(rs)
            proposals.append({"target": f"score_tier.{k}", "sample": len(rs),
                              "win_rate": round(wr, 3),
                              "avg_ret": round(sum(_ret(r) for r in rs) / len(rs), 2),
                              "action": "weight_up" if wr >= 0.55 else ("weight_down" if wr < 0.4 else "hold")})

    return {"allowed": True, "sample": n, "proposals": proposals,
            "note": f"样本 {n} ≥ {MIN_SLOT_SAMPLE}，可提出调整（由 apply_evolution 落地）"}


def apply_evolution(confirm: bool = False) -> Dict[str, Any]:
    """把 plan 中的调整写入 rules.json（confirm=True 才写），并记录决策日志。"""
    from config import rules as rules_mod
    plan = plan_evolution()
    if not plan["allowed"] or not confirm:
        return {"applied": [], "plan": plan}
    rules = rules_mod.load_rules()
    applied: List[dict] = []
    for p in plan.get("proposals") or []:
        target = p.get("target", "")
        action = p.get("action")
        if target == "morning_927" and action in ("tighten", "loosen"):
            mm = rules.setdefault("morning", {})
            lo, hi = mm.get("gap_pct_range", [-1.0, 8.5])
            if action == "tighten":
                new_hi = _clamp(hi - abs(hi) * MAX_STEP, 2.0, hi)
            else:
                new_hi = _clamp(hi + abs(hi) * MAX_STEP, hi, 9.8)
            if abs(new_hi - hi) > 0.05:
                mm["gap_pct_range"] = [lo, round(new_hi, 2)]
                applied.append({"key": "morning.gap_pct_range[1]", "old": hi,
                                "new": round(new_hi, 2), "why": p})
        elif target == "tail_1430" and action in ("tighten", "loosen"):
            tm = rules.setdefault("tail", {})
            hi = float(tm.get("max_change_pct", 5.0))
            if action == "tighten":
                new_hi = _clamp(hi - abs(hi) * MAX_STEP, 1.0, hi)
            else:
                new_hi = _clamp(hi + abs(hi) * MAX_STEP, hi, 9.0)
            if abs(new_hi - hi) > 0.05:
                tm["max_change_pct"] = round(new_hi, 2)
                applied.append({"key": "tail.max_change_pct", "old": hi,
                                "new": round(new_hi, 2), "why": p})
    if applied:
        rules["version"] = f"v1.3-{datetime.now():%Y%m%d}"
        rules_mod.save_rules(rules)
    log = _load_log()
    log.append({"at": datetime.now().isoformat(timespec="seconds"),
                "applied": applied, "plan": plan})
    _save_log(log)
    return {"applied": applied, "plan": plan}


def write_evolution_doc() -> str:
    """把进化日志渲染成 evolution/EVOLUTION.md。"""
    from config import rules as rules_mod
    rules = rules_mod.load_rules()
    plan = plan_evolution()
    log = _load_log()
    lines = [f"# LocModel 自我进化记录 {datetime.now():%Y-%m-%d}", "",
             f"- 当前规则版本：{rules.get('version')}",
             f"- 已验证样本：{plan['sample']}",
             f"- 判断：{plan['note']}", ""]
    if log:
        lines += ["## 历史调整", "", "| 时间 | 调整 |", "|---|---|"]
        for row in log:
            for a in row.get("applied") or []:
                lines.append(f"| {row.get('at')} | {a['key']}: {a['old']} → {a['new']} |")
    else:
        lines.append("（尚无调整记录）")
    fp = EVOLVE_DIR / "EVOLUTION.md"
    fp.write_text("\n".join(lines), encoding="utf-8")
    return str(fp)
