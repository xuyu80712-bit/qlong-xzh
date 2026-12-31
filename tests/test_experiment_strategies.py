"""四体策略 + 快照（本地日线）+ 编排接入测试。"""
import pytest

from src.experiment.models import MarketSnapshot, SnapshotQuote
from src.experiment.runner import run_daily
from src.experiment.snapshot import snapshot_from_local_kline
from src.experiment.strategies import (
    default_strategies, event_driven_strategy, fundamental_strategy,
    momentum_strategy, reversal_strategy,
)


def _snap(quotes):
    return MarketSnapshot(date="2026-12-31", snapshot_time="15:30", quotes=quotes)


def _q(code, pct=None, turnover=None, mv=None):
    return SnapshotQuote(code, f"股票{code}", close=10.0, pct_chg=pct,
                         turnover=turnover, float_mv=mv)


def test_momentum_picks_highest_pct():
    snap = _snap([_q("1", pct=3.0), _q("2", pct=9.0), _q("3", pct=5.0), _q("4", pct=1.0)])
    picks = momentum_strategy(snap, top_n=2)
    assert [p.code for p in picks] == ["2", "3"]
    assert all(p.reason_label == "动量" for p in picks)
    assert round(sum(p.weight for p in picks), 4) == 0.9


def test_reversal_picks_lowest_pct():
    snap = _snap([_q("1", pct=3.0), _q("2", pct=-9.0), _q("3", pct=-5.0), _q("4", pct=1.0)])
    picks = reversal_strategy(snap, top_n=2)
    assert [p.code for p in picks] == ["2", "3"]
    assert all(p.reason_label == "反转" for p in picks)


def test_fundamental_picks_largest_mv():
    snap = _snap([_q("1", mv=1e9), _q("2", mv=5e9), _q("3", mv=3e9)])
    picks = fundamental_strategy(snap, top_n=2)
    assert [p.code for p in picks] == ["2", "3"]
    assert all(p.reason_label == "基本面" for p in picks)


def test_event_driven_picks_highest_turnover():
    snap = _snap([_q("1", turnover=3.0), _q("2", turnover=15.0), _q("3", turnover=8.0)])
    picks = event_driven_strategy(snap, top_n=2)
    assert [p.code for p in picks] == ["2", "3"]
    assert all(p.reason_label == "事件驱动" for p in picks)


def test_strategy_skips_missing_field():
    snap = _snap([_q("1", pct=None), _q("2", pct=None)])
    assert momentum_strategy(snap) == []          # 全部缺失 → 空组合
    assert reversal_strategy(_snap([_q("1", pct=None)])) == []


def test_default_strategies_covers_all_agents():
    st = default_strategies()
    assert set(st) == {"A", "B", "C", "D"}


def test_snapshot_from_local_kline_missing_file():
    with pytest.raises(FileNotFoundError):
        snapshot_from_local_kline("1990-01-01")


def test_run_daily_uses_default_strategies(tmp_path, monkeypatch):
    from src.experiment import ledger, runner, snapshot as snap_mod
    from src.experiment.agents import AGENT_DIR

    monkeypatch.setattr(snap_mod, "SNAP_DIR", tmp_path / "snaps")
    monkeypatch.setattr(ledger, "LEDGER_DIR", str(tmp_path / "ledger_root"))
    monkeypatch.setattr("src.experiment.agents.AGENT_DIR", tmp_path / "agents")
    # 用假快照源，避免依赖真实本地日线
    def fake_snap(day):
        return _snap([_q("1", pct=9.0, mv=1e9, turnover=5.0),
                      _q("2", pct=-8.0, mv=2e9, turnover=4.0),
                      _q("3", pct=5.0, mv=3e9, turnover=15.0)])
    monkeypatch.setattr(runner, "snapshot_from_local_kline", fake_snap)

    r = run_daily("2026-12-31")
    assert r["quote_count"] == 3
    assert {s.agent for s in r["submissions"]} == {"A", "B", "C", "D"}
    # 四体都有提交（默认策略基于快照字段都能选出）
    assert all(len(s.picks) > 0 for s in r["submissions"])
