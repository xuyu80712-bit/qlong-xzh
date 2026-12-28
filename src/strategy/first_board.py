"""昨日首板池：竞价/早盘选股的候选池口径。

老板口径：「早盘选股是昨天的首板基础上选股」。
首板 = 上一交易日涨停且「连续涨停天数 = 1」（前一日未涨停）；
连续 2 天及以上为连板，须从候选池剔除，避免概念混淆。

判定数据（v2 主通道）：15:30 全市场涨停建档 var/limitup_archive/<date>.json
（东方财富妙想 mx_stocks_screener，含连续涨停天数、首板/2板标记、封单、首封时间、行业与概念）。
旧通道（归档缺失时降级）：东方财富妙想 mx_ashare_finance_data 返回「是否涨停 / 连续涨停天数 /
涨跌幅」日线 sheet，候选起点为关注池跟踪快照 var/watchlist_snapshots/<date>.json 的涨停清单。
首板池落盘 var/auction_picks/prev_day_first_board.json，供 auction_picks 复用。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.data import watchlist

ROOT = Path(__file__).resolve().parents[2]
PICK_DIR = ROOT / "var" / "auction_picks"
POOL_FILE = PICK_DIR / "prev_day_first_board.json"
ARCHIVE_DIR = ROOT / "var" / "limitup_archive"
PROVIDER = "东方财富妙想 mx_ashare_finance_data（经 MXClient 直连）"
ARCHIVE_PROVIDER = "东方财富妙想 mx_stocks_screener（全市场涨停建档 var/limitup_archive/<date>.json）"
MAINBOARD_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")

_CODE_RE = re.compile(r"\(?(\d{6})\.(?:SZ|SH|BJ)\)?")
_DATE_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})(?:\(日\))?\s*$")


def parse_limitup_streak(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """解析妙想日线 sheet → {code: {dates, streak_by_date, limit_up_by_date, change_by_date}}。"""
    out: Dict[str, Dict[str, Any]] = {}
    for sheet in (data.get("data") or []):
        if not isinstance(sheet, dict):
            continue
        cols = [str(c) for c in (sheet.get("columns") or [])]
        code = None
        date_cols: List[Tuple[int, str]] = []
        for idx, col in enumerate(cols):
            cm = _CODE_RE.search(col)
            if cm and code is None:
                code = cm.group(1)
                continue
            dm = _DATE_RE.match(col)
            if dm:
                date_cols.append((idx, dm.group(1)))
        if not code or not date_cols:
            continue
        d = out.setdefault(code, {"code": code, "name": cols[0].split("(")[0].strip(),
                                  "dates": [x[1] for x in date_cols],
                                  "streak_by_date": {}, "limit_up_by_date": {}, "change_by_date": {}})
        for row in (sheet.get("items") or []):
            if not isinstance(row, list) or not row:
                continue
            label = str(row[0]).strip()
            field = {"连续涨停天数": "streak_by_date", "是否涨停": "limit_up_by_date",
                     "涨跌幅": "change_by_date"}.get(label)
            if not field:
                continue
            for idx, dt in date_cols:
                if idx >= len(row):
                    continue
                v = row[idx]
                if field == "limit_up_by_date":
                    d[field][dt] = str(v).strip() in ("是", "True", "涨停", "1")
                else:
                    n = watchlist.parse_number(v)
                    d[field][dt] = n
    return out


def is_first_board(row: Dict[str, Any], base_date: str) -> bool:
    """纯函数：base_date 涨停且连续涨停天数恰为 1 → 首板。"""
    streak = (row.get("streak_by_date") or {}).get(base_date)
    limit_up = (row.get("limit_up_by_date") or {}).get(base_date)
    return streak == 1 and limit_up is True


def _prev_day_change(row: Dict[str, Any], base_date: str) -> Optional[float]:
    """取 base_date 前一交易日的涨跌幅（按日期大小比较，不依赖上游列顺序）。"""
    changes = row.get("change_by_date") or {}
    prev = sorted(d for d in changes if d < base_date)
    return changes[prev[-1]] if prev else None


def build_pool(base_date: str, streak: Dict[str, Dict[str, Any]],
               snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按连板天数构造首板池，并显式列出被剔除的连板股。"""
    snap = snapshot or watchlist.get_snapshot(base_date) or {}
    meta = {i["code"]: i for i in snap.get("items", [])}
    boards = {c: (meta.get(c) or {}).get("board", "—") for c in meta}
    first: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for code, r in sorted(streak.items()):
        item = {
            "code": code, "name": (meta.get(code) or {}).get("name") or r.get("name") or code,
            "board": boards.get(code, "—"),
            "streak_days": (r.get("streak_by_date") or {}).get(base_date),
            "is_limit_up": (r.get("limit_up_by_date") or {}).get(base_date),
            "change_pct": (r.get("change_by_date") or {}).get(base_date),
            "prev_day_change_pct": _prev_day_change(r, base_date),
            "turnover_rate": (meta.get(code) or {}).get("turnover_rate"),
            "amount_yuan": (meta.get(code) or {}).get("amount_yuan"),
        }
        (first if is_first_board(r, base_date) else excluded).append(item)
    excluded = [x for x in excluded if x["is_limit_up"] or (x["streak_days"] or 0) >= 2]
    return {
        "base_date": base_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "provider": PROVIDER,
        "snapshot_source": f"var/watchlist_snapshots/{base_date}.json",
        "definition": "首板 = 上一交易日涨停且连续涨停天数=1；连续涨停天数≥2 为连板，剔除",
        "limit_up_candidates": len(streak),
        "first_board_count": len(first),
        "excluded_count": len(excluded),
        "first_board": first,
        "excluded_limit_up": sorted(excluded, key=lambda x: -(x["streak_days"] or 0)),
        "caveats": [
            "连续涨停天数来自妙想数据浏览器字段，口径为该交易日收盘后的连板统计",
            "名称以关注池快照为准；603106 清单名「恒银股份」与行情源名「恒银科技」不一致，以 6 位代码为准",
        ],
    }


