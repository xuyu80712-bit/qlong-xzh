import json
import os
import logging

logger = logging.getLogger(__name__)


class ConfigManager:
    """配置管理：默认值 + JSON 覆盖（扁平键与嵌套点键）+ 轻量热更新（mtime 检测）"""

    def __init__(self, config_path):
        self.config_path = config_path
        self._mtime = None
        self.settings = self._load_defaults()
        self.load_config()

    def _load_defaults(self):
        return {
            "risk_min_price": 4.0,
            "risk_max_price": 15.0,
            "trigger_morning": "09:27",
            "trigger_afternoon_start": "14:30",
            "trigger_afternoon_end": "14:57",
        }

    def load_config(self):
        """读取 JSON 配置并覆盖默认值；文件被修改后自动重载（热更新）"""
        if not (self.config_path and os.path.exists(self.config_path)):
            return self.settings
        try:
            mtime = os.path.getmtime(self.config_path)
            if mtime == self._mtime:
                return self.settings  # 文件未变，跳过重复解析
            with open(self.config_path, "r", encoding="utf-8") as f:
                user_config = json.load(f)
            self._merge(self.settings, user_config)
            self._mtime = mtime
            logger.info("Configuration loaded/updated from %s", self.config_path)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Config load failed (%s), keeping previous settings: %s",
                           self.config_path, e)
        return self.settings

    @staticmethod
    def _merge(base: dict, override: dict):
        """递归合并：嵌套 dict 深合并，其余值直接覆盖（不破坏未配置的嵌套键）"""
        for k, v in override.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                ConfigManager._merge(base[k], v)
            else:
                base[k] = v

    def get(self, key, default=None):
        """支持点分嵌套键：config.get('scoring.price_min')；自动触发热更新检查"""
        self.load_config()  # mtime 未变时开销仅一次 stat 调用
        node = self.settings
        for part in key.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return self.settings.get(key, default)
        return node
