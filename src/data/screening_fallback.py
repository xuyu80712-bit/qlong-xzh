"""选股通道降级：通达信 MCP 配额/通道故障时改走东方财富妙想条件选股。

设计动机：2026-12-25 09:25 起通达信 MCP 返回
`MCP error -32603: Your usage quota has been reached`，
`tdx_screener`/`tdx_quotes` 全线不可用；妙想直连 `mx_stocks_screener`
可返回全市场条件选股的结构化 sheet（列名带 `-HH:MM` 盘中时点后缀）。

本模块把妙想 sheet 解析成项目既有的 `ScreeningQuote` 标准行，
让 `/api/screening`、智能选股、技术形态选股、每日选股共用同一份降级结果，
并显式标注 provider / as_of / quote_time / 降级原因与口径差异，不伪造缺失字段。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from src.data.degrade import QUOTA_MARKERS, is_quota_error
from src.data.mx_client import MXClient, parse_number
from src.data.screening_filter import EXCLUDE_CLAUSE, filter_rows
from src.data.standard_models import ScreeningQuote

PROVIDER = "eastmoney_mx"
SCREENER_TOOL = "mx_stocks_screener"

_MX_FIELDS = "股票代码、名称、最新价、涨跌幅、换手率、量比、成交量、成交额、主力净额、流通市值"
_COVERAGE_NOTE = (
    "妙想口径：最新价/涨跌幅/换手率/量比/成交量/成交额为盘中实时值（列名带 -HH:MM 时点）；"
    "主力净额、流通市值单位为元，成交量单位为股（通达信口径为手）；"
    "不提供通达信形态标签（多头排列/阶段强于大盘/价量齐升）；"
    "自然语言条件由妙想筛选器解释，与通达信选股语义可能不完全一致，数值以返回列为准。"
)

_FIELD_PREFIXES: Sequence[tuple] = (
    ("code", ("代码",)),
    ("name", ("名称",)),
    ("price", ("最新价",)),
    ("change", ("涨跌幅",)),
    ("turnover", ("换手率",)),
    ("volume_ratio", ("量比",)),
    ("float_mv", ("流通市值",)),
    ("volume", ("成交量",)),
    ("net_inflow", ("主力净额", "主力净流入")),
    ("amount", ("成交额",)),
    ("sector", ("所属行业", "所属申万行业", "所属同花顺行业", "申万行业分类", "行业分类")),
    ("is_st", ("ST股票",)),
    ("sec_type", ("证券类型",)),
)

_TIME_RE = re.compile(r"-([01]\d|2[0-3]):[0-5]\d")
_DATE_RE = re.compile(r"(20\d{2})[.-](\d{2})[.-](\d{2})")


def _last_weekday(dt: datetime) -> datetime:
    """回退到最近一个工作日（周一~周五），避免周末被标成交易日。"""
    while dt.weekday() >= 5:
        dt -= timedelta(days=1)
    return dt


def _column_label(column: Any) -> str:
    """'最新价(元)-10:29' → '最新价'；'量比-10:30' → '量比'。"""
    return re.split(r"[(\-]", str(column), maxsplit=1)[0].strip()


def _column_indexes(columns: Sequence[Any]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for idx, col in enumerate(columns):
        label = _column_label(col)
        for field, prefixes in _FIELD_PREFIXES:
            if field not in out and any(p in label for p in prefixes):
                out[field] = idx
    return out


def _meta(columns: Sequence[Any]) -> Dict[str, Optional[str]]:
    """从列名后缀提取盘中时点（HH:MM）与交易日（YYYY-MM-DD）。"""
    quote_time = None
    as_of = None
    for col in columns:
        s = str(col)
        if quote_time is None:
            m = _TIME_RE.search(s)
            if m:
                quote_time = m.group(0)[1:]
        if as_of is None:
            m = _DATE_RE.search(s)
            if m:
                as_of = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return {"quote_time": quote_time, "as_of": as_of}


def _cell(row: Any, idx: Optional[int]) -> Any:
    if idx is None:
        return None
    if isinstance(row, dict):
        return None
    if isinstance(row, (list, tuple)) and idx < len(row):
        return row[idx]
    return None


def parse_mx_screener_payload(payload: Dict[str, Any], *,
                             include_raw: bool = False) -> Dict[str, Any]:
    """解析妙想 mx_stocks_screener 返回 → {rows, total, as_of, quote_time, as_of_source}。

    纯函数：不取数、不落盘；无法解析的数值留 None，不填默认值充数。
    """
    sheets = payload.get("data") if isinstance(payload, dict) else None
    sheets = sheets if isinstance(sheets, list) else []
    rows: List[Dict[str, Any]] = []
    as_of = quote_time = None
    for sheet in sheets:
        if not isinstance(sheet, dict):
            continue
        columns = sheet.get("columns") or []
        items = sheet.get("items") or []
        if not columns or not items:
            continue
        idx = _column_indexes(columns)
        meta = _meta(columns)
        as_of = as_of or meta["as_of"]
        quote_time = quote_time or meta["quote_time"]
        for item in items:
            code = _cell(item, idx.get("code"))
            # 妙想支持多品种，降级只接 A 股 6 位代码；ST 股另按上游标记剔除
            if not code or not re.fullmatch(r"\d{6}", str(code).strip()):
                continue
            raw = {str(c): _cell(item, i) for i, c in enumerate(columns)} if include_raw else None
            values = {field: _cell(item, i) for field, i in idx.items()}
            if str(values.get("is_st") or "").strip() in ("是", "Y", "1", "True"):
                continue
            sec_type = str(values.get("sec_type") or "").strip()
            if sec_type and sec_type != "A股":
                continue
            quote = ScreeningQuote(
                code=str(code).strip(),
                name=str(values.get("name") or "").replace(" ", ""),
                price=parse_number(values.get("price")),
                change=parse_number(values.get("change")),
                market=0,
                sector=str(values.get("sector") or ""),
                net_inflow=parse_number(values.get("net_inflow")),
                turnover=parse_number(values.get("turnover")),
                volume_ratio=parse_number(values.get("volume_ratio")),
                float_mv=parse_number(values.get("float_mv")),
                volume=parse_number(values.get("volume")),
                volume_unit="share",
                ma_bull=None,
                stronger=None,
                price_volume_tag=False,
                as_of=as_of,
                provider=PROVIDER,
            )
            out = quote.to_dict(include_raw=include_raw, raw=raw)
            out["amount"] = parse_number(values.get("amount"))
            rows.append(out)
    return {"rows": rows, "total": len(rows), "as_of": as_of,
            "quote_time": quote_time,
            "as_of_source": "mx_column_suffix" if as_of else "not_provided_by_upstream"}


def build_mx_query(query: str, fetch: int) -> str:
    """把通达信风格条件转成妙想条件选股问句（纯函数）。"""
    clause = (query or "").replace(EXCLUDE_CLAUSE, "").strip()
    clause = re.sub(r"剔除科创板\s*创业板\s*北交所\s*银行\s*证券\s*保险\s*ST", "", clause).strip()
    clause = clause.replace("非ST的A股", "").replace("A股", "").strip(" 、，")
    if not clause:
        clause = "涨幅为正"
    # 实测（2026-12-25 盘中）妙想筛选器要求「今日<条件>、非ST的A股，按…取前 N 只，返回<字段>」句式；
    # 前置「A股」或附加「不要混选其他品种」会返回空 sheet。
    order = "按主力净额从高到低" if "主力净" in clause else "按涨跌幅从高到低"
    return f"今日{clause}、非ST的A股，{order}取前 {max(1, fetch)} 只，返回{_MX_FIELDS}"


def screen_stocks_mx(query: str, page_size: int = 20, exclude_cold: bool = True,
                     client: Optional[MXClient] = None,
                     degrade_reason: str = "通达信选股通道不可用",
                     include_raw: bool = False) -> Dict[str, Any]:
    """妙想条件选股降级，返回与 TDXClient.screen_stocks_page 兼容的结构。"""
    mx = client or MXClient()
    if not mx.configured:
        raise RuntimeError("妙想 API Key 未配置，无法降级选股")
    fetch = min(max(page_size * 3, 30), 100)
    payload = mx.call_tool(SCREENER_TOOL, build_mx_query(query, fetch))
    parsed = parse_mx_screener_payload(payload, include_raw=include_raw)
    rows = filter_rows(parsed["rows"], exclude_cold)
    if not parsed["as_of"]:
        # 上游未提供时点时回退到最近一个工作日，并显式说明来源，避免伪装成上游时点
        parsed["as_of"] = _last_weekday(datetime.now()).strftime("%Y-%m-%d")
        parsed["as_of_source"] = "local_trading_date_fallback"
    note = (f"⚠ 数据源降级：{degrade_reason}；改用东方财富妙想 {SCREENER_TOOL} "
            f"全市场条件选股（盘中时点 {parsed['quote_time'] or '未标注'}）。{_COVERAGE_NOTE}")
    return {
        "total": parsed["total"],
        "as_of": parsed["as_of"],
        "quote_time": parsed["quote_time"],
        "as_of_source": parsed["as_of_source"],
        "provider": PROVIDER,
        "degraded": True,
        "degrade_reason": degrade_reason,
        "coverage_note": _COVERAGE_NOTE,
        "notes": [note],
        "results": rows[:page_size],
        "rows": rows[:page_size],
    }
