"""历史个股档案：只读查询从 qilong-next 迁移过来的资金画像 / 股性 / 事件档案库。

数据源（data/legacy/，SQLite 只读 immutable=1）：
- stock_profile.db：capital_daily（资金分单日线）、stock_profile（资金画像汇总）、stock_meta（摘帽标记）
- stock_character.db：stock_character（股性特征，按 as_of_date + window_days 存快照）
- archive.db：stock_info（历史股票简称）、events（涨停/生命周期事件）、alerts、track

口径原则：
- 所有金额保留原始单位并显式标注，元→万元统一 /1e4 后四舍五入到 2 位；
- 样本不足（首板样本 <5 或 character_unknown=1）时胜率/晋级率留空，不伪造 0；
- 缺失记录返回 available=False 与 warnings，不臆造数值。
"""
import logging
import os
import sqlite3
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

LEGACY_DIR = os.path.join("data", "legacy")
_DB_FILES = {
    "capital": "stock_profile.db",
    "character": "stock_character.db",
    "archive": "archive.db",
}

CAPITAL_SUMMARY_FIELDS = [
    ("as_of", "as_of"),
    ("days", "days"),
    ("last_date", "last_date"),
    ("consecutive_inflow_days", "consecutive_inflow_days"),
    ("latest_n002_pct", "latest_n002_pct"),
    ("elg_net_5d_wan", "elg_net_5d_wan"),
    ("lg_net_5d_wan", "lg_net_5d_wan"),
    ("main_net_5d_wan", "main_net_5d_wan"),
    ("retail_net_5d_wan", "retail_net_5d_wan"),
]

CHARACTER_FIELDS = [
    "first_board_n", "first_board_next_win_rate", "first_board_next_avg_premium",
    "limit_up_then_break_rate", "max_consecutive_boards", "promotion_rate",
    "promotion_n", "avg_amount_wan", "activity_amplitude", "theme_count",
    "high_pos_first_board_n", "low_pos_first_board_n", "drift_flag",
    "character_unknown", "stock_high_open_rate", "high_open_n",
]


def market_of(code: str) -> str:
    """把 6 位 A 股代码映射为历史库 market 前缀：sh / sz / bj。"""
    code = str(code).strip()
    if code.startswith(("920", "4", "8")):
        return "bj"
    if code.startswith(("6", "9", "5")):
        return "sh"
    return "sz"


