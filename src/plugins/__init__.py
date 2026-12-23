"""插件注册中心"""
from typing import Optional

from src.core.plugin_manager import PluginManager, PluginBase, discover_plugins

__all__ = ["PluginManager", "PluginBase", "discover_plugins", "get_plugin"]


def get_plugin(name: str, package: str = "src.plugins") -> Optional[PluginBase]:
    """按名称取已加载的插件（会先加载 package 下的全部插件）"""
    return discover_plugins(PluginManager(), package).get_plugin(name)
