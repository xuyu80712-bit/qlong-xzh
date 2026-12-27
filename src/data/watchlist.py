"""关注池跟踪：把外部 CSV 股票清单纳入系统，并按交易日生成可追溯的跟踪快照。

口径与数据源：
- 清单来源：G:/表格_20261225.csv（板块 / 股票两列，股票形如「常山北明 (000158)」），
  可用环境变量 WATCHLIST_CSV 覆盖；导入结果落盘 var/watchlist.json（gitignored）。
- 行情来源：东方财富妙想 mx_ashare_finance_data（单次批量最多 500 只），取最近一个交易日的
  收盘价、涨跌幅、成交额、换手率；数据列头自带日期，as_of 以该日期为准，不臆造行情。
- 事件来源：本地 var/stock_news.json 最新个股利好报告，逐只匹配利好/利空明细。
- 快照落盘 var/watchlist_snapshots/<YYYY-MM-DD>.json（gitignored），同日刷新覆盖。
所有关键字段带 as_of / provider / sources；缺失项留 None 并记入 warnings，不编造数值。
"""
import csv
import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.data.mx_client import MXClient, parse_number

DEFAULT_CSV = os.environ.get("WATCHLIST_CSV", "G:/表格_20261225.csv")
DEFAULT_STORE = os.path.join("var", "watchlist.json")
SNAPSHOT_DIR = os.path.join("var", "watchlist_snapshots")
DISCLAIMER = "本结果基于公开数据与量化规则自动生成，仅供研究参考，不构成投资建议。市场有风险，投资需谨慎。"

_CODE_RE = re.compile(r"^\d{6}$")
_STOCK_RE = re.compile(r"^(.*?)\s*[（(](\d{6})[)）]\s*$")
_DATE_COL_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})(?:\(日\))?\s*$")
_CODE_COL_RE = re.compile(r"\((\d{6})(?:\.(?:SZ|SH|BJ))?\)")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_METRIC_FIELDS = {
    "收盘价": "price",
    "涨跌幅": "change_pct",
    "成交额": "amount_yuan",
    "换手率": "turnover_rate",
}
_METRICS_QUERY = "最近一个交易日的收盘价、涨跌幅、成交额、换手率"


