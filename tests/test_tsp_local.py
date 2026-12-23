import os

import pytest

from src.data.tsp_local import TSPLocalDataSource, _symbol_suffix


def test_symbol_suffix():
    assert _symbol_suffix("600519") == "SH"
    assert _symbol_suffix("000001") == "SZ"
    assert _symbol_suffix("300750") == "SZ"
    assert _symbol_suffix("830799") == "BJ"


def test_resolve_symbol():
    tsp = TSPLocalDataSource("nonexistent")
    assert tsp.resolve_symbol("600519") == "600519.SH"
    assert tsp.resolve_symbol("000858") == "000858.SZ"
    assert tsp.resolve_symbol("600519.SH") == "600519.SH"   # 已是完整 symbol


@pytest.mark.skipif(not os.path.isdir(r"G:/TSP/data/kline_daily"), reason="TSP 本地数据不存在")
def test_tsp_local_kline():
    tsp = TSPLocalDataSource()
    assert tsp.available()
    k = tsp.get_kline("600519")
    assert not k.empty
    assert list(k.columns) == ["open", "high", "low", "close", "volume", "amount"]
    assert "close" in k and len(k) > 100
