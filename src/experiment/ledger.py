"""统一台账：append-only 哈希链，字段固定，只读校验。

写入即锁定：每条记录记录 record_hash 与前一条的 prev_hash，形成哈希链；
任何事后修改都会破坏后续链，校验可发现。复盘侧只读，通过 read 接口读取。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import LedgerRecord, content_hash

LEDGER_DIR = "var/experiment"


def ledger_path(base_dir: Optional[str] = None) -> Path:
    return Path(base_dir or LEDGER_DIR) / "ledger.jsonl"


def _ensure_dir(base_dir: str) -> None:
    os.makedirs(base_dir, exist_ok=True)


def read_records(base_dir: Optional[str] = None) -> List[LedgerRecord]:
    """读取全部台账记录（复盘只读入口）。"""
    path = ledger_path(base_dir)
    if not path.exists():
        return []
    out: List[LedgerRecord] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        out.append(LedgerRecord(
            seq=d["seq"], kind=d["kind"], date=d["date"], payload=d["payload"],
            record_hash=d["record_hash"], prev_hash=d["prev_hash"], created_at=d["created_at"]))
    return out


def verify_chain(base_dir: Optional[str] = None) -> Dict[str, Any]:
    """校验哈希链完整性；返回 {ok, broken_at, total}。"""
    records = read_records(base_dir)
    prev = ""
    for i, r in enumerate(records):
        expect = content_hash({"kind": r.kind, "date": r.date, "payload": r.payload, "prev_hash": r.prev_hash})
        if expect != r.record_hash or r.prev_hash != prev:
            return {"ok": False, "broken_at": i, "total": len(records)}
        prev = r.record_hash
    return {"ok": True, "broken_at": None, "total": len(records)}


def append_record(kind: str, date: str, payload: Dict[str, Any],
                  base_dir: Optional[str] = None,
                  unique_key: Optional[str] = None) -> LedgerRecord:
    """追加一条台账记录；记录哈希链锁定，返回写入的记录。

    unique_key 非空时做幂等：同 (kind, date, unique_key) 已存在则不重复写，返回已有记录。
    用于防止调度器同日重跑/补跑产生重复成绩记录。
    """
    base = base_dir or LEDGER_DIR
    _ensure_dir(base)
    path = ledger_path(base)
    existing = read_records(base)
    if unique_key is not None:
        for r in existing:
            if r.kind == kind and r.date == date and r.payload.get("_uk") == unique_key:
                return r
    seq = len(existing) + 1
    prev_hash = existing[-1].record_hash if existing else ""
    stored = dict(payload)
    if unique_key is not None:
        stored["_uk"] = unique_key
    rec = LedgerRecord(
        seq=seq, kind=kind, date=date, payload=stored,
        record_hash=content_hash({"kind": kind, "date": date, "payload": stored, "prev_hash": prev_hash}),
        prev_hash=prev_hash)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "seq": rec.seq, "kind": rec.kind, "date": rec.date, "payload": rec.payload,
            "record_hash": rec.record_hash, "prev_hash": rec.prev_hash, "created_at": rec.created_at,
        }, ensure_ascii=False) + "\n")
    return rec


def records_of_kind(kind: str, base_dir: Optional[str] = None) -> List[LedgerRecord]:
    return [r for r in read_records(base_dir) if r.kind == kind]
