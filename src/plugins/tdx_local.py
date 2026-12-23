"""通达信数据源插件

封装 TDXClient（通达信 MCP 数据服务），向系统提供：
- get_kline：历史 K 线（供回测/评分使用）
- get_quotes：实时行情快照（含十档盘口、财务指标）
- f10：F10 深度资料

API Key 从 .env 的 TDX_API_KEY 读取（已 gitignore），构造时也可显式传入。
"""
from typing import Any, Dict, List, Optional

import pandas as pd

from src.core.plugin_manager import PluginBase
from src.data.tdx_client import TDXClient


class TDXLocalDataSource(PluginBase):
    name = "tdx_local"
    version = "0.2.0"

    def __init__(self, api_key: Optional[str] = None, client: Optional[TDXClient] = None):
        self.client = client or TDXClient(api_key)

    @property
    def metadata(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "type": "data_source",
            "capabilities": ["kline", "quotes", "f10"],
            "connected": self.client.configured,
        }

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> List[str]:
        return []

    def get_kline(self, code: str, setcode: str = "1", period: str = "4",
                  want_num: int = 250, adjust: str = "1") -> pd.DataFrame:
        """历史 K 线 → DataFrame（DatetimeIndex，open/high/low/close/volume/amount）"""
        return self.client.kline(code, setcode=setcode, period=period, want_num=want_num, adjust=adjust)

    def get_quotes(self, code: str, setcode: str = "1") -> dict:
        """实时行情快照（含十档盘口 BspInfo、财务 CwInfo）"""
        return self.client.quotes(code, setcode=setcode)

    def f10(self, entry: str, code: str, **kwargs) -> dict:
        """F10 深度资料"""
        return self.client.f10(entry, code, **kwargs)
