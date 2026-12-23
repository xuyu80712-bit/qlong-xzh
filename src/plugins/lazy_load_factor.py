"""
惰性因子：注册时给出计算函数，第一次调用时才计算并缓存

计算函数可以是普通函数 compute(data, context) -> float，也可以是 async 函数。
注册时不提供计算函数会抛出 ValueError；计算失败抛出 FactorComputationError，不返回 0 或 None。
"""
import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from src.core.plugin_manager import PluginBase

logger = logging.getLogger(__name__)


class FactorComputationError(RuntimeError):
    pass


@dataclass
class LazyFactor:
    name: str
    compute_func: Callable
    description: str = ""
    is_loaded: bool = False
    value: Optional[float] = None
    errors: List[str] = field(default_factory=list)


def _cache_key(name: str, data: pd.DataFrame, context: Any) -> str:
    if not isinstance(data, pd.DataFrame):
        raise ValueError("data 必须是 DataFrame")
    hashed = pd.util.hash_pandas_object(data, index=True).to_numpy().tobytes()
    digest = hashlib.md5(hashed + repr((list(data.columns), context)).encode("utf-8")).hexdigest()
    return f"{name}|{digest}"


class LazyLoadFactorPlugin(PluginBase):
    name = "lazy_load_factor"
    version = "1.0.0"

    def __init__(self):
        self._factors: Dict[str, LazyFactor] = {}
        self._compute_cache: Dict[str, float] = {}

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> List[str]:
        return []

    def register_factor(self, name: str, description: str = "", compute_func: Optional[Callable] = None) -> LazyFactor:
        if not callable(compute_func):
            raise ValueError(f"注册因子 {name!r} 必须提供可调用的 compute_func")
        factor = LazyFactor(name=name, description=description, compute_func=compute_func)
        self._factors[name] = factor
        return factor

    def list_factors(self) -> List[str]:
        return list(self._factors)

    async def compute_lazy_factor(self, name: str, data: pd.DataFrame, context: Any = None) -> float:
        if name not in self._factors:
            raise KeyError(f"未注册的因子: {name}")
        key = _cache_key(name, data, context)
        if key in self._compute_cache:
            return self._compute_cache[key]
        factor = self._factors[name]
        try:
            value = factor.compute_func(data, context)
            if asyncio.iscoroutine(value):
                value = await value
            value = float(value)
        except Exception as e:
            factor.errors.append(f"{type(e).__name__}: {e}")
            raise FactorComputationError(f"计算因子 {name} 失败: {type(e).__name__}: {e}") from e
        if not np.isfinite(value):
            raise FactorComputationError(f"因子 {name} 的计算结果不是有限数值: {value}")
        self._compute_cache[key] = value
        factor.is_loaded, factor.value, factor.errors = True, value, []
        return value

    def get_factor_value(self, name: str) -> Optional[float]:
        factor = self._factors.get(name)
        return factor.value if factor and factor.is_loaded else None

    def clear_cache(self) -> None:
        self._compute_cache.clear()
        for factor in self._factors.values():
            factor.is_loaded, factor.value, factor.errors = False, None, []
