import pytest

from src.data.tdx_client import TDXClient


def test_call_raises_on_mcp_error(monkeypatch):
    client = TDXClient(api_key="dummy")
    client._connected = True

    def fake_post(method, params=None, mid=1):
        return [{"result": {"content": [
            {"type": "text", "text": "MCP error -32603: Your usage quota has been reached"}]}}]

    monkeypatch.setattr(client, "_post", fake_post)
    with pytest.raises(RuntimeError, match="usage quota"):
        client.call("tdx_quotes", {"code": "600519", "setcode": "1"})


def test_call_returns_parsed_json(monkeypatch):
    client = TDXClient(api_key="dummy")
    client._connected = True

    def fake_post(method, params=None, mid=1):
        return [{"result": {"content": [{"type": "text", "text": '{"HQInfo": {"Close": 10.5}}'}]}}]

    monkeypatch.setattr(client, "_post", fake_post)
    assert client.call("tdx_quotes", {"code": "600519", "setcode": "1"}) == {"HQInfo": {"Close": 10.5}}


def test_screen_stocks_page_accepts_chg_and_reports_meta_total(monkeypatch):
    client = TDXClient(api_key="dummy")
    client._connected = True

    def fake_post(method, params=None, mid=1):
        payload = {
            "meta": {"total": 2890},
            "data": [
                {"sec_code": "688272", "sec_name": "富吉瑞", "now_price": "20.00", "chg": "-1.04", "market": "1"},
                {"sec_code": "600001", "sec_name": "机器人A", "now_price": "10.50", "chg0#": "5", "market": "1"},
            ],
        }
        import json
        return [{"result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}}]

    monkeypatch.setattr(client, "_post", fake_post)
    page = client.screen_stocks_page("股价5到20元", 3, exclude_cold=False)
    assert page["total"] == 2890
    assert [r["change"] for r in page["results"]] == [-1.04, 5.0]
    assert [r["price"] for r in page["results"]] == [20.0, 10.5]


def test_screen_stocks_page_excludes_cold_by_default(monkeypatch):
    import json
    client = TDXClient(api_key="dummy")
    client._connected = True
    seen_queries = []

    def fake_post(method, params=None, mid=1):
        seen_queries.append(params["arguments"]["message"])
        payload = {
            "meta": {"total": 4},
            "data": [
                {"sec_code": "688272", "sec_name": "富吉瑞", "now_price": "20.00", "chg": "-1.04"},
                {"sec_code": "300656", "sec_name": "民德电子", "now_price": "19.98", "chg": "0.4"},
                {"sec_code": "920111", "sec_name": "聚星科技", "now_price": "19.83", "chg": "1.43"},
                {"sec_code": "601166", "sec_name": "兴业银行", "now_price": "19.77", "chg": "-0.9"},
                {"sec_code": "002667", "sec_name": "*ST威领", "now_price": "10.00", "chg": "0.2"},
                {"sec_code": "603992", "sec_name": "松霖科技", "now_price": "19.99", "chg": "2.83"},
            ],
        }
        return [{"result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}}]

    monkeypatch.setattr(client, "_post", fake_post)
    page = client.screen_stocks_page("股价5到20元", 3)
    assert "剔除" in seen_queries[0]
    assert all(k in seen_queries[0] for k in ("科创板", "创业板", "北交所", "银行", "证券", "保险", "ST"))
    assert [r["code"] for r in page["results"]] == ["603992"]
    assert page["total"] == 4
