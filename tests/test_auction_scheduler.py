import os
import subprocess
import sys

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
