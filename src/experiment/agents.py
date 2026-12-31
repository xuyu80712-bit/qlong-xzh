"""四个独立选股智能体（DEC-001）。

三独立：独立决策、独立组合、独立归因。每个智能体是隔离实例，各自维护虚拟持仓与资金曲线，
互不共享引用、互不通信；统一接收主系统 15:30 快照，统一提交格式，提交即锁定。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import REASON_LABELS, SNAPSHOT_TIME
from .models import MarketSnapshot, Pick, Submission

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "var" / "experiment" / "agents"

# 注意：治理收口（GOV-005）后，真正的四路通道是 config.CHANNELS
# （LocModel/QwenGoStocks/RaccoonStocks/finance-select），由 channels.py 读取。
# 这里的 SelectionAgent 仅作为「提交对象」的通用构造/校验工具（供测试与复用），
# 不再承担「四体策略分工」的语义。
AGENT_IDS = ("A", "B", "C", "D")

# 策略函数：接收快照，返回次日组合的 picks 列表（框架注入；具体策略由各智能体实现）
Strategy = Callable[[MarketSnapshot], List[Pick]]


def _validate(sub: Submission) -> None:
    """提交红线校验：权重总和、单票上限、理由标签合法、空仓需说明。"""
    total = round(sum(p.weight for p in sub.picks), 4)
    if sub.picks and abs(total - sub.total_position) > 0.01:
        raise ValueError(f"组合权重总和 {total} 与总仓位 {sub.total_position} 不一致")
    if sub.total_position < 0 or sub.total_position > 1.0:
        raise ValueError(f"总仓位 {sub.total_position} 越界（应为 0~1）")
    for p in sub.picks:
        if not (0 < p.weight <= 1.0):
            raise ValueError(f"股票 {p.code} 权重 {p.weight} 越界（应为 (0,1]）")
        if p.weight > sub.max_single_weight + 1e-9:
            raise ValueError(f"股票 {p.code} 权重 {p.weight} 超过单票上限 {sub.max_single_weight}")
        if p.reason_label not in REASON_LABELS:
            raise ValueError(f"理由标签 {p.reason_label!r} 不在允许范围 {REASON_LABELS}")
    if not sub.picks and not sub.risk_note:
        raise ValueError("空仓提交必须在风险自评中说明原因")


class SelectionAgent:
    """一个独立选股智能体。策略可注入，提交即锁定。"""

    def __init__(self, agent_id: str, strategy: Optional[Strategy] = None,
                 base_dir: Optional[Path] = None):
        if agent_id not in AGENT_IDS:
            raise ValueError(f"智能体标识须为 {AGENT_IDS} 之一，收到 {agent_id!r}")
        self.agent_id = agent_id
        self.strategy = strategy or (lambda snap: [])
        self.base_dir = Path(base_dir) if base_dir else AGENT_DIR / agent_id
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._snapshot_hash: Optional[str] = None

    # ------------------------------------------------------------ 提交
    def submit(self, snap: MarketSnapshot, risk_note: str = "",
               max_single_weight: float = 0.40, now: Optional[datetime] = None) -> Submission:
        """基于统一快照独立决策并生成锁定提交。策略只允许读取 snap，不接触盘中/他人数据。"""
        picks = list(self.strategy(snap))
        total = round(sum(p.weight for p in picks), 4)
        sub = Submission(
            agent=self.agent_id, date=snap.date, snapshot_time=snap.snapshot_time,
            snapshot_hash=snap.hash, picks=picks, total_position=min(total, 1.0),
            cash=round(max(0.0, 1.0 - total), 4),
            max_single_weight=max_single_weight, risk_note=risk_note,
            submitted_at=(now or datetime.now()).isoformat(timespec="seconds"))
        _validate(sub)
        self._persist(sub)
        return sub

    def _persist(self, sub: Submission) -> None:
        path = self.base_dir / f"{sub.date}.json"
        path.write_text(json.dumps({
            "agent": sub.agent, "date": sub.date, "snapshot_time": sub.snapshot_time,
            "snapshot_hash": sub.snapshot_hash,
            "picks": [p.__dict__ for p in sub.picks],
            "total_position": sub.total_position, "cash": sub.cash,
            "max_single_weight": sub.max_single_weight, "risk_note": sub.risk_note,
            "submitted_at": sub.submitted_at, "hash": sub.hash,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------ 隔离状态
    def history(self) -> List[Dict[str, Any]]:
        """本智能体自己的历史提交（隔离：不读其他智能体）。"""
        out = []
        for p in sorted(self.base_dir.glob("*.json")):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        return out

    def latest(self) -> Optional[Dict[str, Any]]:
        h = self.history()
        return h[-1] if h else None


def make_agents(strategies: Optional[Dict[str, Strategy]] = None) -> Dict[str, SelectionAgent]:
    """按 A/B/C/D 创建四个隔离智能体；strategies 缺省的智能体返回空组合（待填充策略）。"""
    return {aid: SelectionAgent(aid, strategies.get(aid) if strategies else None) for aid in AGENT_IDS}
