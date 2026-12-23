"""QLONG-XZH 股票量化研究系统

子模块在首次访问时才导入（见 __getattr__），import src 本身不加载任何子模块、不创建全局单例。
"""
from typing import Any

_EXPORTS = {
    "EventBus": "src.core.event_bus",
    "EventType": "src.core.event_bus",
    "Event": "src.core.event_bus",
    "EventBusError": "src.core.event_bus",
    "PluginManager": "src.core.plugin_manager",
    "PluginBase": "src.core.plugin_manager",
    "PluginLoadError": "src.core.plugin_manager",
    "discover_plugins": "src.core.plugin_manager",
    "DSLParser": "src.core.dsl_parser",
    "DSLContext": "src.core.dsl_parser",
    "ParsedExpression": "src.core.dsl_parser",
    "evaluate": "src.core.dsl_parser",
    "SnapshotManager": "src.core.snapshot_mgr",
    "InMemorySnapshotStore": "src.core.snapshot_mgr",
    "FileSnapshotStore": "src.core.snapshot_mgr",
    "RollingBacktestEngine": "src.backtest.rolling",
    "RollingBacktestParams": "src.backtest.rolling",
    "ScoringEngine": "src.scoring.engine",
    "SignalMonitorService": "src.services.signalMonitorService",
    "TDXClient": "src.data.tdx_client",
    "TDXPoolDataSource": "src.data.pool",
    "TSPLocalDataSource": "src.data.tsp_local",
    "score_pool": "src.data.pool",
    "backtest_pool": "src.data.pool",
    "score_board": "src.data.pool",
    "backtest_board": "src.data.pool",
    "run_analysis": "src.services.pipeline",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module 'src' has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(_EXPORTS[name]), name)
    globals()[name] = value
    return value
