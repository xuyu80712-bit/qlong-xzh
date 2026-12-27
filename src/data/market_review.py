"""
大盘复盘接入：只读读取 Daily Stock Analysis.exe 的 SQLite 数据库，
把 report_type='market_review' 的复盘规范化后落地到本系统本地存储。

源库路径默认 G:\\TSP\\Daily Stock Analysis\\data\\stock_analysis.db，
可用环境变量 DSA_DB_PATH 或函数参数覆盖；本模块绝不修改源库。
"""
import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DEFAULT_DB_PATH = os.path.join("G:\\", "TSP", "Daily Stock Analysis", "data", "stock_analysis.db")
DEFAULT_STORE_PATH = os.path.join("var", "market_reviews.json")
_SOURCE_NAME = "Daily Stock Analysis.exe"
_lock = threading.Lock()


def resolve_db_path(db_path: Optional[str] = None) -> str:
    """确定源库路径：显式参数 > 环境变量 DSA_DB_PATH > 默认安装路径"""
    return db_path or os.getenv("DSA_DB_PATH") or DEFAULT_DB_PATH


def _load_json(text: Optional[str]) -> Dict[str, Any]:
    if not text:
        return {}
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _normalize_row(row: Dict[str, Any], db_path: str) -> Optional[Dict[str, Any]]:
    """把 analysis_history 的一行规范化为系统内统一的复盘结构"""
    ctx = _load_json(row.get("context_snapshot"))
    raw = _load_json(row.get("raw_result"))
    payload = ctx.get("market_review_payload")
    if not isinstance(payload, dict):
        payload = {}

    report_date = payload.get("date") or (row.get("analysis_summary") or "")[:10]
    if not report_date:
        created = str(row.get("created_at") or "")
        report_date = created[:10]
    if not _DATE_RE.match(report_date or ""):
        return None

    markdown = (payload.get("markdown_report")
                or row.get("news_content")
                or raw.get("news_summary")
                or "")
    light = payload.get("market_light") or ctx.get("market_light_snapshots", {}).get("cn", {})

    return {
        "date": report_date,
        "title": payload.get("title") or f"{report_date} 大盘复盘",
        "generated_at": payload.get("generated_at") or str(row.get("created_at") or ""),
        "created_at": str(row.get("created_at") or ""),
        "db_id": row.get("id"),
        "market_light": {
            "score": light.get("score"),
            "status": light.get("status"),
            "label": light.get("label"),
            "temperature_label": light.get("temperature_label"),
            "guidance": light.get("guidance"),
            "reasons": light.get("reasons") or [],
            "dimensions": light.get("dimensions") or {},
        },
        "breadth": payload.get("breadth") or {},
        "summary": payload.get("summary") or {},
        "indices": payload.get("indices") or [],
        "sectors": payload.get("sectors") or {},
        "concepts": payload.get("concepts") or {},
        "style_rotation": payload.get("style_rotation") or {},
        "next_day_plan": payload.get("next_day_plan") or {},
        "sections": payload.get("sections") or [],
        "markdown_report": markdown,
        "source": _SOURCE_NAME,
        "db_path": db_path,
    }


def read_reviews(db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """只读解析源库全部大盘复盘；同一交易日多次生成时保留最新一条，按日期倒序"""
    path = resolve_db_path(db_path)
    if not os.path.isfile(path):
        return []
    # 源库路径可能含空格，用 as_uri() 做百分号编码，避免 sqlite3 URI 解析失败
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM analysis_history "
            "WHERE report_type = 'market_review' OR code = 'MARKET' "
            "ORDER BY created_at ASC, id ASC"
        ).fetchall()
    except sqlite3.Error as e:
        logger.warning("读取大盘复盘源库失败（%s）：%s", path, e)
        return []
    finally:
        conn.close()

    latest: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        item = _normalize_row(dict(r), path)
        if item:
            latest[item["date"]] = item
    return sorted(latest.values(), key=lambda x: x["date"], reverse=True)


def _read_store(store_path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(store_path):
        return []
    try:
        with open(store_path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write_store(store_path: str, data: List[Dict[str, Any]]) -> None:
    parent = os.path.dirname(os.path.abspath(store_path))
    os.makedirs(parent, exist_ok=True)
    tmp = store_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, store_path)


def sync_market_reviews(store_path: str = DEFAULT_STORE_PATH,
                        db_path: Optional[str] = None) -> Dict[str, Any]:
    """把源库复盘同步进本系统本地存储（按日期更新/新增，不删除已有历史）"""
    incoming = read_reviews(db_path)
    with _lock:
        existing = _read_store(store_path)
        merged = {item["date"]: item for item in existing if isinstance(item, dict) and item.get("date")}
        added = 0
        updated = 0
        for item in incoming:
            old = merged.get(item["date"])
            if old is None:
                added += 1
            elif old.get("generated_at") != item.get("generated_at") or old.get("markdown_report") != item.get("markdown_report"):
                updated += 1
            merged[item["date"]] = item
        ordered = sorted(merged.values(), key=lambda x: x["date"], reverse=True)
        if incoming or not os.path.isfile(store_path):
            _write_store(store_path, ordered)
    return {
        "added": added,
        "updated": updated,
        "total": len(ordered),
        "latest_date": ordered[0]["date"] if ordered else None,
        "source": _SOURCE_NAME,
        "db_path": resolve_db_path(db_path),
        "db_available": bool(incoming),
    }


def load_reviews(store_path: str = DEFAULT_STORE_PATH,
                 db_path: Optional[str] = None,
                 auto_sync: bool = True) -> List[Dict[str, Any]]:
    """读取系统内复盘；本地为空时自动尝试从源库同步一次"""
    data = _read_store(store_path)
    if not data and auto_sync:
        sync_market_reviews(store_path, db_path)
        data = _read_store(store_path)
    return sorted(data, key=lambda x: x.get("date", ""), reverse=True)


def get_review(date: Optional[str] = None,
               store_path: str = DEFAULT_STORE_PATH,
               db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """取指定交易日（YYYY-MM-DD）复盘，不传日期则取最新"""
    reviews = load_reviews(store_path, db_path)
    if date:
        for item in reviews:
            if item.get("date") == date:
                return item
        return None
    return reviews[0] if reviews else None


def reviewed_dates(store_path: str = DEFAULT_STORE_PATH) -> List[str]:
    return [item["date"] for item in load_reviews(store_path, auto_sync=False)]


def format_report_time(value: str) -> str:
    """把 ISO 时间格式化为可读字符串，无法解析时原样返回"""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value[:19]
