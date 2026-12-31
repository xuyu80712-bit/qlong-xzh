"""四体选股实验编排入口测试：快照 → 四体提交 → 复盘 的端到端链路。"""
import json

import pytest

from src.experiment import ledger
from src.experiment.models import MarketSnapshot, Pick, SnapshotQuote
from src.experiment.runner import generate_snapshot, run_review, run_submissions


def _snap():
    return MarketSnapshot(date="2026-12-31", snapshot_time="15:30", quotes=[
        SnapshotQuote("600519", "贵州茅台", close=1500.0),
        SnapshotQuote("000858", "五粮液", close=120.0),
        SnapshotQuote("601318", "中国平安", close=50.0),
    ])


def _strategies():
    def a(s):
        return [Pick("600519", "贵州茅台", 0.4, "动量", 2, "强势突破")]

    def b(s):
        return [Pick("000858", "五粮液", 0.4, "反转", 3, "超跌反弹")]

    def c(s):
        return [Pick("601318", "中国平安", 0.3, "基本面", 5, "低估值")]

    def d(s):
        return [Pick("600519", "贵州茅台", 0.35, "事件驱动", 1, "利好催化")]

    return {"A": a, "B": b, "C": c, "D": d}


def test_end_to_end(tmp_path, monkeypatch):
    base = str(tmp_path)
    monkeypatch.setattr(ledger, "LEDGER_DIR", base + "/ledger_root")  # 通过 base_dir 传入更稳妥

    snap = _snap()
    subs = run_submissions(snap, _strategies())
    assert len(subs) == 4
    assert {s.agent for s in subs} == {"A", "B", "C", "D"}

    # 次日行情：A/D 持有的茅台涨 10%，B 五粮液跌 5%，C 平安涨 2%
    nxt = {"600519": 1650.0, "000858": 114.0, "601318": 51.0}
    prev = {"600519": 1500.0, "000858": 120.0, "601318": 50.0}
    result = run_review("2026-12-31", subs,
                        next_close={a: nxt for a in "ABCD"},
                        prev_close={a: prev for a in "ABCD"},
                        out_path=tmp_path / "report.md")

    # A（茅台+10%）领先
    assert result["scores"][0]["agent"] == "A"
    assert (tmp_path / "report.md").exists()
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "日报" in text and "A 领先" in text
    # A 与 D 都持有茅台，触发趋同风险
    assert any(a["kind"] == "趋同风险" for a in result["anomalies"])


def test_generate_snapshot_with_quotes(tmp_path, monkeypatch):
    from src.experiment import snapshot as snap_mod
    monkeypatch.setattr(snap_mod, "SNAP_DIR", tmp_path / "snaps")
    base = str(tmp_path / "ledger")
    snap = generate_snapshot("2026-12-31",
                             quotes=[{"code": "600519", "name": "贵州茅台", "close": 1500.0}],
                             from_active_pool=False)
    assert snap.hash
    assert (tmp_path / "snaps" / "2026-12-31.json").exists()
