# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 全局配置与路径。"""
from pathlib import Path

LM = Path(__file__).resolve().parent.parent          # G:\qlong-xzh\LocModel
ROOT = LM.parent                                     # G:\qlong-xzh

CONFIG_DIR = LM / "config"
PICKS_DIR = LM / "picks"
TAIL_DIR = LM / "tail_picks"
POOL_DIR = LM / "pool"
DATA_DIR = LM / "data"
LEDGER_DIR = LM / "ledger"
DAILY_DIR = LM / "daily"
LOG_DIR = LM / "logs"
VERIFY_DIR = LM / "verify"
SUGGEST_DIR = LM / "suggestions"
for _d in (PICKS_DIR, TAIL_DIR, POOL_DIR, DATA_DIR, LEDGER_DIR, DAILY_DIR, LOG_DIR, VERIFY_DIR, SUGGEST_DIR):
    _d.mkdir(parents=True, exist_ok=True)

CACHE_DIR = DATA_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 主系统资源（只读）
VAR = ROOT / "var"
MAINLINE_LATEST = VAR / "hot_mainline" / "latest.json"
MAINLINE_DIR = VAR / "hot_mainline"
FACTOR_RAW = VAR / "factor_cache" / "raw"
TRADING_CALENDAR = VAR / "trading_calendar.json"
MAIN_SYSTEM_PICKS = VAR / "pick_archive"
MAIN_SYSTEM_POOL = VAR / "active_stock_pool"
MAIN_SYSTEM_TAIL = VAR / "endday_flow"
SETTINGS = VAR / "settings.json"
MAIN_API = "http://127.0.0.1:8002"
ENV_DSA = Path(r"G:\Daily Stock Analysis\.env")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocModel/1.0"


def load_env_value(key: str, env_name: str | None = None) -> str:
    """按 环境变量 -> var/settings.json -> DSA .env 的顺序读取一个配置值。"""
    import json
    import os
    env_name = env_name or key
    v = os.environ.get(env_name, "").strip()
    if v:
        return v
    try:
        if SETTINGS.exists():
            data = json.loads(SETTINGS.read_text(encoding="utf-8"))
            v = str(data.get(key, "") or "").strip()
            if v:
                return v
    except Exception:
        pass
    try:
        if ENV_DSA.exists():
            for line in ENV_DSA.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""
