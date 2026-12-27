import logging

from src.utils.config import ConfigManager

logger = logging.getLogger(__name__)

_DEFAULT_MIN_PRICE = 4.0
_DEFAULT_MAX_PRICE = 15.0


class RiskControl:
    """风控约束：价格区间 / 结构分 / 资金流，阈值来自配置（单一口径）"""

    def __init__(self, config_path=None):
        """
        初始化风控约束。

        阈值优先级：
          1. config_path 指向的 JSON（支持 scoring.price_min 嵌套键，如 strategy.json）
          2. 扁平键 risk_min_price / risk_max_price
          3. 默认值 4.0 ~ 15.0
        """
        self.config = ConfigManager(config_path)

        self.min_price = self._resolve_price("scoring.price_min", "risk_min_price",
                                             _DEFAULT_MIN_PRICE)
        self.max_price = self._resolve_price("scoring.price_max", "risk_max_price",
                                             _DEFAULT_MAX_PRICE)

        # 防御：min > max 或非法值时回退默认
        if not (0 < self.min_price <= self.max_price):
            logger.warning("Invalid price range [%s, %s], fallback to [%s, %s]",
                           self.min_price, self.max_price,
                           _DEFAULT_MIN_PRICE, _DEFAULT_MAX_PRICE)
            self.min_price, self.max_price = _DEFAULT_MIN_PRICE, _DEFAULT_MAX_PRICE

        logger.info("RiskControl initialized: price range [%.2f, %.2f]",
                    self.min_price, self.max_price)

    def _resolve_price(self, nested_key, flat_key, default):
        """嵌套键优先（strategy.json 口径），其次扁平键，最后默认值"""
        value = self.config.get(nested_key)
        if value is None:
            value = self.config.get(flat_key)
        if value is None:
            return default
        try:
            return float(value)
        except (TypeError, ValueError):
            logger.warning("Config %s is not a number (%r), use default %s",
                           nested_key, value, default)
            return default

    def validate_stock(self, stock_data):
        """校验单只股票。返回 (bool, reason)。"""
        # 1. 价格区间约束
        price = stock_data.get("price")
        if price is None:
            return False, "Price is missing"
        try:
            price = float(price)
        except (TypeError, ValueError):
            return False, f"Price invalid: {price!r}"
        if not (self.min_price <= price <= self.max_price):
            return False, (f"Price {price} out of range "
                           f"[{self.min_price}, {self.max_price}]")

        # 2. 结构约束 (结构分 > 0)
        structure_score = stock_data.get("structure_score", 0) or 0
        if structure_score <= 0:
            return False, f"Structure score {structure_score} <= 0"

        # 3. 资金约束 (资金流入 > 0)
        money_flow = stock_data.get("money_flow", 0) or 0
        if money_flow <= 0:
            return False, f"Money flow {money_flow} <= 0"

        return True, "Pass"