def _board_of(row: Dict[str, Any]) -> str:
    """从涨停档案的行业字段提取可读板块名（优先东财行业，其次申万行业二级）。"""
    ind = str(row.get("em_industry") or row.get("sw_industry") or "").strip()
    if not ind:
        return "—"
    parts = [p.strip() for p in ind.split("-") if p.strip()]
    return parts[1] if len(parts) >= 2 else ind


def _archive_row_to_item(row: Dict[str, Any]) -> Dict[str, Any]:
    """全市场涨停档案行 → 首板池候选条目（保留封板/资金/题材字段供早盘复核）。"""
    amount_yi = row.get("amount_yi")
    return {
        "code": row["code"], "name": row.get("name") or row["code"],
        "board": _board_of(row),
        "streak_days": row.get("streak_days"),
        "is_limit_up": True,
        "change_pct": row.get("chg_pct"),
        "prev_day_change_pct": None,
        "turnover_rate": row.get("turnover_pct"),
        "amount_yuan": round(float(amount_yi) * 1e8, 2) if amount_yi is not None else None,
        "price": row.get("price"), "float_mv_yi": row.get("float_mv_yi"),
        "main_net_wan": row.get("main_net_wan"), "vol_ratio": row.get("vol_ratio"),
        "seal_amount_yi": row.get("seal_amount_yi"), "first_seal_time": row.get("first_seal_time"),
        "concepts": row.get("concepts"), "hot_tag": bool(row.get("hot_tag")),
    }


