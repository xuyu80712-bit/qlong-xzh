"""复盘读回与 review_previous_day 测试。"""
import json

import pytest

from src.experiment.agents import SelectionAgent
from src.experiment.models import MarketSnapshot, Pick, SnapshotQuote
from src.experiment.runner import load_submissions, review_previous_day


def _snap(date, quotes):
    return MarketSnapshot(date=date, snapshot_time="15:30", quotes=quotes)


def _q(code, close):
    return SnapshotQuote(code, f"股票{code}", close=close)


def _write_submission(agent_dir, agent, date, codes, weights):
    a = SelectionAgent(agent, base_dir=agent_dir / agent)
    picks = [Pick(c, f"股票{c}", w, "动量", 1, f"理由-{c}") for c, w in zip(codes, weights)]
    a._persist(type("S", (), {
        "agent": agent, "date": date, "snapshot_time": "15:30", "snapshot_hash": "h",
        "picks": picks, "total_position": sum(weights), "cash": 0.0,
        "max_single_weight": 0.4, "risk_note": "", "submitted_at": "t", "hash": "x",
    })())


def test_load_submissions_roundtrip(tmp_path):
    _write_submission(tmp_path, "A", "2026-12-30", ["600519", "000858"], [0.4, 0.6])
    _write_submission(tmp_path, "B", "2026-12-30", ["601318"], [0.3])
    subs = load_submissions("2026-12-30", agent_dir=tmp_path)
    assert {s.agent for s in subs} == {"A", "B"}
    a = next(s for s in subs if s.agent == "A")
    assert [(p.code, p.weight) for p in a.picks] == [("600519", 0.4), ("000858", 0.6)]


def test_load_submissions_missing_date_empty(tmp_path):
    assert load_submissions("1990-01-01", agent_dir=tmp_path) == []


def test_review_previous_day_end_to_end(tmp_path, monkeypatch):
    import src.experiment.runner as runner
    import src.experiment.ledger as ledger
    from src.experiment import snapshot as snap_mod

    # 上一交易日提交
    _write_submission(tmp_path / "agents", "A", "2026-12-30", ["600519"], [0.4])
    _write_submission(tmp_path / "agents", "B", "2026-12-30", ["000858"], [0.4])
    _write_submission(tmp_path / "agents", "C", "2026-12-30", ["601318"], [0.3])
    _write_submission(tmp_path / "agents", "D", "2026-12-30", ["600519"], [0.3])

    monkeypatch.setattr("src.experiment.agents.AGENT_DIR", tmp_path / "agents")
    monkeypatch.setattr(ledger, "LEDGER_DIR", str(tmp_path / "ledger_root"))

    # 交易日历：今日 12-31，上一交易日 12-30
    monkeypatch.setattr("src.data.trading_calendar.prev_trading_day", lambda d=None: "20261230")
    # 收盘价：12-30 建仓价 vs 12-31 结算价
    def fake_kline(date):
        closes = {
            "2026-12-30": [("600519", 1500.0), ("000858", 120.0), ("601318", 50.0)],
            "2026-12-31": [("600519", 1650.0), ("000858", 114.0), ("601318", 51.0)],
        }[date]
        return _snap(date, [_q(c, p) for c, p in closes])
    monkeypatch.setattr(runner, "snapshot_from_local_kline", fake_kline)

    r = review_previous_day("2026-12-31", out_dir=tmp_path)
    assert r["status"] == "ok" and r["reviewed"] == "2026-12-30"
    # A 茅台 +10% 领先，B 五粮液 -5%
    assert r["scores"][0]["agent"] == "A"
    assert (tmp_path / "四体复盘日报_2026-12-30.md").exists()


def test_review_previous_day_skip_no_submissions(tmp_path, monkeypatch):
    import src.experiment.runner as runner

    monkeypatch.setattr("src.experiment.agents.AGENT_DIR", tmp_path / "agents")
    monkeypatch.setattr("src.data.trading_calendar.prev_trading_day", lambda d=None: "20261230")
    r = review_previous_day("2026-12-31")
    assert r["status"] == "skip" and "无四体提交" in r["reason"]
