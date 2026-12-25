"""兼容入口：竞价双方案选股模块已迁入 `src.strategy.auction_picks`（五层架构重排）。

保留 `src.data.auction_picks` 名称，使既有自动化提示词里的
`python -m src.data.auction_picks --mode track|evaluate` 与旧调用方仍可工作。
仅做转发，不复制任何打分 / 取数逻辑。
"""

from src.strategy import auction_picks as _impl
from src.strategy.auction_picks import *  # noqa: F401,F403

__all__ = getattr(_impl, "__all__", [x for x in dir(_impl) if not x.startswith("_")])

if __name__ == "__main__":
    _impl.main()
