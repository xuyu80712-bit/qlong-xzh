"""
TDX 本地数据源插件（占位）

本阶段尚未接入通达信本地数据：取数方法一律抛出 NotImplementedError，
不返回示例数据或写死的数值。
"""
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from src.core.plugin_manager import PluginBase

NOT_CONNECTED = "TDX 数据源尚未接入"


class TDXLocalDataSource(PluginBase):
    name = "tdx_local"
    version = "0.1.0"

    def __init__(self, tdx_path: Optional[str] = None):
        self.tdx_path = Path(tdx_path) if tdx_path else None

    @property
    def metadata(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "type": "data_source",
            "capabilities": [],
            "connected": False,
        }

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> List[str]:
        return []

    def load_snapshot(self, as_of: str, market: str = "A", codes: Optional[List[str]] = None) -> pd.DataFrame:
        raise NotImplementedError(NOT_CONNECTED)

    def get_snapshot_info(self, as_of: str, market: str = "A") -> Dict[str, Any]:
        raise NotImplementedError(NOT_CONNECTED)
