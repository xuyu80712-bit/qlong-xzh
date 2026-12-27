"""选股降级通道单测：妙想 sheet 解析、配额识别、tdx_client 与 API 回退路由。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.data import screening_fallback as sf
from src.data.mx_client import MXClient
from src.data.tdx_client import TDXClient
from src.services.api import app

QUOTA_TEXT = "工具 tdx_screener 调用失败: MCP error -32603: Your usage quota has been reached"


def _payload():
    """2026-12-25 10:34 妙想 mx_stocks_screener 实测列结构的精简样本。"""
    return {"data": [{
        "columns": ["序号", "代码", "名称", "最新价(元)-10:34", "涨跌幅(%)-10:34",
                    "换手率(%)-10:34", "量比-10:34", "主力净额(不含暗盘)(元)-2026.12.25",
                    "流通市值(元)-2026.12.25", "成交量(股)-10:34", "成交额(元)-10:34",
                    "ST股票", "证券类型"],
        "items": [
            ["1", "600519", "贵州茅台", "1500.0", "3.5", "2.1", "1.8",
             "1.2亿", "1.9万亿", "300万", "20亿", "否", "A股"],
            ["2", "300921", "南凌科技", "16.98", "6.19", "18.83", "4.37",
             "500万", "27.48亿", "3048.09万", "5.27亿", "否", "A股"],
            ["3", "000001", "某ST股", "5.00", "1.00", "1.00", "1.10",
             "100万", "50亿", "100万", "1亿", "是", "A股"],
            ["4", "880766", "某板块指数", "1000.0", "2.0", "1.0", "1.0",
             "0", "0", "0", "0", "否", "板块"],
        ],
    }]}


def test_is_quota_error_recognises_real_marker_only():
    assert sf.is_quota_error(RuntimeError(QUOTA_TEXT))
    assert sf.is_quota_error(RuntimeError("MCP error -32603: connection timeout"))
    assert not sf.is_quota_error(ValueError("参数写错了"))
    assert not sf.is_quota_error(RuntimeError("上游返回空数据"))


def test_build_mx_query_strips_tdx_exclusions_and_keeps_real_shape():
    from src.data.screening_filter import EXCLUDE_CLAUSE
    q = sf.build_mx_query(f"股价4到15元 主力净流入 涨幅1%到7% 华为 {EXCLUDE_CLAUSE}", 60)
    assert q.startswith("今日股价4到15元 主力净流入 涨幅1%到7% 华为、非ST的A股")
    assert "剔除科创板" not in q and "A股 股价" not in q
    assert "取前 60 只" in q and "主力净额" in q


def test_parse_mx_screener_payload_maps_standard_fields_and_time():
    out = sf.parse_mx_screener_payload(_payload())
    assert out["total"] == 2   # 仅统计有效 A 股行（剔除 ST 与非 6 位代码）
    assert out["as_of"] == "2026-12-25"
    assert out["quote_time"] == "10:34"
    assert out["as_of_source"] == "mx_column_suffix"
    # ST 标记与非 6 位代码被剔除
    assert [r["code"] for r in out["rows"]] == ["600519", "300921"]
    row = out["rows"][0]
    assert row["name"] == "贵州茅台"
    assert row["price"] == 1500.0 and row["change"] == 3.5
    assert row["turnover"] == 2.1 and row["volume_ratio"] == 1.8
    assert row["net_inflow"] == 1.2e8
    assert row["float_mv"] == 1.9e12
    assert row["volume"] == 3e6 and row["amount"] == 2e9
    assert row["provider"] == "eastmoney_mx" and row["as_of"] == "2026-12-25"
    assert row["ma_bull"] is None and row["stronger"] is None
    assert row["price_volume_tag"] is False


def test_screen_stocks_mx_filters_cold_and_marks_degrade(monkeypatch):
    monkeypatch.setattr(MXClient, "call_tool", lambda self, name, query: _payload())
    out = sf.screen_stocks_mx("主力净流入", page_size=5, exclude_cold=True,
                              degrade_reason=QUOTA_TEXT)
    assert out["degraded"] is True and out["provider"] == "eastmoney_mx"
    assert out["degrade_reason"] == QUOTA_TEXT
    assert out["quote_time"] == "10:34" and out["as_of"] == "2026-12-25"
    assert [r["code"] for r in out["results"]] == ["600519"]
    assert "mx_stocks_screener" in out["notes"][0]


def test_tdx_screen_stocks_page_falls_back_on_quota(monkeypatch):
    def boom(self, tool, arguments):
        raise RuntimeError(QUOTA_TEXT)
    monkeypatch.setattr(TDXClient, "call", boom)
    monkeypatch.setattr(MXClient, "call_tool", lambda self, name, query: _payload())
    out = TDXClient().screen_stocks_page("主力净流入", page_size=5)
    assert out["degraded"] is True and out["provider"] == "eastmoney_mx"
    assert [r["code"] for r in out["results"]] == ["600519"]


def test_tdx_screen_stocks_raw_falls_back_with_raw_dict(monkeypatch):
    def boom(self, tool, arguments):
        raise RuntimeError(QUOTA_TEXT)
    monkeypatch.setattr(TDXClient, "call", boom)
    monkeypatch.setattr(MXClient, "call_tool", lambda self, name, query: _payload())
    out = TDXClient().screen_stocks_raw("涨幅2%到5%", page_size=20)
    assert out["degraded"] is True and len(out["rows"]) == 1
    assert isinstance(out["rows"][0]["raw"], dict)
    assert out["rows"][0]["provider"] == "eastmoney_mx"


def test_non_quota_error_is_not_silently_degraded(monkeypatch):
    def boom(self, tool, arguments):
        raise ValueError("本地参数错误")
    monkeypatch.setattr(TDXClient, "call", boom)
    with pytest.raises(ValueError, match="本地参数错误"):
        TDXClient().screen_stocks_page("主力净流入")


def test_api_screening_returns_degraded_metadata(monkeypatch):
    def boom(self, tool, arguments):
        raise RuntimeError(QUOTA_TEXT)
    monkeypatch.setattr(TDXClient, "call", boom)
    monkeypatch.setattr(MXClient, "call_tool", lambda self, name, query: _payload())
    res = TestClient(app).post("/api/screening", json={
        "query": "主力净流入", "page_size": 5, "exclude_cold": True})
    assert res.status_code == 200
    d = res.json()
    assert d["degraded"] is True and d["provider"] == "eastmoney_mx"
    assert d["as_of"] == "2026-12-25" and d["quote_time"] == "10:34"
    assert d["match_total"] == 2 and d["total"] == 1
    assert [r["code"] for r in d["results"]] == ["600519"]
