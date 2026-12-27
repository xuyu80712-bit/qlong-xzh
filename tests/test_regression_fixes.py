"""
回归测试：固化干跑抓获的两个致命 Bug 修复 + 评分引擎接线验证

Bug 1：SnapshotManager.get_snapshot(as_of) 曾缺失 —— execute_pick 主链路第一步
       即 AttributeError（干跑 2026-12-25 时发现）
Bug 2：pd.read_json 类型推理吞掉代码列前导零 —— 含代码列的快照回读校验和
       必坏（SnapshotChecksumError）；已改为手动解析 split JSON
新  ：execute_pick 评分接线（ScoringEngine.score_universe 真实 API +
       history_provider 注入 + 失败回退 gain4.score）
"""
import numpy as np
import pandas as pd
import pytest

from src.core.snapshot_mgr import (
    SnapshotManager, FileSnapshotStore, SnapshotChecksumError,
)
from src.components.pick_logic import PickTrigger


def _day_df(rows, day="2026-12-25"):
    """构造单日快照：N 只股票 = N 行，索引重复同一日期（快照为 时间×股票 长表）"""
    df = pd.DataFrame(rows)
    df.index = pd.DatetimeIndex([pd.Timestamp(day)] * len(df))
    return df


# ---------------- Bug 1 回归：get_snapshot ----------------

def test_get_snapshot_missing_returns_none():
    """空管理器取快照返回 None（execute_pick 走 no_snapshot 分支，不抛异常）"""
    mgr = SnapshotManager()
    assert mgr.get_snapshot("2026-12-25") is None


def test_get_snapshot_picks_latest_not_later():
    """按 as_of 取最近一个不晚于它的快照"""
    mgr = SnapshotManager()
    mgr.create_snapshot(
        _day_df([{"code": "sh600000", "close": 10.0}], day="2026-12-01"),
        source="test", as_of="2026-12-01")
    mgr.create_snapshot(
        _day_df([{"code": "sh600000", "close": 11.0},
                 {"code": "sz000001", "close": 5.0}], day="2026-12-03"),
        source="test", as_of="2026-12-03")

    got = mgr.get_snapshot("2026-12-02")  # 落在两快照之间 → 取 12-01
    assert got is not None and len(got) == 1

    got = mgr.get_snapshot("2026-12-05")  # 取最新 12-03
    assert got is not None and len(got) == 2


# ---------------- Bug 2 回归：前导零代码往返 ----------------

def test_leading_zero_code_roundtrip(tmp_path):
    """前导零代码列必须在文件存储往返后原样保留（校验和一致、值不变）"""
    codes = ["000001", "000002", "002872", "sh600000"]
    df = _day_df([{"code": c, "close": p}
                  for c, p in zip(codes, [10.1, 11.2, 8.18, 5.5])])

    mgr = SnapshotManager(store=FileSnapshotStore(str(tmp_path)))
    mgr.create_snapshot(df, source="codes", as_of="2026-12-25")

    # 模拟新进程重载（元数据从 _snapshots.json 恢复）
    mgr2 = SnapshotManager(store=FileSnapshotStore(str(tmp_path)))
    got = mgr2.get_snapshot("2026-12-25")  # 修复前此处必抛 SnapshotChecksumError
    assert list(got["code"]) == codes
    # 关键断言：代码列必须是字符串类（未被类型推理吞成整数）；object/StringDtype 均可接受
    assert pd.api.types.is_string_dtype(got["code"])


