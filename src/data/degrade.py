"""数据源降级判定：单一入口。

通达信配额耗尽 / 通道故障时，选股、行情、日线统一降级到东方财富妙想。
判定口径收敛到本模块，pool / screening_fallback / tdx_client 都引用这里，
避免各维护一份 marker 导致触发行为漂移。
"""
from typing import Any

# 命中即视为可降级的配额 / 通道故障（对 str(exc) 做小写子串匹配）
QUOTA_MARKERS = (
    "quota", "usage limit", "usage quota", "mcp error", "401", "429",
    "timeout", "timed out", "没有取到", "配额", "额度", "连接", "connection",
)


def is_quota_error(exc: BaseException) -> bool:
    """是否属于可降级的上游配额 / 通道故障（纯函数）。"""
    text = str(exc).lower()
    return any(marker in text for marker in QUOTA_MARKERS)
