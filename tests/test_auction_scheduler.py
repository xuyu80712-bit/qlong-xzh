import json
import os
import subprocess
import sys

import pytest

import src.auction_scheduler as sch


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_acquire_writes_owner_pid(tmp_path):
    lock = tmp_path / "2026-12-28_auction.lock"
    assert sch._acquire(lock) is None                       # 首次抢占成功
    assert lock.read_text(encoding="utf-8") == str(os.getpid())
    assert sch._acquire(lock) == str(os.getpid())           # 已被占用，返回持有者


def test_acquire_reads_legacy_empty_lock_as_unknown(tmp_path):
    lock = tmp_path / "legacy.lock"
    lock.write_text("", encoding="utf-8")                   # 旧版调度器留下的空锁
    assert sch._acquire(lock) == "unknown"


def test_pid_alive_self_dead_and_unknown():
    assert sch._pid_alive(str(os.getpid())) is True
    assert sch._pid_alive(str(_dead_pid())) is False
    assert sch._pid_alive("unknown") is True                # 无法判定时按存活，避免重复执行


def test_recover_interrupted_releases_only_dead_owner(tmp_path, monkeypatch):
    pick = tmp_path / "picks"
    pick.mkdir()
    monkeypatch.setattr(sch.ap, "PICK_DIR", pick)
    logs = []
    monkeypatch.setattr(sch, "log", logs.append)
    dead = _dead_pid()
    (pick / "2026-12-28_auction.lock").write_text(str(dead), encoding="utf-8")
    (pick / "2026-12-28_endday.lock").write_text(str(os.getpid()), encoding="utf-8")

    state = {
        "2026-12-28_auction": sch.RUNNING,                      # 持有者已退出 → 回收
        "2026-12-28_endday": sch.RUNNING,                       # 持有者仍在执行 → 保留
        "2026-12-28_pre0925": "2026-12-28T09:24:03",            # 已完成 → 不动
    }
    out = sch.recover_interrupted(state)

    assert set(out) == {"2026-12-28_endday", "2026-12-28_pre0925"}
    assert not (pick / "2026-12-28_auction.lock").exists()
    assert (pick / "2026-12-28_endday.lock").exists()
    assert any("2026-12-28_auction" in m for m in logs)


# ---------------------------------------------------------------- 休市二次校验 / 首板池 / 采样复用
def _quotes(n, as_of, with_price=True):
    return {f"6000{i:02d}": {"price": 10.0 if with_price else None, "as_of": as_of} for i in range(n)}


def test_market_closed_today_requires_enough_valid_quotes(monkeypatch):
    monkeypatch.setattr(sch, "_now", lambda: sch.datetime(2027, 1, 4, 9, 24, tzinfo=sch._TZ))
    assert sch.market_closed_today({"quotes": _quotes(27, "20261231")}) is True    # 行情日期停在上一个交易日
    assert sch.market_closed_today({"quotes": _quotes(27, "20270104")}) is False   # 正常交易日
    assert sch.market_closed_today({"quotes": _quotes(27, "20261231", with_price=False)}) is False  # 无有效报价，不判定
    assert sch.market_closed_today({"quotes": _quotes(3, "20261231")}) is False    # 有效报价太少，不判定


def test_load_pre_quotes_rejects_thin_sample(tmp_path, monkeypatch):
    monkeypatch.setattr(sch.ap, "PICK_DIR", tmp_path)
    monkeypatch.setattr(sch, "_now", lambda: sch.datetime(2026, 12, 28, 9, 27, tzinfo=sch._TZ))
    assert sch._load_pre_quotes() is None                                       # 无采样文件
    (tmp_path / "2026-12-28_pre0925.json").write_text(json.dumps({"quotes": _quotes(3, "20261228")}), encoding="utf-8")
    assert sch._load_pre_quotes() is None                                       # 有效报价不足
    (tmp_path / "2026-12-28_pre0925.json").write_text(json.dumps({"sampled_at": "x", "quotes": _quotes(6, "20261228")}), encoding="utf-8")
    assert sch._load_pre_quotes()["sampled_at"] == "x"