def test_snapshot_checksum_detects_tampering(tmp_path):
    """正常往返不误报；篡改数据仍必须报 SnapshotChecksumError（校验和职责保留）"""
    df = _day_df([{"code": "sh600000", "close": 10.0}])
    store = FileSnapshotStore(str(tmp_path))
    mgr = SnapshotManager(store=store)
    meta = mgr.create_snapshot(df, source="tamper", as_of="2026-12-25")
    assert len(mgr.get_snapshot("2026-12-25")) == 1  # 未篡改 → 正常读取

    # 篡改分块内容 → 回读必须报错
    import json
    chunk_file = tmp_path / f"{meta.chunk_ids[0]}.json"
    raw = json.loads(chunk_file.read_text(encoding="utf-8"))
    raw["payload"] = raw["payload"].replace("10.0", "99.0")
    chunk_file.write_text(json.dumps(raw), encoding="utf-8")

    mgr3 = SnapshotManager(store=FileSnapshotStore(str(tmp_path)))
    with pytest.raises(SnapshotChecksumError):
        mgr3.get_snapshot("2026-12-25")


# ---------------- 评分接线回归 ----------------

def _fake_history(codes, days=40):
    """合成多日历史：每票 40 个交易日，不同趋势（stock/close/volume 长表）"""
    idx = pd.bdate_range("2026-10-01", periods=days)
    frames = []
    for i, code in enumerate(codes):
        base = 10.0 * (1 + 0.5 * (i + 1))
        close = pd.Series(base, index=idx) * (1 + np.linspace(0, 0.05 * (i + 1), days))
        vol = pd.Series(np.linspace(1e6, 2e6, days) * (1 + i), index=idx)
        f = pd.DataFrame({"close": close, "volume": vol})
        f["stock"] = code
        frames.append(f)
    return pd.concat(frames)


def _candidates(codes):
    return pd.DataFrame([{
        "code": c, "name": f"票{c}", "score": 50.0 + i,
        "is_yizi": False, "seal_proxy": 0.995, "seal_tier": 1,
    } for i, c in enumerate(codes)])


def _make_snapshot_mgr():
    """构造含 3 只票的单日快照管理器（价格 4~15 元区间内）"""
    mgr = SnapshotManager()
    mgr.create_snapshot(_day_df([
        {"code": "sh600000", "close": 10.0, "amount": 5e8},
        {"code": "sh600036", "close": 12.5, "amount": 8e8},
        {"code": "sh601318", "close": 9.8, "amount": 3e8},
    ]), source="test", as_of="2026-12-25")
    return mgr


def test_scoring_wiring_produces_composite_score():
    """传 history_provider → 走真实 score_universe，产出 composite_score 并降序排序"""
    trigger = PickTrigger()
    trigger._snapshots = _make_snapshot_mgr()
    codes = ["sh600000", "sh600036", "sh601318"]

    selected, rejected, info = trigger.execute_pick(
        _candidates(codes), as_of="2026-12-25", save=False,
        history_provider=lambda cs: _fake_history(cs))

    assert info["score_source"] == "scoring.engine.score_universe"
    assert "composite_score" in selected.columns
    assert selected["composite_score"].notna().all()
    assert selected["composite_score"].is_monotonic_decreasing  # 高分在前
    assert info["selected_count"] + info["rejected_count"] == len(codes)


def test_scoring_fallback_without_history():
    """不传 history_provider → 回退 gain4.score，不崩溃、无 composite_score 列"""
    trigger = PickTrigger()
    trigger._snapshots = _make_snapshot_mgr()

    selected, rejected, info = trigger.execute_pick(
        _candidates(["sh600000", "sh600036"]), as_of="2026-12-25", save=False)

    assert info["score_source"] == "gain4.score"
    assert not selected.empty
    assert "composite_score" not in selected.columns
    assert "history_provider" in info["score_note"]


def test_scoring_fallback_on_provider_failure():
    """history_provider 抛异常 → 优雅回退 gain4.score（评分故障不阻断出票）"""
    trigger = PickTrigger()
    trigger._snapshots = _make_snapshot_mgr()

    def _boom(codes):
        raise RuntimeError("模拟云端不可用")

    selected, rejected, info = trigger.execute_pick(
        _candidates(["sh600000"]), as_of="2026-12-25", save=False,
        history_provider=_boom)

    assert info["score_source"] == "gain4.score"
    assert "history_provider 调用失败" in info["score_note"]
    assert len(selected) == 1  # 出票本身不受影响
