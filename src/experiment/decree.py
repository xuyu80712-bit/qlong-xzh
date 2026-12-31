"""DEC-001 指令发布：每天 15:40 把当日选股智能体通用指令写入统一文件夹，供四路读取。

统一文件夹：AGENT-REVIEW/decrees/
    2026-12-31.md      当日 DEC-001 指令（各路读取这个）
    2026-12-31.json    元数据（指令编号、标题、签发时间、sha256、生效时间）
    latest.md          最新一份（软链/副本）

源文件：LocModel/DEC-001-选股智能体通用指令.md（四份内容一致，已校验哈希相同）
汇总：AGENT-REVIEW/decree_publish.py 发布脚本；launcher 15:40 触发。
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[2]
DECREE_DIR = ROOT / "AGENT-REVIEW" / "decrees"
SOURCE = ROOT / "LocModel" / "DEC-001-选股智能体通用指令.md"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def publish(date: str, out_dir: Optional[Path] = None) -> Dict[str, Any]:
    """发布当日 DEC-001 指令到统一文件夹，返回 {status, path, sha256, ...}。

    date: YYYY-MM-DD。重复发布幂等（同日期覆盖写）。
    """
    day = date
    target = Path(out_dir) if out_dir else DECREE_DIR
    target.mkdir(parents=True, exist_ok=True)

    if not SOURCE.exists():
        return {"status": "skip", "reason": f"源指令不存在：{SOURCE}"}
    content = SOURCE.read_text(encoding="utf-8")
    digest = _sha256(content)

    md_path = target / f"{day}.md"
    md_path.write_text(content, encoding="utf-8")
    meta = {
        "decree": "DEC-001",
        "title": "选股智能体通用指令",
        "date": day,
        "published_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sha256": digest,
        "receivers": ["LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select"],
        "source": str(SOURCE.relative_to(ROOT)).replace("\\", "/"),
    }
    (target / f"{day}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    # 最新一份（副本，便于各路只读 latest.md）
    latest = target / "latest.md"
    if not latest.exists() or latest.read_text(encoding="utf-8") != content:
        shutil.copyfile(md_path, latest)
    return {"status": "ok", "date": day, "path": str(md_path),
            "sha256": digest, "receivers": meta["receivers"]}


def latest_text(out_dir: Optional[Path] = None) -> Optional[str]:
    """读取最新指令正文；无则返回 None。"""
    target = Path(out_dir) if out_dir else DECREE_DIR
    p = target / "latest.md"
    return p.read_text(encoding="utf-8") if p.exists() else None