def test_refresh_first_board_pool(tmp_path, monkeypatch):
    from src.strategy import first_board

    monkeypatch.setattr(sch.ap, "ROOT", tmp_path)
    monkeypatch.setattr(first_board, "ARCHIVE_DIR", tmp_path / "var" / "limitup_archive")
    calls = []

    def fake_refresh(base):
        calls.append(base)
        return {"first_board_count": 9, "excluded_count": 2}

    monkeypatch.setattr(first_board, "refresh_pool", fake_refresh)
    monkeypatch.setattr(first_board, "load_pool", lambda: {"base_date": "2026-12-24"})

    snaps = tmp_path / "var" / "watchlist_snapshots"
    snaps.mkdir(parents=True)
    (snaps / "2026-12-25.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("src.data.trading_calendar.prev_trading_day", lambda: "20261225")   # 交易日历为紧凑格式
    assert "首板池[关注池快照降级]已更新为基准日 2026-12-25：首板 9 只" in sch.refresh_first_board_pool()
    assert calls == ["2026-12-25"]

    # 全市场涨停建档存在 → 优先取归档通道
    arch = tmp_path / "var" / "limitup_archive"
    arch.mkdir(parents=True)
    (arch / "2026-12-25.json").write_text("{}", encoding="utf-8")
    calls.clear()
    assert "首板池[全市场涨停建档]已更新为基准日 2026-12-25" in sch.refresh_first_board_pool()
    assert calls == ["2026-12-25"]

    # 缺少上一交易日建档与收盘快照 → 保留旧池并说明
    (arch / "2026-12-25.json").unlink()
    (tmp_path / "var" / "watchlist_snapshots" / "2026-12-25.json").unlink()
    calls.clear()
    msg = sch.refresh_first_board_pool()
    assert "缺少 2026-12-25 的全市场涨停建档与收盘跟踪快照" in msg and "2026-12-24" in msg and calls == []

    # 基准日已是上一交易日 → 不动
    monkeypatch.setattr(first_board, "load_pool", lambda: {"base_date": "2026-12-25"})
    assert "无需更新" in sch.refresh_first_board_pool() and calls == []


def test_do_auction_reuses_pre_sample_without_live_quotes(tmp_path, monkeypatch):
    monkeypatch.setattr(sch.ap, "PICK_DIR", tmp_path)
    monkeypatch.setattr(sch.ap, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(sch, "_now", lambda: sch.datetime(2026, 12, 28, 9, 27, tzinfo=sch._TZ))
    (tmp_path / "2026-12-28_pre0925.json").write_text(
        json.dumps({"sampled_at": "2026-12-28T09:24:03", "quotes": _quotes(6, "20261228")}), encoding="utf-8")
    seen = {}

    def fake_run_auction(top=5, quotes_override=None, **kw):
        seen["override"] = quotes_override
        return {"date": "2026-12-28", "generated_at": "", "as_of": "", "quote_time": "", "market_phase": "",
                "provider": "", "candidate_source": "", "quoted_count": 6, "candidate_count": 6,
                "plans": {k: {"name": k, "eligible_count": 0, "excluded_count": 0, "logic": "", "weights": {}, "picks": []}
                          for k in "AB"},
                "board_avg_gap_pct": {}, "notes": [],
                "data_fallback": {"used": True, "reason": "复用 09:24 竞价末段采样（未重复调用行情通道）",
                                  "source": "2026-12-28_pre0925.json", "sampled_at": None, "coverage": "6/6", "caveat": ""}}

    monkeypatch.setattr(sch.ap, "run_auction", fake_run_auction)
    monkeypatch.setattr(sch.ap, "fetch_quotes", lambda codes: pytest.fail("09:27 不应调用行情通道"))
    sch.do_auction()
    assert seen["override"] is not None and len(seen["override"]) == 6
    text = (tmp_path / "竞价选股_20261228_0927移交摘要.md").read_text(encoding="utf-8")
    assert "行情口径：09:24 竞价末段采样" in text and "2026-12-28T09:24:03" in text and "数据回退" not in text