def _read_json(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 清单解析与导入
def parse_watchlist_csv(path: str = DEFAULT_CSV) -> Dict[str, Any]:
    """解析「板块,股票」两列 CSV 为结构化关注池；跳过表头与尾部标注行。"""
    boards: List[Dict[str, Any]] = []
    skipped: List[str] = []
    seen: Dict[str, str] = {}
    duplicates: List[Dict[str, str]] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            cells = [str(c or "").strip() for c in row]
            board = cells[0] if cells else ""
            raw = cells[1] if len(cells) > 1 else ""
            if not board or board == "板块" or not raw:
                if board:
                    skipped.append(board)
                continue
            stocks: List[Dict[str, str]] = []
            for part in re.split(r"[、,，;；]", raw):
                part = part.strip()
                if not part:
                    continue
                m = _STOCK_RE.match(part)
                if not m:
                    skipped.append(part)
                    continue
                name, code = m.group(1).strip(), m.group(2)
                if not _CODE_RE.match(code):
                    skipped.append(part)
                    continue
                if code in seen:
                    duplicates.append({"code": code, "first_board": seen[code], "board": board})
                    continue
                seen[code] = board
                stocks.append({"code": code, "name": name})
            if stocks:
                boards.append({"board": board, "count": len(stocks), "stocks": stocks})
    return {
        "source": os.path.abspath(path),
        "imported_at": datetime.now().isoformat(timespec="seconds"),
        "board_count": len(boards),
        "total": sum(b["count"] for b in boards),
        "boards": boards,
        "duplicate_codes": duplicates,
        "skipped_rows": skipped,
    }


def import_watchlist(csv_path: Optional[str] = None,
                     store_path: str = DEFAULT_STORE) -> Dict[str, Any]:
    """解析并落盘关注池；CSV 只读，不修改源文件。"""
    payload = parse_watchlist_csv(csv_path or DEFAULT_CSV)
    _write_json(store_path, payload)
    return payload


def load_watchlist(store_path: str = DEFAULT_STORE) -> Optional[Dict[str, Any]]:
    return _read_json(store_path, None)


def flatten_watchlist(wl: Dict[str, Any]) -> List[Dict[str, str]]:
    """关注池 → [{code, name, board}]，跨板块重复代码保留首次出现。"""
    out: List[Dict[str, str]] = []
    seen = set()
    for b in wl.get("boards") or []:
        for s in b.get("stocks") or []:
            code = str(s.get("code") or "").strip()
            if not _CODE_RE.match(code) or code in seen:
                continue
            seen.add(code)
            out.append({"code": code, "name": str(s.get("name") or ""), "board": b.get("board") or ""})
    return out


# ---------------------------------------------------------------- 行情批量查询
def build_batch_query(items: List[Dict[str, str]]) -> str:
    stocks = "、".join(f"{i['name']}({i['code']})" for i in items)
    return f"{stocks} {_METRICS_QUERY}"


def parse_mx_matrix(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """解析妙想「数据浏览器」矩阵 → {code: {price, change_pct, amount_yuan, turnover_rate, as_of}}。

    兼容两种日线布局，均只取最近一个交易日（列头 YYYY-MM-DD(日)），忽略「当前的换手率」等分钟级 sheet：
    - 布局 A（多股矩阵）：cols[0] 为日期，cols[1:] 为「名称(代码.SZ)」，items 每行是指标 × 代码。
    - 布局 B（单股转置）：cols[0] 为「名称(代码.SZ)」，cols[1:] 为日期，items 每行是指标 × 日期。
    """
    out: Dict[str, Dict[str, Any]] = {}
    sheets = (payload.get("data") or []) if isinstance(payload, dict) else []
    for sheet in sheets:
        if not isinstance(sheet, dict):
            continue
        cols = sheet.get("columns") or []
        if not cols:
            continue
        first = str(cols[0])
        m = _DATE_COL_RE.match(first)
        if m:
            # 布局 A：日期在首列，代码分布在后续列
            as_of = m.group(1)
            codes: List[Optional[str]] = []
            for col in cols[1:]:
                cm = _CODE_COL_RE.search(str(col))
                codes.append(cm.group(1) if cm else None)
            if not any(codes):
                continue
            for col, code in zip(cols[1:], codes):
                if code:
                    out.setdefault(code, {"as_of": as_of,
                                          "source_name": _CODE_COL_RE.sub("", str(col)).strip() or None})
            for item in sheet.get("items") or []:
                if not item:
                    continue
                field = _METRIC_FIELDS.get(str(item[0]).strip())
                if not field:
                    continue
                for idx, code in enumerate(codes, start=1):
                    if code and idx < len(item):
                        out[code][field] = parse_number(item[idx])
            continue
        # 布局 B：代码在首列，日期分布在后续列（取第一个日期列＝最近交易日）
        cm = _CODE_COL_RE.search(first)
        if not cm:
            continue
        code = cm.group(1)
        dates = [(_DATE_COL_RE.match(str(c)).group(1) if _DATE_COL_RE.match(str(c)) else None)
                 for c in cols[1:]]
        idx = next((i for i, d in enumerate(dates, start=1) if d), None)
        if idx is None:
            continue
        out.setdefault(code, {"as_of": dates[idx - 1],
                              "source_name": _CODE_COL_RE.sub("", first).strip() or None})
        for item in sheet.get("items") or []:
            if not item:
                continue
            field = _METRIC_FIELDS.get(str(item[0]).strip())
            if field and idx < len(item):
                out[code][field] = parse_number(item[idx])
    return out


def fetch_quotes(items: List[Dict[str, str]],
                mx_client: Optional[MXClient] = None) -> Dict[str, Dict[str, Any]]:
    """一次性批量取全部关注股最近交易日行情（最多 500 只/次，此处 27 只单次完成）。"""
    if not items:
        return {}
    client = mx_client or MXClient(timeout=30)
    payload = client.call(build_batch_query(items))
    return parse_mx_matrix(payload)


# ---------------------------------------------------------------- 快照构建
def segment_of(code: str) -> str:
    if code.startswith(("688", "689", "300", "301")):
        return "科创/创业板"
    if code.startswith(("920", "8", "4")):
        return "北交所"
    return "沪深主板"


def _limit_up_threshold(code: str) -> float:
    seg = segment_of(code)
    return 19.8 if seg == "科创/创业板" else (29.8 if seg == "北交所" else 9.8)


def market_session(now: Optional[datetime] = None) -> str:
    """按北京时间判断 A 股交易状态（仅用于标注口径，不参与行情取值）。"""
    n = now or datetime.now()
    if n.weekday() >= 5:
        return "休市"
    t = n.hour * 60 + n.minute
    if t < 9 * 60 + 15:
        return "盘前"
    if t < 9 * 60 + 30:
        return "集合竞价"
    if 9 * 60 + 30 <= t <= 11 * 60 + 30 or 13 * 60 <= t <= 15 * 60:
        return "盘中"
    return "盘后"


def _flags(code: str, q: Dict[str, Any], events: Dict[str, Any]) -> List[str]:
    flags: List[str] = []
    chg = q.get("change_pct")
    if chg is not None:
        if chg >= _limit_up_threshold(code):
            flags.append("涨停")
        if chg >= 5:
            flags.append("大涨")
        if chg <= -5:
            flags.append("大跌")
        if chg <= -_limit_up_threshold(code):
            flags.append("跌停")
    turnover = q.get("turnover_rate")
    if turnover is not None and turnover >= 20:
        flags.append("高换手")
    amount = q.get("amount_yuan")
    if amount is not None and amount >= 3e9:
        flags.append("放量")
    if events.get("positive_count"):
        flags.append("有利好")
    if events.get("negative_count"):
        flags.append("有利空")
    return flags


def _events_for(code: str, news: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from src.data.stock_profile import collect_events
    return collect_events(code, news)


def build_snapshot(wl: Dict[str, Any], quotes: Dict[str, Dict[str, Any]],
                   news: Optional[Dict[str, Any]] = None,
                   previous: Optional[Dict[str, Any]] = None,
                   date: Optional[str] = None) -> Dict[str, Any]:
    """把关注池 + 批量行情 + 本地利好报告组装为一份跟踪快照（纯函数，无 IO）。"""
    prev_map = {i["code"]: i for i in (previous or {}).get("items") or []}
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    as_of = None
    for s in flatten_watchlist(wl):
        code = s["code"]
        q = dict(quotes.get(code) or {})
        as_of = as_of or q.get("as_of")
        events = _events_for(code, news)
        flags = _flags(code, q, events)
        prev = prev_map.get(code) or {}
        prev_chg = prev.get("change_pct")
        chg = q.get("change_pct")
        source_name = q.get("source_name")
        name_diff = (source_name if source_name and
                     source_name.replace(" ", "") != s["name"].replace(" ", "") else None)
        if name_diff:
            warnings.append(f"{code} 清单名称「{s['name']}」与行情源名称「{name_diff}」不一致，以代码为准")
        items.append({
            "code": code,
            "name": s["name"],
            "source_name": source_name,
            "name_diff": name_diff,
            "board": s["board"],
            "segment": segment_of(code),
            "price": q.get("price"),
            "change_pct": chg,
            "amount_yuan": q.get("amount_yuan"),
            "turnover_rate": q.get("turnover_rate"),
            "flags": flags,
            "news": {
                "report_date": events.get("report_date"),
                "positive_count": events.get("positive_count", 0),
                "negative_count": events.get("negative_count", 0),
                "max_level": events.get("max_level"),
                "top_positive": (events.get("positives") or [{}])[0].get("summary")
                if events.get("positives") else None,
            },
            "prev_change_pct": prev_chg,
            "change_delta": (chg - prev_chg) if (chg is not None and prev_chg is not None) else None,
            "prev_flags": prev.get("flags") or [],
        })
        if not q:
            warnings.append(f"{code} 本轮未取到行情")
    priced = [i for i in items if i["change_pct"] is not None]
    boards: List[Dict[str, Any]] = []
    for b in wl.get("boards") or []:
        codes = {s["code"] for s in b.get("stocks") or []}
        group = [i for i in items if i["code"] in codes]
        gp = [i for i in group if i["change_pct"] is not None]
        leader = max(gp, key=lambda x: x["change_pct"]) if gp else None
        boards.append({
            "board": b.get("board"),
            "count": len(group),
            "avg_change_pct": round(sum(i["change_pct"] for i in gp) / len(gp), 2) if gp else None,
            "up_count": sum(1 for i in gp if i["change_pct"] > 0),
            "down_count": sum(1 for i in gp if i["change_pct"] < 0),
            "limit_up_count": sum(1 for i in gp if "涨停" in i["flags"]),
            "amount_yuan": sum(i["amount_yuan"] for i in group if i["amount_yuan"] is not None) or None,
            "leader": {"code": leader["code"], "name": leader["name"],
                       "change_pct": leader["change_pct"]} if leader else None,
        })

    def pick(flag: str) -> List[Dict[str, Any]]:
        return [{"code": i["code"], "name": i["name"], "board": i["board"],
                 "change_pct": i["change_pct"], "turnover_rate": i["turnover_rate"],
                 "amount_yuan": i["amount_yuan"]}
                for i in items if flag in i["flags"]]

    prev_codes = set(prev_map)
    day = date or as_of or datetime.now().strftime("%Y-%m-%d")
    if not _DATE_RE.match(str(day)):
        raise ValueError("日期格式须为 YYYY-MM-DD")
    return {
        "date": day,
        "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "market_session": market_session(),
        "provider": "东方财富妙想 mx_ashare_finance_data",
        "source_list": wl.get("source"),
        "summary": {
            "total": len(items),
            "quoted": len(priced),
            "board_count": len(boards),
            "up_count": sum(1 for i in priced if i["change_pct"] > 0),
            "down_count": sum(1 for i in priced if i["change_pct"] < 0),
            "flat_count": sum(1 for i in priced if i["change_pct"] == 0),
            "limit_up_count": sum(1 for i in items if "涨停" in i["flags"]),
            "limit_down_count": sum(1 for i in items if "跌停" in i["flags"]),
            "avg_change_pct": round(sum(i["change_pct"] for i in priced) / len(priced), 2) if priced else None,
            "amount_yuan": sum(i["amount_yuan"] for i in items if i["amount_yuan"] is not None) or None,
            "news_hit_count": sum(1 for i in items if "有利好" in i["flags"]),
            "new_codes": sorted({i["code"] for i in items} - prev_codes),
        },
        "highlights": {
            "limit_up": pick("涨停"),
            "surge": pick("大涨"),
            "slump": pick("大跌"),
            "limit_down": pick("跌停"),
            "high_turnover": pick("高换手"),
            "volume": pick("放量"),
            "news_positive": pick("有利好"),
            "news_negative": pick("有利空"),
        },
        "boards": boards,
        "items": items,
        "previous_date": (previous or {}).get("date"),
        "news_report_date": (news or {}).get("date"),
        "sources": ["东方财富妙想 mx_ashare_finance_data（最近交易日收盘口径）",
                    "本地 var/stock_news.json（个股利好提取器 v1.3）",
                    f"关注池清单 {wl.get('source')}"],
        "warnings": warnings,
        "disclaimer": DISCLAIMER,
    }


def _snapshot_path(date: str) -> str:
    return os.path.join(SNAPSHOT_DIR, f"{date}.json")


def save_snapshot(payload: Dict[str, Any]) -> Dict[str, Any]:
    _write_json(_snapshot_path(payload["date"]), payload)
    return payload


def get_snapshot(date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if date:
        if not _DATE_RE.match(str(date)):
            raise ValueError("日期格式须为 YYYY-MM-DD")
        return _read_json(_snapshot_path(date), None)
    dates = list_snapshots()["dates"]
    return _read_json(_snapshot_path(dates[0]["date"]), None) if dates else None


def list_snapshots() -> Dict[str, Any]:
    if not os.path.isdir(SNAPSHOT_DIR):
        return {"total": 0, "dates": []}
    out = []
    for fn in sorted(os.listdir(SNAPSHOT_DIR), reverse=True):
        if not fn.endswith(".json") or not _DATE_RE.match(fn[:-5]):
            continue
        p = _read_json(os.path.join(SNAPSHOT_DIR, fn), None)
        if isinstance(p, dict):
            s = p.get("summary") or {}
            out.append({"date": p.get("date") or fn[:-5], "as_of": p.get("as_of"),
                        "generated_at": p.get("generated_at"), "total": s.get("total"),
                        "limit_up_count": s.get("limit_up_count"),
                        "avg_change_pct": s.get("avg_change_pct")})
    return {"total": len(out), "dates": out}


def _previous_snapshot(date: str) -> Optional[Dict[str, Any]]:
    for d in list_snapshots()["dates"]:
        if d["date"] < date:
            return _read_json(_snapshot_path(d["date"]), None)
    return None


def refresh_snapshot(date: Optional[str] = None,
                     mx_client: Optional[MXClient] = None,
                     news: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """执行一次跟踪：批量取行情 → 组装快照 → 落盘，返回快照。"""
    from src.data import stock_news

    wl = load_watchlist() or import_watchlist()
    items = flatten_watchlist(wl)
    quotes = fetch_quotes(items, mx_client)
    if not quotes:
        raise RuntimeError("关注池批量行情未取到数据")
    if news is None:
        try:
            news = stock_news.get_report()
        except Exception:
            news = None
    day = date or next((q.get("as_of") for q in quotes.values() if q.get("as_of")), None) \
        or datetime.now().strftime("%Y-%m-%d")
    previous = _previous_snapshot(day)
    return save_snapshot(build_snapshot(wl, quotes, news, previous, day))
