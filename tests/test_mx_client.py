import json

import pytest

from src.data.mx_client import MXClient, _load_api_key, parse_number


def _rpc_response(data):
    text = json.dumps({"data": data}, ensure_ascii=False)
    return {"jsonrpc": "2.0", "id": 2,
            "result": {"content": [{"type": "text", "text": text}]}}


def test_parse_number():
    assert parse_number("1526.75元") == pytest.approx(1526.75)
    assert parse_number("1.909万亿") == pytest.approx(1.909e12)
    assert parse_number("2036232.00股") == pytest.approx(2036232.0)
    assert parse_number(12.5) == 12.5
    assert parse_number("--") is None
    assert parse_number(None) is None


def test_api_key_loaded_from_project_doc():
    assert _load_api_key()


def test_quote_parses_current_sheet(monkeypatch):
    payload = _rpc_response([
        {"sheetName": "贵州茅台(600519.SH)的收盘价",
         "columns": ["贵州茅台(600519.SH)", "2026-12-24(日)"],
         "items": [["收盘价", "1526.75元"]]},
        {"sheetName": "贵州茅台(600519.SH)的股票简称",
         "columns": ["贵州茅台(600519.SH)", "值"],
         "items": [["股票简称", "贵州茅台"]]},
        {"sheetName": "贵州茅台(600519.SH)当前的总市值、最新价",
         "columns": ["贵州茅台(600519.SH)", "2026-12-24 15:18"],
         "items": [["总市值", "1.909万亿"], ["最新价", "1526.75"]]},
    ])

    class _Resp:
        headers = {"content-type": "application/json"}

        def raise_for_status(self):
            pass

        def json(self):
            return payload

    monkeypatch.setattr("src.data.mx_client.httpx.post", lambda *a, **kw: _Resp())
    q = MXClient(api_key="test").quote("600519")
    assert q["HQInfo"]["Now"] == pytest.approx(1526.75)
    assert q["ExtInfo"]["ZSZ"] == pytest.approx(1.909e12)
    assert q["BaseInfo"]["Name"] == "贵州茅台"
    assert q["source"] == "eastmoney_mx"


def test_kline_parses_dates_and_sorts(monkeypatch):
    payload = _rpc_response([
        {"sheetName": "贵州茅台(600519.SH)的成交量、收盘价",
         "columns": ["贵州茅台(600519.SH)", "2026-12-24(日)", "2026-12-23(日)"],
         "items": [["成交量", "2036232.00股", "3046139.00股"],
                   ["收盘价", "1526.75元", "1535.84元"]]},
        {"sheetName": "贵州茅台(600519.SH)当前的成交量",
         "columns": ["贵州茅台(600519.SH)", "2026-12-24 15:20"],
         "items": [["成交量", "2.036万"]]},
    ])
    queries = []

    class _Resp:
        headers = {"content-type": "application/json"}

        def raise_for_status(self):
            pass

        def json(self):
            return payload

    def fake_post(url, json, headers, timeout):
        queries.append(json["params"]["arguments"]["query"])
        return _Resp()

    monkeypatch.setattr("src.data.mx_client.httpx.post", fake_post)
    k = MXClient(api_key="test").kline("600519", want_num=2)
    assert queries == ["600519 最近2个交易日每日收盘价和成交量"]
    assert list(k.index.strftime("%Y-%m-%d")) == ["2026-12-23", "2026-12-24"]
    assert list(k["close"]) == pytest.approx([1535.84, 1526.75])
    assert list(k["volume"]) == pytest.approx([3046139.0, 2036232.0])


def test_call_raises_on_mcp_error(monkeypatch):
    class _Resp:
        headers = {"content-type": "application/json"}

        def raise_for_status(self):
            pass

        def json(self):
            return {"jsonrpc": "2.0", "id": 2,
                    "result": {"content": [{"type": "text", "text": "MCP error -32603: quota reached"}]}}

    monkeypatch.setattr("src.data.mx_client.httpx.post", lambda *a, **kw: _Resp())
    with pytest.raises(RuntimeError, match="quota"):
        MXClient(api_key="test").call("600519 最新价")
