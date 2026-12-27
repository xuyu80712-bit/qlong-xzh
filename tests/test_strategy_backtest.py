import json
import threading

import pandas as pd
import pytest

from src.strategy.backtest import (
    _compound_daily_equal_weight, _is_20pct, _limit_ratio,
    detect_limit_up, load_industry_map,
)


def test_is_20pct():
    assert _is_20pct("300750.SZ")
    assert _is_20pct("688318.SH")
    assert not _is_20pct("600519.SH")
    assert not _is_20pct("000001.SZ")


def test_limit_ratio_four_tiers():
    assert _limit_ratio("300750.SZ") == 1.20      # 创业板
    assert _limit_ratio("688318.SH") == 1.20      # 科创板
    assert _limit_ratio("430047.BJ") == 1.30      # 北交所
    assert _limit_ratio("600519.SH") == 1.10      # 主板
    assert _limit_ratio("600001.SH", is_st=True) == 1.05  # ST


def test_compound_daily_equal_weight():
    trades = [
        {"date": "2024-01-01", "code": "A", "return": 0.10},
        {"date": "2024-01-01", "code": "B", "return": 0.20},
        {"date": "2024-01-02", "code": "C", "return": 0.00},
    ]
    # 每日等权：D1=(0.10+0.20)/2=0.15，D2=0.00 → (1.15)*(1.00)-1 = 0.15
    assert _compound_daily_equal_weight(trades) == pytest.approx(0.15)
    assert _compound_daily_equal_weight([]) == 0.0


def test_detect_limit_up():
    pool = pd.DataFrame({
        "symbol": ["600001.SH"] * 5,
        "date": pd.date_range("2024-01-01", periods=5, freq="B"),
        "open": [10, 11, 12.1, 11, 11],
        "high": [10, 11, 12.1, 11, 11],
        "low": [10, 11, 12.1, 11, 11],
        "close": [10, 11, 12.1, 11, 11],   # 第2天 11(=10*1.1) 首板，第3天 12.1(=11*1.1) 连板
        "volume": [100] * 5,
        "amount": [1000] * 5,
    })
    lu = detect_limit_up(pool)
    assert list(lu["kind"]) == ["首板", "连板"]
    assert list(lu["streak"]) == [1, 2]


def _fake_tdx_client(monkeypatch, call_fn):
    class _Client:
        def __init__(self, timeout=5.0):
            self.timeout = timeout

        def call(self, tool, arguments):
            return call_fn(arguments["code"])

    monkeypatch.setattr("src.data.tdx_client.TDXClient", _Client)


def test_load_industry_map_offline_uses_cache_only(tmp_path, monkeypatch):
    cache = tmp_path / "industry.json"
    cache.write_text(json.dumps({"600519": "白酒"}, ensure_ascii=False), encoding="utf-8")

    def must_not_call(code):
        raise AssertionError("allow_fetch=False 时不应联网")

    _fake_tdx_client(monkeypatch, must_not_call)
    result = load_industry_map(["600519", "601398"], cache_path=str(cache), allow_fetch=False)
    assert result == {"600519": "白酒", "601398": "未分类"}
    assert json.loads(cache.read_text(encoding="utf-8")) == {"600519": "白酒"}


def test_load_industry_map_concurrent_fetch_and_cache_success_only(tmp_path, monkeypatch):
    cache = tmp_path / "industry.json"
    cache.write_text(json.dumps({"600519": "白酒"}, ensure_ascii=False), encoding="utf-8")
    codes = [f"60{i:04d}" for i in range(1, 21)]

    def fake_call(code):
        if code == "600001":
            return {}
        return {"response": {"transformed": {"tables": [{"rows": [{"通达信研究行业": "银行"}]}]}}}

    _fake_tdx_client(monkeypatch, fake_call)
    result = load_industry_map(codes, cache_path=str(cache), max_fetch=20)
    assert result["600001"] == "未分类"
    assert result["600002"] == "银行"
    assert result["600519"] == "白酒"
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert "600001" not in saved          # 失败结果不落盘
    assert saved["600002"] == "银行"
    assert saved["600519"] == "白酒"


def test_load_industry_map_circuit_breaks_on_quota_error(tmp_path, monkeypatch):
    cache = tmp_path / "industry.json"
    codes = [f"60{i:04d}" for i in range(1, 51)]
    counter = {"n": 0}
    lock = threading.Lock()

    def quota_call(code):
        with lock:
            counter["n"] += 1
        raise RuntimeError("MCP error -32603: Your usage quota has been reached")

    _fake_tdx_client(monkeypatch, quota_call)
    result = load_industry_map(codes, cache_path=str(cache), max_fetch=50)
    assert counter["n"] <= 6             # 并发上限内熔断，不继续消耗配额
    assert all(result[c] == "未分类" for c in codes)
    assert not cache.exists()            # 未取到任何行业时不写空缓存
