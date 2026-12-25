"""本地日线 HTTP 服务纯函数单测（不依赖 G:/TSP 数据）。"""
from src.services import tdx_local_http as t


def test_normalize_symbol():
    assert t.normalize_symbol("600519") == "600519.SH"
    assert t.normalize_symbol("000001.SZ") == "000001.SZ"
    assert t.normalize_symbol("SH600519") == "600519.SH"
    assert t.normalize_symbol("430047") == "430047.BJ"
    assert t.normalize_symbol("bj830799") == "830799.BJ"


def test_parse_date():
    assert t.parse_date("2026-12-24") == "2026-12-24"
    assert t.parse_date("20261224") == "2026-12-24"
    assert t.parse_date(None) is None
    assert t.parse_date("") is None
    assert t.parse_date("abc") is None


def test_extract_symbols():
    assert t.extract_symbols({"symbols": ["600519", "000001"]}) == ["600519.SH", "000001.SZ"]
    assert t.extract_symbols({"symbol": "600519,000001"}) == ["600519.SH", "000001.SZ"]
    assert t.extract_symbols({}) == []
