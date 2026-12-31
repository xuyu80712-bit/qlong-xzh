"""四路通道提交读取（只读，不改不补）。

按 SUBMISSION_FORMAT.md 的字段兼容映射，把四路各通道的真实档案归一化为统一 Pick：
- code: code / ts_code（去后缀）
- reference_price: ref_price / price / open / buy_price / snapshot_price
- reason: reasons / why / selection_reason
- risk: risks / risk / notes
- generated_at: generated_at / run_at
读不到的字段留空，绝不替通道补数据、不修改原档案。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import CHANNEL_PATHS, CHANNELS
from .models import Pick, Submission

ROOT = Path(__file__).resolve().parents[2]


def _pick_code(item: Dict[str, Any]) -> str:
    raw = item.get("code") or item.get("ts_code") or ""
    return str(raw).split(".")[0].zfill(6) if raw else ""


def _pick_price(item: Dict[str, Any]) -> Optional[float]:
    for k in ("ref_price", "reference_price", "price", "open", "buy_price", "snapshot_price", "now"):
        v = item.get(k)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def _pick_reason(item: Dict[str, Any]) -> str:
    for k in ("reasons", "why", "selection_reason", "reason"):
        v = item.get(k)
        if isinstance(v, list):
            return "；".join(str(x) for x in v)
        if isinstance(v, str) and v:
            return v
    return ""


def _pick_risk(item: Dict[str, Any]) -> str:
    for k in ("risks", "risk", "notes"):
        v = item.get(k)
        if isinstance(v, list):
            return "；".join(str(x) for x in v)
        if isinstance(v, str) and v:
            return v
    return ""


def _channel_of(data: Dict[str, Any], fallback: str) -> str:
    return str(data.get("channel") or fallback)


def read_channel(channel: str, date: str, slot: str = "morning",
                 root: Optional[Path] = None) -> Optional[Submission]:
    """读取某通道某日某时段的提交；文件不存在或无法解析返回 None（不抛异常）。"""
    tpl = CHANNEL_PATHS.get(channel, {}).get(slot)
    if not tpl:
        return None
    base = Path(root) if root else ROOT
    path = base / tpl.format(date=date.replace("-", ""))
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    raw_picks = data.get("picks") or []
    n = len(raw_picks) or 1
    picks: List[Pick] = []
    for item in raw_picks:
        code = _pick_code(item)
        if not code:
            continue
        picks.append(Pick(
            code=code, name=str(item.get("name") or code),
            weight=round(1.0 / n, 4),          # 只读档案未给权重，等权近似
            reason_label="打板" if channel == "QwenGoStocks" else "其他",
            hold_period=1,
            reason=_pick_reason(item),
            ref_price=_pick_price(item),        # 参考价保留，供参考
        ))

    status = str(data.get("status") or "")
    no_pick_reason = str(data.get("no_pick_reason") or "")
    risk_note = no_pick_reason or ("；".join(str(g) for g in (data.get("gaps") or [])))
    total = round(sum(p.weight for p in picks), 4)
    return Submission(
        agent=channel, date=date, snapshot_time=str(data.get("trade_date") or ""),
        snapshot_hash="", picks=picks, total_position=min(total, 1.0),
        cash=round(max(0.0, 1.0 - total), 4), max_single_weight=1.0,
        risk_note=risk_note,
        submitted_at=str(data.get("generated_at") or data.get("run_at") or ""))


def read_all_channels(date: str, slot: str = "morning",
                      root: Optional[Path] = None) -> Dict[str, Optional[Submission]]:
    """读取四路某日某时段提交；缺失通道值为 None。"""
    return {ch: read_channel(ch, date, slot, root) for ch in CHANNELS}


def channels_with_submission(date: str, slot: str = "morning",
                             root: Optional[Path] = None) -> List[str]:
    """返回某日某时段有提交的通道列表。"""
    return [ch for ch, sub in read_all_channels(date, slot, root).items() if sub is not None]
