"""四路实验编排入口测试：快照 → 通道提交读取 → 复盘 的端到端链路。"""
import json

import pytest

from src.experiment import ledger
from src.experiment.models import MarketSnapshot, Pick, SnapshotQuote, Submission
from src.experiment.runner import generate_snapshot, run_review, run_submissions


def _snap():
    return MarketSnapshot(date="2026-12-31", snapshot_time="15:30", quotes=[
        SnapshotQuote("600519", "贵州茅台", close=1500.0),
        SnapshotQuote("000858", "五粮液", close=120.0),
        SnapshotQuote("601318", "中国平安", close=50.0),
    ])


def _write_channel(root, channel, date, picks):
    """按通道路径模板写一份真实提交档案（模拟四路各自落盘）。"""
    from src.experiment.config import CHANNEL_PATHS

    tpl = CHANNEL_PATHS[channel]["morning"]
    path = root / tpl.format(date=date.replace("-", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "channel": channel, "trade_date": date, "generated_at": "2026-12-31T15:30:00",
        "status": "ok", "picks": picks,
    }, ensure_ascii=False), encoding="utf-8")
    return path


def test_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "LEDGER_DIR", str(tmp_path / "ledger"))
    root = tmp_path

    _write_channel(root, "LocModel", "2026-12-31",
                   [{"code": "600519", "name": "贵州茅台", "reasons": ["强势突破"]}])
    _write_channel(root, "QwenGoStocks", "2026-12-31",
                   [{"code": "000858", "name": "五粮液", "reasons": ["打板"]}])
    _write_channel(root, "RaccoonStocks", "2026-12-31",
                   [{"code": "601318", "name": "中国平安", "reasons": ["低估值"]}])
    _write_channel(root, "finance-select", "2026-12-31",
                   [{"code": "600519", "name": "贵州茅台", "reasons": ["事件驱动"]}])

    subs = run_submissions("2026-12-31", slot="morning", root=root)
    assert {s.agent for s in subs} == {"LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select"}

    nxt = {"600519": 1650.0, "000858": 114.0, "601318": 51.0}
    prev = {"600519": 1500.0, "000858": 120.0, "601318": 50.0}
    result = run_review("2026-12-31", subs,
                        next_close={s.agent: nxt for s in subs},
                        prev_close={s.agent: prev for s in subs},
                        out_path=tmp_path / "report.md")

    # LocModel 与 finance-select 都持有茅台（+10%）并列领先
    assert result["scores"][0]["agent"] in {"LocModel", "finance-select"}
    assert (tmp_path / "report.md").exists()
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "日报" in text
    # LocModel 与 finance-select 同持茅台，触发趋同风险
    assert any(a["kind"] == "趋同风险" for a in result["anomalies"])


def test_generate_snapshot_with_quotes(tmp_path, monkeypatch):
    from src.experiment import snapshot as snap_mod
    monkeypatch.setattr(snap_mod, "SNAP_DIR", tmp_path / "snaps")
    snap = generate_snapshot("2026-12-31",
                             quotes=[{"code": "600519", "name": "贵州茅台", "close": 1500.0}],
                             from_active_pool=False)
    assert snap.hash
    assert (tmp_path / "snaps" / "2026-12-31.json").exists()
