# -*- coding: utf-8 -*-
"""LocModel 选股账本 -- 每次出票一行一条记录，可追溯、可验证、可统计。

存储：LocModel/ledger/picks_ledger.json（append-only，按 id 去重）
结构：{"version":1, "records":[{id, trade_date, slot, code, name, rank, score,
        reasons[], risks[], ref_price, ref_basis, base_date, created_at, ...}]}
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import LEDGER_DIR

LEDGER_FILE = LEDGER_DIR / "picks_ledger.json"
_REQUIRED = ("trade_date", "slot", "code", "name", "ref_price", "reasons")


def _load() -> dict:
    if LEDGER_FILE.exists():
        try:
            d = json.loads(LEDGER_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("records"), list):
                return d
        except Exception:
            pass
    return {"version": 1, "records": []}


def _save(d: dict) -> None:
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LEDGER_FILE)


def record(trade_date: str, slot: str, picks: List[Dict[str, Any]],
           notes: Optional[List[str]] = None, meta: Optional[Dict[str, Any]] = None) -> List[dict]:
    """写入一次出票。slot: morning_927 / tail_1430。同日同 slot 覆盖。"""
    d = _load()
    d["records"] = [r for r in d["records"]
                    if not (r.get("trade_date") == trade_date and r.get("slot") == slot)]
    out = []
    for rank, p in enumerate(picks, 1):
        rec = {
            "id": f"{trade_date}-{slot}-{p.get('code')}-{uuid.uuid4().hex[:6]}",
            "trade_date": trade_date,
            "slot": slot,
            "rank": rank,
            "code": str(p.get("code") or "")[:6],
            "name": p.get("name") or "",
            "score": p.get("score"),
            "ref_price": float(p.get("ref_price") or p.get("now") or p.get("price") or 0),
            "ref_basis": p.get("ref_basis") or "",
            "reasons": p.get("reasons") or [],
            "risks": p.get("risks") or [],
            "metrics": p.get("metrics") or {},
            "base_date": p.get("base_date") or "",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "status": "pending",
            "verify": None,
        }
        missing = [k for k in _REQUIRED if k not in rec or rec[k] in (None, "", [])]
        if missing:
            raise ValueError(f"账本记录缺少必填字段 {missing}: {rec.get('code')}")
        out.append(rec)
    d["records"].extend(out)
    if notes:
        d.setdefault("notes", {})[f"{trade_date}-{slot}"] = notes
    if meta:
        d.setdefault("meta", {})[f"{trade_date}-{slot}"] = meta
    _save(d)
    return out


def list_records(trade_date: Optional[str] = None, slot: Optional[str] = None) -> List[dict]:
    d = _load()
    out = d["records"]
    if trade_date:
        out = [r for r in out if r.get("trade_date") == trade_date]
    if slot:
        out = [r for r in out if r.get("slot") == slot]
    return out


def pending_codes() -> List[dict]:
    return [r for r in _load()["records"] if r.get("status") == "pending"]


def mark_verified(rec_id: str, verify: Dict[str, Any]) -> None:
    d = _load()
    for r in d["records"]:
        if r.get("id") == rec_id:
            r["verify"] = verify
            r["status"] = "verified"
            break
    _save(d)
