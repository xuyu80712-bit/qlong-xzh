from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from src.core.snapshot_mgr import (
    FileSnapshotStore,
    InMemorySnapshotStore,
    SnapshotChecksumError,
    SnapshotError,
    SnapshotManager,
    SnapshotNotFoundError,
)

IDX = pd.date_range("2024-01-01", periods=25, freq="B")
DATA = pd.DataFrame({"close": np.arange(25.0) + 0.1, "volume": np.arange(25) * 1000, "code": "X"}, index=IDX)


def make(store):
    return SnapshotManager(store)


@pytest.mark.parametrize("factory", [InMemorySnapshotStore, FileSnapshotStore])
def test_create_load_and_as_of_filter(tmp_path, factory):
    store = factory(str(tmp_path / "snap")) if factory is FileSnapshotStore else factory()
    sm = make(store)
    meta = sm.create_snapshot(DATA, "src", datetime(2024, 1, 19), chunk_size=10)
    assert meta.row_count == 15 and len(meta.chunk_ids) == 2
    back = sm.load_snapshot(meta.key)
    assert list(back["close"]) == list(DATA["close"].iloc[:15])
    assert sm.get_snapshot_at("src", datetime(2024, 1, 19)).key == meta.key


def test_two_snapshots_do_not_mix():
    sm = make(InMemorySnapshotStore())
    a = sm.create_snapshot(DATA, "A", datetime(2024, 1, 19), chunk_size=10)
    b = sm.create_snapshot(DATA, "B", IDX[-1], chunk_size=10)
    assert len(sm.load_snapshot(a.key)) == 15 and len(sm.load_snapshot(b.key)) == 25
    assert list(sm.load_snapshot(a.key)["close"])[:3] == [0.1, 1.1, 2.1]
    assert len(sm.list_snapshots()) == 2 and len(sm.list_snapshots("A")) == 1


def test_missing_snapshot_raises():
    with pytest.raises(SnapshotNotFoundError):
        make(InMemorySnapshotStore()).get_snapshot_at("never", datetime(2024, 1, 1))
    with pytest.raises(SnapshotNotFoundError):
        make(InMemorySnapshotStore()).load_snapshot("nope")


def test_tampered_chunk_is_detected(tmp_path):
    sm = make(FileSnapshotStore(str(tmp_path / "snap")))
    meta = sm.create_snapshot(DATA, "src", datetime(2024, 1, 31), chunk_size=25)
    path = tmp_path / "snap" / f"{meta.chunk_ids[0]}.json"
    path.write_text(path.read_text(encoding="utf-8").replace("0.1", "99.1"), encoding="utf-8")
    with pytest.raises(SnapshotChecksumError):
        sm.load_snapshot(meta.key)


def test_duplicate_and_invalid_inputs_raise(tmp_path):
    sm = make(InMemorySnapshotStore())
    sm.create_snapshot(DATA, "A", datetime(2024, 1, 31))
    with pytest.raises(SnapshotError):
        sm.create_snapshot(DATA, "A", datetime(2024, 1, 31))
    with pytest.raises(ValueError):
        sm.create_snapshot(DATA.reset_index(drop=True), "B", datetime(2024, 1, 31))
    with pytest.raises(ValueError):
        sm.create_snapshot(DATA.assign(when=datetime(2024, 1, 1)), "B", datetime(2024, 1, 31))
    with pytest.raises(ValueError):
        sm.create_snapshot(DATA, "B", datetime(2023, 1, 1))


def test_integral_valued_float_columns_round_trip(tmp_path):
    """真实行情里成交量这类"取值都是整数的浮点列"，读回后不能被推断成整数"""
    data = pd.DataFrame({"close": [3351.76, 2967.25], "volume": [50273106200.0, 45526238300.0]},
                        index=pd.DatetimeIndex(["2024-12-31", "2024-12-30"]))
    for store in (InMemorySnapshotStore(), FileSnapshotStore(str(tmp_path / "s"))):
        sm = make(store)
        meta = sm.create_snapshot(data, "x", datetime(2024, 12, 31), chunk_size=1)
        back = sm.load_snapshot(meta.key)
        assert str(back["volume"].dtype) == "float64" and list(back["volume"]) == [50273106200.0, 45526238300.0]


def test_delete_removes_chunks():
    store = InMemorySnapshotStore()
    sm = make(store)
    meta = sm.create_snapshot(DATA, "A", datetime(2024, 1, 31), chunk_size=10)
    assert len(store.list_chunks()) == 3
    sm.delete_snapshot(meta.key)
    assert store.list_chunks() == [] and sm.list_snapshots() == []


def test_file_snapshot_survives_process_restart(tmp_path):
    """FileSnapshotStore 场景下，用同一 store 重建 manager 能从元数据索引恢复快照"""
    base = str(tmp_path / "snap")
    sm = SnapshotManager(FileSnapshotStore(base))
    meta = sm.create_snapshot(DATA, "src", datetime(2024, 1, 19), chunk_size=10)
    key = meta.key

    sm2 = SnapshotManager(FileSnapshotStore(base))
    assert sm2.get_snapshot_at("src", datetime(2024, 1, 19)).key == key
    back = sm2.load_snapshot(key)
    assert len(back) == 15 and list(back["close"]) == list(DATA["close"].iloc[:15])

    sm2.delete_snapshot(key)
    sm3 = SnapshotManager(FileSnapshotStore(base))
    with pytest.raises(SnapshotNotFoundError):
        sm3.get_snapshot_at("src", datetime(2024, 1, 19))
