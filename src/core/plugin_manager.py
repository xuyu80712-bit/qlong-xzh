"""
插件管理器：注册、按模块名或文件路径加载、卸载、依赖检查
"""
import importlib
import importlib.util
import inspect
import logging
import pkgutil
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, List, Optional, Type

logger = logging.getLogger(__name__)


class PluginLoadError(RuntimeError):
    def __init__(self, plugin_path: str, error: str):
        super().__init__(f"加载插件失败 {plugin_path}: {error}")
        self.plugin_path = plugin_path
        self.error = error


class PluginBase(ABC):
    """插件基类：name、version 用类属性声明，initialize() 做准备工作"""

    name: str = ""
    version: str = "0.0.0"

    @abstractmethod
    def initialize(self) -> None:
        """插件初始化"""

    def shutdown(self) -> None:
        """插件关闭（可选）"""

    @abstractmethod
    def get_dependencies(self) -> List[str]:
        """依赖的其他插件名称"""


def _is_plugin_class(obj) -> bool:
    return inspect.isclass(obj) and issubclass(obj, PluginBase) and obj is not PluginBase


class PluginManager:
    def __init__(self):
        self.plugins: Dict[str, PluginBase] = {}

    def load_plugin(self, path: str, plugin_name: Optional[str] = None) -> Optional[PluginBase]:
        """
        加载插件。path 可以是模块名（如 "src.plugins.momentum_factor"）或 .py 文件路径。
        找不到插件类或初始化失败时抛出 PluginLoadError。
        """
        if not path:
            raise PluginLoadError("", "插件路径不能为空")

        if Path(path).suffix == ".py":
            file = Path(path)
            if not file.is_file():
                raise PluginLoadError(path, f"文件不存在: {file}")
            module_name = f"qlong_plugin_{file.stem}"
            spec = importlib.util.spec_from_file_location(module_name, str(file))
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception as e:
                raise PluginLoadError(path, f"{type(e).__name__}: {e}") from e
        else:
            try:
                module = importlib.import_module(path)
            except Exception as e:
                raise PluginLoadError(path, f"{type(e).__name__}: {e}") from e

        classes = [c for _, c in inspect.getmembers(module, _is_plugin_class)]
        if plugin_name:
            classes = [c for c in classes if c.__name__ == plugin_name]
        # 排除从别的模块 import 进来的基类或子类，只保留本文件定义的
        classes = [c for c in classes if c.__module__ == module.__name__]
        if len(classes) != 1:
            raise PluginLoadError(path, f"应当恰好找到一个插件类，实际 {len(classes)} 个: {[c.__name__ for c in classes]}")

        cls = classes[0]
        try:
            instance = cls()
            instance.initialize()
        except Exception as e:
            raise PluginLoadError(path, f"实例化或初始化 {cls.__name__} 失败: {type(e).__name__}: {e}") from e

        if instance.name in self.plugins:
            raise PluginLoadError(path, f"同名插件已加载: {instance.name}")
        self.plugins[instance.name] = instance
        logger.info("已加载插件 %s v%s", instance.name, instance.version)
        return instance

    def unload_plugin(self, name: str) -> PluginBase:
        """卸载插件；未加载时抛出 KeyError"""
        if name not in self.plugins:
            raise KeyError(f"插件未加载: {name}")
        plugin = self.plugins.pop(name)
        plugin.shutdown()
        logger.info("已卸载插件 %s", name)
        return plugin

    def get_plugin(self, name: str) -> Optional[PluginBase]:
        return self.plugins.get(name)

    def get_all_plugins(self) -> List[PluginBase]:
        return list(self.plugins.values())

    def check_dependencies(self, name: str) -> bool:
        plugin = self.plugins.get(name)
        if plugin is None:
            raise KeyError(f"插件未加载: {name}")
        missing = [d for d in plugin.get_dependencies() if d not in self.plugins]
        if missing:
            logger.warning("插件 %s 缺少依赖: %s", name, missing)
        return not missing

    def load_package(self, package: str) -> Dict[str, str]:
        """导入包内全部模块，返回 {插件名: 模块名}；单个模块加载失败不会中断"""
        found = {}
        pkg = importlib.import_module(package)
        for info in pkgutil.iter_modules(pkg.__path__):
            module_name = f"{package}.{info.name}"
            try:
                module = importlib.import_module(module_name)
            except Exception as e:
                logger.error("导入插件模块失败 %s: %s", module_name, e)
                continue
            for _, cls in inspect.getmembers(module, _is_plugin_class):
                if cls.__module__ == module_name and cls.name not in self.plugins:
                    try:
                        instance = cls()
                        instance.initialize()
                    except Exception as e:
                        logger.error("初始化插件失败 %s.%s：%s", module_name, cls.__name__, e)
                        continue
                    self.plugins[instance.name] = instance
                    found[instance.name] = module_name
        return found


def discover_plugins(manager: Optional[PluginManager] = None, package: str = "src.plugins") -> PluginManager:
    """加载 src.plugins 下的全部插件"""
    manager = manager or PluginManager()
    manager.load_package(package)
    return manager
