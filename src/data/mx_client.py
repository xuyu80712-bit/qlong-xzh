"""东方财富妙想数据服务客户端（通达信配额耗尽时的回退数据源）

凭证读取顺序：环境变量 MX_API_KEY → var/settings.json 的 mx_apikey → docs/MCP_妙想配置指南.md。
接口为 MCP StreamableHttp（JSON-RPC over HTTP），不引入额外依赖。
"""
import json
import os
import re
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd

MX_ENDPOINT = "https://mxapi.eastmoney.com/mxds/mcp"
DEFAULT_TIMEOUT = 30.0
_QUERY_TOOL = "mx_ashare_finance_data"

_UNIT_SCALE = {
    "万亿": 1e12,
    "亿": 1e8,
    "万": 1e4,
    "千": 1e3,
    "百": 1e2,
}
_NUM_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(万亿|亿|万|千|百)?")
_DATE_COL_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})(?:\(日\))?\s*$")


def _load_api_key() -> Optional[str]:
    env_key = os.environ.get("MX_API_KEY")
    if env_key:
        return env_key.strip()
    try:
        with open("var/settings.json", encoding="utf-8") as f:
            key = json.load(f).get("mx_apikey")
        if key:
            return str(key).strip()
    except (OSError, json.JSONDecodeError):
        pass
    try:
        with open("docs/MCP_妙想配置指南.md", encoding="utf-8") as f:
            m = re.search(r"API Key\*\*:\s*`([^`]+)`", f.read())
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return None


def parse_number(value: Any) -> Optional[float]:
    """把带中文单位/后缀的数值（如 '1526.75元'、'1.909万亿'）解析为 float；无法解析返回 None"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _NUM_RE.search(str(value))
    if not m:
        return None
    number = float(m.group(1))
    unit = m.group(2) or ""
    return number * _UNIT_SCALE.get(unit, 1.0)


class MXClient:
    """极简 MCP-over-HTTP 客户端：initialize → tools/call（无状态 JSON-RPC）"""

    def __init__(self, api_key: Optional[str] = None, endpoint: str = MX_ENDPOINT,
                 timeout: float = DEFAULT_TIMEOUT):
        self.api_key = api_key or _load_api_key()
        self.endpoint = endpoint
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> Dict[str, str]:
        return {
            "em_api_key": self.api_key or "",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

    def _post(self, method: str, params: Dict[str, Any], mid: int = 1) -> dict:
        body = {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}
        resp = httpx.post(self.endpoint, json=body, headers=self._headers(), timeout=self.timeout)
        resp.raise_for_status()
        if "text/event-stream" in resp.headers.get("content-type", ""):
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
                    if msg.get("id") == mid:
                        return msg
            raise RuntimeError("妙想服务返回空 SSE 响应")
        return resp.json()

    def _tool_payload(self, tool_name: str, query: str, mid: int = 2) -> Dict[str, Any]:
        """调用单个妙想工具并解析 JSON 文本返回（call / call_tool 共用）。"""
        if not self.configured:
            raise ValueError("未配置东方财富妙想 API Key")
        msg = self._post("tools/call", {"name": tool_name, "arguments": {"query": query}}, mid=mid)
        if "error" in msg:
            raise RuntimeError(f"妙想查询失败: {msg['error']}")
        content = msg.get("result", {}).get("content", [])
        texts = [c.get("text", "") for c in content if c.get("type") == "text"]
        joined = "\n".join(texts)
        if re.match(r"MCP error\s+-\d+", joined.strip()):
            raise RuntimeError(f"妙想查询失败: {joined.strip()}")
        if msg.get("result", {}).get("isError"):
            raise RuntimeError(f"妙想查询失败: {joined.strip()[:300]}")
        parsed = None
        for text in texts:
            try:
                parsed = json.loads(text)
                break
            except json.JSONDecodeError:
                continue
        if parsed is None:
            return {"data": []}
        return parsed

    def call(self, query: str) -> Dict[str, Any]:
        return self._tool_payload(_QUERY_TOOL, query)

    def call_tool(self, tool_name: str, query: str) -> Dict[str, Any]:
        """调用指定妙想工具（如 mx_stocks_screener 条件选股），返回结构化 payload。"""
        return self._tool_payload(tool_name, query)

    # ---------------------------------------------------------- 常用查询
    @staticmethod
    def _sheets(data: Dict[str, Any]) -> List[Dict[str, Any]]:
        return data.get("data", []) if isinstance(data, dict) else []

    @staticmethod
    def _row_value(sheet: Dict[str, Any], label: str) -> Optional[str]:
        for item in sheet.get("items", []):
            if item and str(item[0]).strip() == label and len(item) > 1:
                return item[1]
        return None

    def quote(self, code: str) -> Dict[str, Any]:
        """实时行情快照 → 兼容 TDXClient.quotes 的 HQInfo/ExtInfo/BaseInfo 结构"""
        data = self.call(f"{code} 最新价、总市值、股票名称")
        sheets = self._sheets(data)
        price = market_cap = None
        name = None
        for sheet in sheets:
            is_current = "当前" in str(sheet.get("sheetName", ""))
            if name is None:
                raw_name = self._row_value(sheet, "股票简称")
                if raw_name:
                    name = str(raw_name)
            candidate_price = self._row_value(sheet, "最新价" if is_current else "收盘价")
            if candidate_price is not None and (is_current or price is None):
                price = parse_number(candidate_price)
            candidate_cap = self._row_value(sheet, "总市值")
            if candidate_cap is not None and (is_current or market_cap is None):
                market_cap = parse_number(candidate_cap)
        if price is None and market_cap is None and name is None:
            raise ValueError(f"没有取到 {code} 的行情数据")
        return {
            "HQInfo": {"Now": price},
            "ExtInfo": {"ZSZ": market_cap},
            "BaseInfo": {"Name": name},
            "source": "eastmoney_mx",
        }

    def kline(self, code: str, want_num: int = 60) -> pd.DataFrame:
        """历史日线 → DataFrame（DatetimeIndex，列 close/volume；无法解析的列留 NaN）"""
        data = self.call(f"{code} 最近{want_num}个交易日每日收盘价和成交量")
        series: Dict[str, Dict[pd.Timestamp, float]] = {"close": {}, "volume": {}}
        value_cols = {"收盘价": "close", "收盘": "close", "成交量": "volume"}
        for sheet in self._sheets(data):
            columns = sheet.get("columns", [])
            dates = {}
            for idx, col in enumerate(columns[1:], start=1):
                m = _DATE_COL_RE.match(str(col))
                if m:
                    dates[idx] = pd.Timestamp(m.group(1))
            if not dates:
                continue
            for item in sheet.get("items", []):
                if not item or str(item[0]).strip() not in value_cols:
                    continue
                field = value_cols[str(item[0]).strip()]
                for idx, date in dates.items():
                    if idx < len(item):
                        val = parse_number(item[idx])
                        if val is not None:
                            series[field][date] = val
        if not series["close"]:
            raise ValueError(f"没有取到 {code} 的 K 线数据")
        index = pd.DatetimeIndex(sorted(series["close"]))
        return pd.DataFrame({
            "close": [series["close"][d] for d in index],
            "volume": [series["volume"].get(d, float("nan")) for d in index],
        }, index=index)
