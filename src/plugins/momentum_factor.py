"""
动量因子插件：用 DSL 表达式在 pandas 数据上计算，默认 close / close.shift(window) - 1
只使用当天及以前的数据，不包含未来价格。
"""
from typing import Any, Dict, Optional

import pandas as pd

from src.core.dsl_parser import (
    DSLContext,
    NaturalLanguageDSLParser,
    ParsedExpression,
    evaluate,
    parse_dsl,
)
from src.core.plugin_manager import PluginBase

DEFAULT_EXPRESSION = "close / close.shift({window}) - 1"


class MomentumFactor(PluginBase):
    name = "momentum_factor"
    version = "1.0.0"

    def __init__(self, window: int = 20):
        if window < 1:
            raise ValueError("window 必须 ≥ 1")
        self.window = window

    @property
    def metadata(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "type": "factor",
            "dependencies": ["pandas"],
            "compute_method": "dsl_expression",
        }

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> list:
        return []

    def default_expression(self) -> str:
        return DEFAULT_EXPRESSION.format(window=self.window)

    def compute(
        self,
        data: pd.DataFrame,
        parameters: Optional[dict] = None,
        expression: Optional[str] = None,
        context: Optional[DSLContext] = None,
    ) -> pd.DataFrame:
        """返回只含一列 momentum 的 DataFrame，行与 data 对齐"""
        expr = expression or self.default_expression()
        series = evaluate(self.from_dsl(expr, context), data)
        return series.rename("momentum").to_frame()

    def from_dsl(self, dsl: str, context: Optional[DSLContext] = None) -> ParsedExpression:
        """解析 DSL；语法错误或含未知函数、未知变量时抛出 ValueError"""
        parsed = parse_dsl(dsl, context)
        if not parsed.is_valid:
            raise ValueError(f"表达式无效: {'；'.join(parsed.errors)}")
        return parsed

    def natural_language_to_dsl(self, description: str, context: Optional[DSLContext] = None) -> str:
        """把中文描述转成 DSL 表达式；无法识别时抛出 ValueError"""
        parsed = NaturalLanguageDSLParser().parse(description, context)
        if not parsed.is_valid:
            raise ValueError(f"无法识别的描述: {'；'.join(parsed.errors)}")
        return parsed.expression
