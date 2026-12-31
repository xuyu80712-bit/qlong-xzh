"""DEC-001 指令发布测试。"""
import json

from src.experiment import decree


def test_publish_writes_daily_md_and_meta(tmp_path):
    r = decree.publish("2027-01-05", out_dir=tmp_path)
    assert r["status"] == "ok"
    assert (tmp_path / "2027-01-05.md").exists()
    meta = json.loads((tmp_path / "2027-01-05.json").read_text(encoding="utf-8"))
    assert meta["decree"] == "DEC-001"
    assert meta["date"] == "2027-01-05"
    assert meta["sha256"] == r["sha256"]
    assert set(meta["receivers"]) == {"LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select"}


def test_publish_idempotent(tmp_path):
    r1 = decree.publish("2027-01-05", out_dir=tmp_path)
    r2 = decree.publish("2027-01-05", out_dir=tmp_path)
    assert r1["sha256"] == r2["sha256"]
    assert len(list(tmp_path.glob("2027-01-05.*"))) == 2  # md + json，不重复


def test_latest_text_matches_source(tmp_path):
    decree.publish("2027-01-05", out_dir=tmp_path)
    latest = decree.latest_text(out_dir=tmp_path)
    assert latest is not None and "DEC-001" in latest
    assert latest == (tmp_path / "2027-01-05.md").read_text(encoding="utf-8")


def test_decree_dispatched_in_scheduler():
    from src.auction_scheduler import SCHEDULE, run_job
    kinds = {k for _, _, k in SCHEDULE}
    assert "decree" in kinds
    times = {t for t, _, k in SCHEDULE if k == "decree"}
    assert times == {"15:40"}
    # 15:40 早于 15:41 experiment，指令在提交前发布
    order = [k for _, k, _ in SCHEDULE]
    assert order.index("decree") < order.index("experiment")
