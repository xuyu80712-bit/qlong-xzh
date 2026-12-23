import numpy as np
import pandas as pd
import pytest

from src.services.pipeline import AnalysisReport, run_analysis


def make_kline(n=80, drift=0.5):
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame({"open": np.linspace(10, 10 + drift * n, n),
                         "high": np.linspace(10.1, 10.1 + drift * n, n),
                         "low": np.linspace(9.9, 9.9 + drift * n, n),
                         "close": np.linspace(10, 10 + drift * n, n),
                         "volume": np.full(n, 1e6), "amount": np.full(n, 1e7)}, index=idx)


class FakeClient:
    configured = True
    _CONS = [
        {"code": "600519", "name": "贵州茅台", "market": 1, "setcode": "1"},
        {"code": "000858", "name": "五粮液", "market": 0, "setcode": "0"},
    ]

    def screener_constituents(self, name, page_size=100, max_constituents=None):
        return list(self._CONS)

    def board_constituents(self, code, max_constituents=None):
        return list(self._CONS)

    def kline(self, code, setcode="1", period="4", want_num=250, adjust="1"):
        return make_kline(drift={"600519": 0.5, "000858": -0.05}[code])

    def quotes(self, code, setcode="1"):
        return {"ExtInfo": {"ZSZ": {"600519": 2e11, "000858": 1e11}[code]}}


class _FakeEmail:
    def __init__(self, to, sent):
        self.to = to
        self._sent = sent

    def send(self, subject, body):
        self._sent["to"] = self.to
        self._sent["subject"] = subject
        return True


def test_run_analysis_returns_report(monkeypatch):
    sent = {}
    monkeypatch.setattr("src.services.pipeline.EmailNotifier", lambda to: _FakeEmail(to, sent))

    report = run_analysis("白酒", max_constituents=2, client=FakeClient(), email_to="a@qq.com",
                          rolling_window=30, sample_out_sizes=[30])

    assert isinstance(report, AnalysisReport)
    assert len(report.constituents) == 2
    assert len(report.scoring.results) == 2 and all(r.is_valid for r in report.scoring.results)
    assert len(report.backtests) == 2 and all(r.ok for r in report.backtests)
    assert sent["to"] == "a@qq.com" and "板块分析报告" in sent["subject"]


def test_report_markdown_content(monkeypatch):
    report = run_analysis("白酒", max_constituents=2, client=FakeClient(), rolling_window=30, sample_out_sizes=[30])
    md = report.to_markdown()
    assert "板块分析报告：白酒" in md
    assert "综合结果" in md
    assert "600519" in md and "000858" in md
    assert "综合分" in md and "平均收益" in md
    # 上涨的茅台综合分高于下跌的五粮液，表格按分降序
    assert md.index("600519") < md.index("000858")
