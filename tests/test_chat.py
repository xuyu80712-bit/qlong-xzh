"""智能问答接口单测：单只代码返回综合分析报告，多只代码返回摘要。"""
from __future__ import annotations

import pandas as pd
from fastapi.testclient import TestClient

from src.services.api import app


def test_chat_single_code_returns_full_report(monkeypatch):
    def fake_analyze(code):
        return {"code": code, "name": "大港股份", "as_of": "2026-12-26",
                "report": "# 大港股份（002077）综合分析\n\n## 🎯 核心结论：观望/减仓，暂不出手\n",
                "verdict": "观望/减仓，暂不出手", "capital": None, "chip": None}

    monkeypatch.setattr("src.data.stock_analysis.analyze_stock", fake_analyze)
    r = TestClient(app).post("/api/chat", json={"message": "002077"})
    assert r.status_code == 200
    body = r.json()
    assert "综合分析" in body["reply"]
    assert "核心结论" in body["reply"]
    assert body["code"] == "002077"
    assert body["name"] == "大港股份"


def test_chat_single_code_deduplicates_repeated_code(monkeypatch):
    calls = {"n": 0}

    def fake_analyze(code):
        calls["n"] += 1
        return {"code": code, "name": "X", "as_of": None, "report": "# X 综合分析", "verdict": "谨慎关注",
                "capital": None, "chip": None}

    monkeypatch.setattr("src.data.stock_analysis.analyze_stock", fake_analyze)
    r = TestClient(app).post("/api/chat", json={"message": "002077 大港股份 002077"})
    assert r.status_code == 200
    assert calls["n"] == 1          # 重复代码只分析一次
    assert "综合分析" in r.json()["reply"]


def test_chat_multi_code_returns_summary(monkeypatch):
    def fake_quote(code):
        return {"BaseInfo": {"Name": f"股票{code}"},
                "HQInfo": {"Now": 12.8}, "ExtInfo": {"SYL": 82.96, "ZSZ": 7.4e9}}

    def fake_kline(code, want_num=21):
        return pd.DataFrame({"close": [10.0] * 20 + [9.1]},
                            index=pd.date_range("2024-01-01", periods=21, freq="B"))

    monkeypatch.setattr("src.services.api._get_quote", fake_quote)
    monkeypatch.setattr("src.services.api._get_kline", fake_kline)
    r = TestClient(app).post("/api/chat", json={"message": "002077 600519"})
    assert r.status_code == 200
    reply = r.json()["reply"]
    assert "股票002077（002077）" in reply and "最新价 12.80" in reply
    assert "市盈率 82.96" in reply
    assert "提示：发送单个股票代码" in reply


def test_chat_no_code_returns_help():
    r = TestClient(app).post("/api/chat", json={"message": "今天大盘怎么样"})
    assert r.status_code == 200
    assert "股票代码" in r.json()["reply"]


def test_chat_single_code_failure_degrades(monkeypatch):
    def boom(code):
        raise RuntimeError("上游不可用")

    monkeypatch.setattr("src.data.stock_analysis.analyze_stock", boom)
    r = TestClient(app).post("/api/chat", json={"message": "002077"})
    assert r.status_code == 200
    assert "综合分析生成失败" in r.json()["reply"]
