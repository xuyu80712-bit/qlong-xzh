"""标准化选股数据模型（借鉴 OpenBB 的标准模型 + Fetcher 三段式契约）。

上游 tdx_screener 的指标列带日期后缀（如「换手率(%)<br>2026.12.24」），
过去由多个选股规则各自按列名前缀解析。本模块把「原始行 → 标准选股行」
收敛为单一纯函数，统一字段、来源与时间口径，新增数据源只需产出同样契约。

三段式对应关系：
- transform_query：build_query（src/data/screening_filter.py）
- extract_data：TDXClient.call("tdx_screener", ...)
- transform_data：parse_screener_row / parse_screener_payload
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

_DATE_RE = re.compile(r"(20\d{2})[.-](\d{2})[.-](\d{2})")


def to_float(value: Any) -> Optional[float]:
    """把上游字符串/数字平安转为 float，无法解析时返回 None。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def dynamic_value(row: Dict[str, Any], prefix: str) -> Optional[float]:
    """提取动态列名（如「换手率(%)<br>2026.12.24」）对应的数值。"""
    for key, value in row.items():
        if str(key).startswith(prefix) and value not in (None, ""):
            return to_float(value)
    return None


def extract_as_of(row: Dict[str, Any]) -> Optional[str]:
    """从动态列名里的 2026.12.24 或 2026-12-24 提取交易日（YYYY-MM-DD）。"""
    for key in row:
        m = _DATE_RE.search(str(key))
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


class ScreeningQuote(BaseModel):
    """跨数据源统一的选股行标准模型。"""

    code: str
    name: str = ""
    price: Optional[float] = None
    change: Optional[float] = None
    market: int = 0
    sector: str = ""
    net_inflow: Optional[float] = None
    turnover: Optional[float] = None
    volume_ratio: Optional[float] = None
    float_mv: Optional[float] = None
    volume: Optional[float] = None
    volume_unit: str = "hand"  # hand=手（通达信），share=股（东方财富妙想）
    ma_bull: Optional[str] = None
    stronger: Optional[str] = None
    price_volume_tag: bool = False
    as_of: Optional[str] = None
    provider: str = "tdx"

    def to_dict(self, *, include_raw: bool = False,
                raw: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """输出为现有 API 契约字典；include_raw=True 时附带上游原始列。"""
        out = self.model_dump()
        if include_raw:
            out["raw"] = raw or {}
        return out


def _change_value(raw: Dict[str, Any]) -> Optional[float]:
    """涨跌幅字段兼容：chg0# 优先、chg 兜底、动态「涨幅」列再兜底。"""
    for key in ("chg0#", "chg"):
        if raw.get(key) is not None:
            value = to_float(raw.get(key))
            if value is not None:
                return value
    return dynamic_value(raw, "涨幅")


def _shape_flag(raw: Dict[str, Any], prefix: str) -> Optional[str]:
    for key, value in raw.items():
        if str(key).startswith(prefix) and value not in (None, ""):
            return str(value)
    return None


def parse_screener_row(raw: Dict[str, Any], *,
                       provider: str = "tdx",
                       as_of: Optional[str] = None) -> ScreeningQuote:
    """把上游一行原始选股结果转换为标准模型（纯函数）。"""
    sector = str(raw.get("所属通达信行业", "") or raw.get("所属通达信概念", "")).strip("@")
    tag_text = str(raw.get("选股名称", "") or "")
    pv_col = _shape_flag(raw, "价量齐升")
    return ScreeningQuote(
        code=str(raw.get("sec_code", "")),
        name=str(raw.get("sec_name", "")).replace(" ", ""),
        price=to_float(raw.get("now_price")),
        change=_change_value(raw),
        market=int(raw.get("market", 0) or 0),
        sector=sector,
        net_inflow=dynamic_value(raw, "主力净额"),
        turnover=dynamic_value(raw, "换手率(%)"),
        volume_ratio=dynamic_value(raw, "量比"),
        float_mv=dynamic_value(raw, "最新流通市值(元)"),
        volume=dynamic_value(raw, "成交量(手)"),
        ma_bull=_shape_flag(raw, "多头排列"),
        stronger=_shape_flag(raw, "阶段强于大盘"),
        price_volume_tag=bool(pv_col or "价量齐升" in tag_text or "量价齐升" in tag_text),
        as_of=as_of or extract_as_of(raw),
        provider=provider,
    )


def parse_screener_payload(data: Dict[str, Any], *,
                           provider: str = "tdx") -> Dict[str, Any]:
    """解析 tdx_screener 完整返回 → {total, as_of, provider, quotes}。"""
    raw_rows = data.get("data") if isinstance(data, dict) else None
    if not raw_rows:
        return {"total": 0, "as_of": None, "provider": provider, "quotes": []}
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    try:
        total = int(meta.get("total") or len(raw_rows))
    except (TypeError, ValueError):
        total = len(raw_rows)
    as_of = None
    quotes: List[ScreeningQuote] = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        q = parse_screener_row(r, provider=provider)
        as_of = as_of or q.as_of
        quotes.append(q)
    return {"total": total, "as_of": as_of, "provider": provider, "quotes": quotes}
