"""台账幂等性测试：同日重跑不重复写记录。"""
import pytest

from src.experiment import ledger


def test_append_record_idempotent_with_unique_key(tmp_path):
    base = str(tmp_path)
    r1 = ledger.append_record("score", "2026-12-31", {"agent": "A", "next_day_return": 0.1},
                              base_dir=base, unique_key="score:A")
    r2 = ledger.append_record("score", "2026-12-31", {"agent": "A", "next_day_return": 0.1},
                              base_dir=base, unique_key="score:A")
    assert r1.seq == r2.seq          # 幂等：返回已有记录，不新增
    assert len(ledger.read_records(base)) == 1


def test_append_record_without_key_allows_duplicates(tmp_path):
    base = str(tmp_path)
    ledger.append_record("score", "2026-12-31", {"agent": "A"}, base_dir=base)
    ledger.append_record("score", "2026-12-31", {"agent": "A"}, base_dir=base)
    assert len(ledger.read_records(base)) == 2


def test_idempotent_record_keeps_chain_valid(tmp_path):
    base = str(tmp_path)
    ledger.append_record("score", "2026-12-31", {"agent": "A"}, base_dir=base, unique_key="score:A")
    ledger.append_record("score", "2026-12-31", {"agent": "A"}, base_dir=base, unique_key="score:A")
    ledger.append_record("score", "2026-12-31", {"agent": "B"}, base_dir=base, unique_key="score:B")
    assert ledger.verify_chain(base_dir=base)["ok"] is True
    assert len(ledger.read_records(base)) == 2


def test_run_submissions_idempotent(tmp_path, monkeypatch):
    from src.experiment import ledger as ledger_mod
    from src.experiment.models import MarketSnapshot, Pick, SnapshotQuote
    from src.experiment.runner import run_submissions

    monkeypatch.setattr(ledger_mod, "LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setattr("src.experiment.agents.AGENT_DIR", tmp_path / "agents")
    snap = MarketSnapshot(date="2026-12-31", snapshot_time="15:30",
                          quotes=[SnapshotQuote("600519", "贵州茅台", close=1500.0)])
    strat = lambda s: [Pick("600519", "贵州茅台", 0.3, "动量", 1, "强势")]
    run_submissions(snap, {a: strat for a in "ABCD"})
    run_submissions(snap, {a: strat for a in "ABCD"})
    # 四个 agent 各一条，重复运行不增加
    subs = [r for r in ledger_mod.read_records(str(tmp_path / "ledger")) if r.kind == "submission"]
    assert len(subs) == 4