def build_pool_from_archive(base_date: str, archive: Dict[str, Any]) -> Dict[str, Any]:
    """纯函数：从全市场涨停建档构造首板池，不再依赖关注池快照反推。"""
    rows = [r for r in (archive.get("rows") or []) if isinstance(r, dict) and r.get("code")]
    # 仅保留沪深主板、非 ST/退、非银行/证券标的，与一进二竞价口径一致
    clean = [r for r in rows
             if str(r["code"]).startswith(MAINBOARD_PREFIXES)
             and not any(k in str(r.get("name") or "").upper() for k in ("ST", "退", "S"))
             and not any(k in str(r.get("em_industry") or r.get("sw_industry") or "")
                         for k in ("银行", "证券", "券商"))]
    first: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for r in sorted(clean, key=lambda x: x["code"]):
        item = _archive_row_to_item(r)
        (first if (r.get("streak_days") == 1 or r.get("board_stage") == "首板") else excluded).append(item)
    return {
        "base_date": base_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "provider": ARCHIVE_PROVIDER,
        "snapshot_source": f"var/limitup_archive/{base_date}.json",
        "definition": "首板 = 上一交易日全市场涨停且连续涨停天数=1（主板、非ST/退、非银行证券）；连板剔除",
        "limit_up_candidates": len(clean),
        "first_board_count": len(first),
        "excluded_count": len(excluded),
        "first_board": first,
        "excluded_limit_up": sorted(excluded, key=lambda x: -(x.get("streak_days") or 0)),
        "archive_generated_at": archive.get("generated_at"),
        "caveats": [
            "首板与连板天数来自 15:30 全市场涨停建档，非关注池快照反推，覆盖全市场主板涨停股",
            "涨停原因以行业/概念代理（选股宝涨停原因接口 504 不可用）；概念与封单/首封时间见逐条字段",
        ],
    }


def _save_pool(pool: Dict[str, Any]) -> Dict[str, Any]:
    POOL_FILE.parent.mkdir(parents=True, exist_ok=True)
    POOL_FILE.write_text(json.dumps(pool, ensure_ascii=False, indent=2), encoding="utf-8")
    return pool


def refresh_pool(base_date: Optional[str] = None) -> Dict[str, Any]:
    """优先用全市场涨停建档构造首板池；归档缺失时降级旧关注池 + 妙想连板查询。"""
    if base_date:
        archive_path = ARCHIVE_DIR / f"{base_date}.json"
        archive = _read_archive(archive_path)
        if archive and (archive.get("rows") or []):
            return _save_pool(build_pool_from_archive(base_date, archive))
    from src.data.mx_client import MXClient
    snap = watchlist.get_snapshot(base_date) if base_date else None
    if snap is None:
        files = sorted((ROOT / "var" / "watchlist_snapshots").glob("*.json"))
        if not files:
            raise ValueError("无上一交易日跟踪快照，无法确定涨停候选")
        snap = json.loads(files[-1].read_text(encoding="utf-8"))
    d = snap["date"]
    codes = [x["code"] for x in (snap.get("highlights") or {}).get("limit_up", [])]
    if not codes:
        raise ValueError(f"{d} 快照无涨停候选，无法构造首板池")
    meta = {i["code"]: i for i in snap["items"]}
    parts = [f"{(meta.get(c) or {}).get('source_name') or (meta.get(c) or {}).get('name') or c}({c})" for c in codes]
    start = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=4)).strftime("%Y-%m-%d")
    query = "、".join(parts) + f" {start}至{d} 每日涨跌幅、是否涨停、连续涨停天数"
    data = MXClient().call(query)
    streak = parse_limitup_streak(data)
    if not streak:
        raise ValueError(f"妙想未返回连板数据：{str(data)[:300]}")
    pool = build_pool(d, streak, snap)
    pool["query"] = query
    pool["streak_raw"] = streak
    return _save_pool(pool)


def _read_archive(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def load_pool() -> Optional[Dict[str, Any]]:
    if not POOL_FILE.exists():
        return None
    return json.loads(POOL_FILE.read_text(encoding="utf-8"))


def candidates_from_pool(pool: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, str]]:
    """首板池 → auction_picks 候选字典 {code: {name, board}}；无池时回退关注池。"""
    p = pool or load_pool()
    if not p or not p.get("first_board"):
        return _watchlist_candidates()
    return {x["code"]: {"name": x["name"], "board": x["board"],
                        "streak_days": x["streak_days"], "tag": "昨日首板"} for x in p["first_board"]}


def _watchlist_candidates() -> Dict[str, Dict[str, str]]:
    wl = json.loads((ROOT / "var" / "watchlist.json").read_text(encoding="utf-8"))
    out: Dict[str, Dict[str, str]] = {}
    for b in wl.get("boards", []):
        for s in b.get("stocks", []):
            out[s["code"]] = {"name": s["name"], "board": b["board"]}
    return out