def fmt_date(v: Any) -> Optional[str]:
    """YYYYMMDD → YYYY-MM-DD；空值返回 None。"""
    s = str(v or "").strip()
    if not s or s == "None":
        return None
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def _connect(key: str) -> Optional[sqlite3.Connection]:
    path = os.path.join(LEGACY_DIR, _DB_FILES[key])
    if not os.path.isfile(path):
        return None
    con = sqlite3.connect(f"file:{path.replace(os.sep, '/')}?immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(key: str, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    con = _connect(key)
    if con is None:
        return []
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except sqlite3.Error as e:
        logger.warning("历史档案查询失败（%s）：%s", key, e)
        return []
    finally:
        con.close()


def get_stock_info(code: str) -> Optional[Dict[str, Any]]:
    """从历史档案取股票简称与上市日期（archive.db.stock_info）。"""
    rows = _rows("archive",
                 "SELECT code, name, list_date FROM stock_info WHERE code=? ORDER BY list_date DESC LIMIT 1",
                 (str(code).strip(),))
    if not rows:
        return None
    r = rows[0]
    return {"code": r["code"], "name": r["name"], "list_date": fmt_date(r["list_date"])}


def get_capital_profile(code: str, daily_limit: int = 20) -> Dict[str, Any]:
    """资金画像汇总 + 最近 N 日资金分单日线。"""
    code = str(code).strip()
    market = market_of(code)
    out: Dict[str, Any] = {
        "available": False, "as_of": None, "summary": None, "daily": [],
        "unit": "万元（原始元字段已换算）", "warnings": [],
    }
    rows = _rows("capital",
                 "SELECT * FROM stock_profile WHERE market=? AND code=? ORDER BY as_of DESC LIMIT 1",
                 (market, code))
    if not rows:
        out["warnings"].append("历史资金画像库无该代码汇总记录")
    else:
        r = rows[0]
        summary = {name: (fmt_date(r[src]) if name in ("as_of", "last_date") else r[src])
                   for name, src in CAPITAL_SUMMARY_FIELDS}
        for src in ("flow_5d_yuan", "flow_10d_yuan", "flow_15d_yuan", "latest_n001_yuan"):
            summary[src.replace("_yuan", "_wan")] = (
                round(r[src] / 1e4, 2) if r[src] is not None else None)
        out["available"] = True
        out["as_of"] = summary["as_of"]
        out["summary"] = summary

    daily = _rows("capital",
                  "SELECT * FROM capital_daily WHERE market=? AND code=? ORDER BY date DESC LIMIT ?",
                  (market, code, max(1, min(int(daily_limit), 120))))
    out["daily"] = [
        {
            **{k: fmt_date(r[k]) if k == "date" else r[k]
               for k in ("date", "close", "n001", "n002", "n003", "n005", "n007",
                         "net_mf", "main_net", "retail_net")},
            "main_net_wan": round(r["main_net"] / 1e4, 2) if r["main_net"] is not None else None,
        }
        for r in reversed(daily)
    ]
    if not out["daily"]:
        out["warnings"].append("历史资金分单日线无该代码记录")
    return out


def get_character(code: str, as_of: Optional[str] = None) -> Dict[str, Any]:
    """最新股性快照（125/250 日双窗口）；样本不足不提供胜率。"""
    code = str(code).strip()
    out: Dict[str, Any] = {
        "available": False, "as_of": None, "windows": {}, "warnings": [],
    }
    if as_of:
        target = _rows("character",
                       "SELECT MAX(as_of_date) AS d FROM stock_character WHERE code=? AND as_of_date<=?",
                       (code, str(as_of).replace("-", "")))
    else:
        target = _rows("character",
                       "SELECT MAX(as_of_date) AS d FROM stock_character WHERE code=?", (code,))
    latest = (target[0].get("d") if target else None)
    if not latest:
        out["warnings"].append("历史股性库无该代码记录")
        return out
    rows = _rows("character",
                 "SELECT * FROM stock_character WHERE code=? AND as_of_date=? ORDER BY window_days",
                 (code, latest))
    out["available"] = True
    out["as_of"] = fmt_date(latest)
    for r in rows:
        win = int(r["window_days"] or 0)
        n = int(r["first_board_n"] or 0)
        unknown = bool(r["character_unknown"])
        insufficient = n < 5 or unknown
        analysis = None if insufficient else {
            k: r[k] for k in CHARACTER_FIELDS
            if k not in ("window_days",) and r[k] is not None
        }
        out["windows"][f"{win}d"] = {
            "window_days": win, "first_board_n": n,
            "sufficient": not insufficient, "analysis": analysis,
        }
        if insufficient:
            out["warnings"].append(f"{win} 日窗口首板样本 n={n}，胜率/晋级率留空")
    return out


def get_legacy_events(code: str, limit: int = 5) -> List[Dict[str, Any]]:
    """历史涨停/生命周期事件（archive.db.events）。"""
    rows = _rows("archive",
                 "SELECT enter_date, enter_kind, limit_count, status, window_end, finished_date "
                 "FROM events WHERE code=? ORDER BY enter_date DESC LIMIT ?",
                 (str(code).strip(), max(1, min(int(limit), 50))))
    return [
        {
            "enter_date": fmt_date(r["enter_date"]),
            "enter_kind": r["enter_kind"],
            "limit_count": r["limit_count"],
            "status": r["status"],
            "window_end": fmt_date(r["window_end"]),
            "finished_date": fmt_date(r["finished_date"]),
        }
        for r in rows
    ]


def get_meta(code: str) -> Optional[Dict[str, Any]]:
    """摘帽/安全标记（stock_profile.db.stock_meta）。"""
    rows = _rows("capital", "SELECT * FROM stock_meta WHERE market=? AND code=? LIMIT 1",
                 (market_of(code), str(code).strip()))
    if not rows:
        return None
    r = rows[0]
    return {"un_st": bool(r["un_st"]), "un_st_date": fmt_date(r["un_st_date"]),
            "un_st_reason": r["un_st_reason"], "un_st_check": r["un_st_check"]}


def get_legacy_profile(code: str) -> Dict[str, Any]:
    """汇总单只股票的历史资金画像、股性档案、摘帽与事件记录。"""
    code = str(code).strip()
    capital = get_capital_profile(code)
    character = get_character(code)
    events = get_legacy_events(code)
    info = get_stock_info(code)
    meta = get_meta(code)
    warnings = capital["warnings"] + character["warnings"]
    return {
        "available": capital["available"] or character["available"] or bool(events),
        "code": code,
        "as_of": capital["as_of"] or character["as_of"],
        "stock_info": info,
        "capital": capital,
        "character": character,
        "meta": meta,
        "events": events,
        "sources": ["data/legacy/stock_profile.db（只读）",
                    "data/legacy/stock_character.db（只读）",
                    "data/legacy/archive.db（只读）"],
        "warnings": warnings,
    }
