"""数据模型：数据快照、选股提交、逐票结果、台账记录。

选股提交一经生成即带时间戳 + 内容哈希，提交后锁定、不可修改；复盘侧只读。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional


def content_hash(obj: Any) -> str:
    """对对象做规范化 JSON 序列化后计算 SHA-256，用于提交/快照的内容锁定。"""
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 数据快照
@dataclass(frozen=True)
class SnapshotQuote:
    """快照内单只股票的可交易行情（15:30 时点）。"""
    code: str
    name: str
    close: Optional[float] = None
    prev_close: Optional[float] = None
    pct_chg: Optional[float] = None
    turnover: Optional[float] = None
    volume_ratio: Optional[float] = None
    float_mv: Optional[float] = None
    sector: str = ""


@dataclass(frozen=True)
class MarketSnapshot:
    """主系统每日 15:30 下发的统一数据快照（可交易池 + 行情）。"""
    date: str
    snapshot_time: str
    quotes: List[SnapshotQuote] = field(default_factory=list)
    generated_at: str = ""
    source: str = ""

    @property
    def hash(self) -> str:
        return content_hash({"date": self.date, "snapshot_time": self.snapshot_time,
                             "quotes": [asdict(q) for q in self.quotes]})

    def code_to_quote(self) -> Dict[str, SnapshotQuote]:
        return {q.code: q for q in self.quotes}


# ---------------------------------------------------------------- 选股提交
@dataclass(frozen=True)
class Pick:
    """次日组合中的一条选股（DEC-001 统一提交格式）。"""
    code: str
    name: str
    weight: float
    reason_label: str
    hold_period: int
    reason: str
    ref_price: Optional[float] = None      # 通道档案里的参考价（只读保留，供参考）


@dataclass(frozen=True)
class Submission:
    """一个选股智能体的当日提交，提交即锁定。"""
    agent: str
    date: str
    snapshot_time: str
    snapshot_hash: str
    picks: List[Pick]
    total_position: float
    cash: float
    max_single_weight: float
    risk_note: str
    submitted_at: str = ""

    @property
    def hash(self) -> str:
        return content_hash({
            "agent": self.agent, "date": self.date, "snapshot_time": self.snapshot_time,
            "snapshot_hash": self.snapshot_hash,
            "picks": [asdict(p) for p in self.picks],
            "total_position": self.total_position, "cash": self.cash,
            "max_single_weight": self.max_single_weight, "risk_note": self.risk_note,
        })


# ---------------------------------------------------------------- 逐票点评 / 异常 / 成绩
@dataclass(frozen=True)
class PickReview:
    """逐票点评：理由标签 + 结果 + 自洽性。"""
    agent: str
    code: str
    name: str
    reason_label: str
    result: Optional[float] = None          # 该票次日收益率
    coherent: Optional[bool] = None          # 理由与结果是否自洽


@dataclass(frozen=True)
class Anomaly:
    """异常项（记录/上报，不下达整改令）。"""
    kind: str
    agents: List[str]
    description: str
    disposition: str = "记录"               # 记录 / 上报


@dataclass(frozen=True)
class DailyScore:
    """某智能体某日的成绩（统一考核口径）。"""
    agent: str
    date: str
    next_day_return: Optional[float] = None
    week_return: Optional[float] = None
    max_drawdown: Optional[float] = None
    win_rate: Optional[float] = None
    turnover: Optional[float] = None
    rank: Optional[int] = None


# ---------------------------------------------------------------- 台账记录
@dataclass(frozen=True)
class LedgerRecord:
    """统一台账的一条记录：字段固定，不可事后修改。"""
    seq: int
    kind: str                              # snapshot / submission / review / anomaly / score / report
    date: str
    payload: Dict[str, Any]
    record_hash: str
    prev_hash: str
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
