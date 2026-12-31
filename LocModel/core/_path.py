# -*- coding: utf-8 -*-
"""写入导入路径（脚本入口用）：LocModel 根 + 主系统根。"""
import sys
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for _p in (str(ROOT), str(LM)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
