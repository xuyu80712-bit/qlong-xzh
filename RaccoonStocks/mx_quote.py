"""东方财富妙想实时行情只读客户端（标准库实现，供 10:00 卖出验证使用）。"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path

ENDPOINT = "https://mxapi.eastmoney.com/mxds/mcp"
QUERY_TOOL = "mx_ashare_finance_data"
_NUM_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(万亿|亿|万|千|百)?")
_SCALE = {"万亿": 1e12, "亿": 1e8, "万": 1e4, "千": 1e3, "百": 1e2}
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def load_key(root: Path):
    env = os.environ.get("MX_API_KEY")
    if env:
        return env.strip()
    try:
        return str(json.loads((root / "var/settings.json").read_text(encoding="utf-8")).get("mx_apikey") or "").strip() or None
    except (OSError, ValueError):
        return None


def parse_number(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = _NUM_RE.search(str(value))
    if not match:
        return None
    return float(match.group(1)) * _SCALE.get(match.group(2) or "", 1.0)


def _post(body, key, timeout=25):
    request = urllib.request.Request(
        ENDPOINT, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"em_api_key": key or "", "Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("utf-8", "replace")
        content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in text.splitlines():
            if line.startswith("data:"):
                message = json.loads(line[5:].strip())
                if message.get("id") == 2:
                    return message
        raise RuntimeError("妙想 SSE 响应为空")
    return json.loads(text)


def _parse(payload, code):
    message = payload if isinstance(payload, dict) else {}
    if "error" in message:
        raise RuntimeError(f"妙想返回错误：{message['error']}")
    result = message.get("result") or {}
    if result.get("isError"):
        raise RuntimeError("妙想返回 isError")
    content = result.get("content") or []
    parsed = None
    for item in content:
        if item.get("type") == "text":
            try:
                parsed = json.loads(item.get("text") or "")
                break
            except json.JSONDecodeError:
                continue
    if not isinstance(parsed, dict):
        raise RuntimeError("妙想返回无法解析")
    price = None
    name = None
    as_of = None
    sheet_name = None
    for sheet in parsed.get("data") or []:
        columns = [str(x) for x in (sheet.get("columns") or [])]
        for column in columns:
            match = _DATE_RE.search(column)
            if match and (as_of is None or match.group(1) > as_of):
                as_of = match.group(1)
        for item in sheet.get("items") or []:
            if not item or len(item) < 2:
                continue
            label = str(item[0]).strip()
            if label in ("最新价", "收盘价") and price is None:
                price = parse_number(item[1])
                sheet_name = str(sheet.get("sheetName") or "")
            elif label == "股票简称" and name is None:
                name = str(item[1]).strip()
        if name is None and columns:
            name = columns[0].split("(")[0].strip()
    if price is None or price <= 0:
        raise RuntimeError(f"妙想未返回 {code} 有效价格")
    return {"code": code, "name": name, "price": price, "as_of": as_of,
            "source": "eastmoney_mx", "sheet": sheet_name}


def fetch_quote(code, root: Path, expected_day=None, timeout=25):
    key = load_key(root)
    if not key:
        raise RuntimeError("未配置 MX_API_KEY")
    body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": QUERY_TOOL, "arguments": {"query": f"{code} 最新价、总市值、股票名称"}}}
    quote = _parse(_post(body, key, timeout=timeout), code)
    if expected_day and quote.get("as_of") and quote["as_of"].replace("-", "") != expected_day:
        raise RuntimeError(f"妙想行情日期 {quote['as_of']} 不是 {expected_day}")
    return quote
