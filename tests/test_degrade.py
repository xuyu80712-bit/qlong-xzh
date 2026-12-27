"""数据源降级判定单一入口的单测。"""
from src.data.degrade import QUOTA_MARKERS, is_quota_error


def test_is_quota_error_recognises_real_markers():
    assert is_quota_error(RuntimeError("MCP error -32603: Your usage quota has been reached"))
    assert is_quota_error(RuntimeError("connection timeout"))
    assert is_quota_error(RuntimeError("请求超时 / 配额耗尽"))
    assert is_quota_error(RuntimeError("401 Unauthorized"))


def test_is_quota_error_rejects_unrelated_errors():
    assert not is_quota_error(ValueError("日期参数不合法"))
    assert not is_quota_error(RuntimeError("上游返回空数据"))
    assert not is_quota_error(KeyError("code"))


def test_merged_markers_superset_of_legacy_pool_markers():
    # 真实配额/通道故障关键字必须仍被识别
    for legacy in ("quota", "401", "mcp error"):
        assert is_quota_error(RuntimeError(f"x {legacy}"))
    # "没有取到"（合法无数据）不应再被当作配额耗尽，避免误降级掩盖真实错误
    assert not is_quota_error(RuntimeError("没有取到 600000 的行情数据"))
