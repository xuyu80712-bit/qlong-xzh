"""联系文件夹自动汇报/检查（DEC-001 主系统 ↔ 四路选股智能体）。

每个通道一个联系文件夹：AGENT-REVIEW/contacts/<通道>/
    inbox.json    当日检查结果（该通道是否已提交、是否缺交、异常项）
    inbox.md      可读版

检查逻辑（只读、只记录、不下整改令）：
- 读四路当日提交（channels.read_channel）
- 谁没交 → 在它的联系文件夹写入「缺交提醒」，并在台账记 anomaly
- 谁交了 → 写入「已收到」确认
- 结果写一份总汇总 AGENT-REVIEW/contacts/_summary.json
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .channels import read_all_channels

ROOT = Path(__file__).resolve().parents[2]
CONTACTS_DIR = ROOT / "AGENT-REVIEW" / "contacts"


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _inbox(channel: str, date: str, status: str, detail: Dict[str, Any],
           out_dir: Optional[Path] = None) -> None:
    target = (Path(out_dir) if out_dir else CONTACTS_DIR) / channel
    target.mkdir(parents=True, exist_ok=True)
    rec = {"channel": channel, "date": date, "status": status,
           "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **detail}
    (target / "inbox.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    lines = [f"# {channel} 联系文件夹 · {date}", "",
             f"- 状态：{status}", f"- 检查时间：{rec['checked_at']}"]
    for k, v in detail.items():
        if isinstance(v, (str, int, float, bool)):
            lines.append(f"- {k}：{v}")
    (target / "inbox.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_and_notify(date: Optional[str] = None, slot: str = "morning",
                     out_dir: Optional[Path] = None,
                     root: Optional[Path] = None,
                     ledger: bool = True) -> Dict[str, Any]:
    """检查四路当日提交，给每个通道联系文件夹写 inbox，返回汇总。

    只记录、只提醒，不下整改令（GOV-001 红线）。
    out_dir: 联系文件夹根（默认 AGENT-REVIEW/contacts）
    root: 四路提交档案的仓库根（默认仓库根，测试可传临时目录）
    """
    from . import ledger as ledger_mod

    day = date or _today()
    subs = read_all_channels(day, slot=slot, root=root)
    report: Dict[str, Any] = {"date": day, "slot": slot, "channels": {}}
    missing: List[str] = []

    for ch, sub in subs.items():
        if sub is None:
            missing.append(ch)
            detail = {"picks": 0, "note": "当日未发现提交档案（缺交），已记录，建议自查"}
            status = "缺交"
        else:
            detail = {"picks": len(sub.picks), "note": "已收到提交"}
            status = "已交"
        _inbox(ch, day, status, detail, out_dir=out_dir)
        report["channels"][ch] = {"status": status, **detail}

    report["missing"] = missing
    if ledger and missing:
        for ch in missing:
            ledger_mod.append_record("anomaly", day, {
                "kind": "缺交", "agents": [ch],
                "description": f"{ch} 当日({day} {slot})未提交选股档案",
                "disposition": "记录/已通知联系文件夹",
            }, unique_key=f"missing:{ch}:{slot}")
    return report
