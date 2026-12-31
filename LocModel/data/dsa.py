# -*- coding: utf-8 -*-
"""LocModel 辅助工具：Daily Stock Analysis（DSA）—— 只作为本地数据/信号的只读补充。

DSA 位置：G:/Daily Stock Analysis/Daily Stock Analysis.exe（Electron 应用）
本地数据：G:/Daily Stock Analysis/data/stock_analysis.db（SQLite，WAL）

可用内容（实测 2026-12-31）：
  - stock_daily：少数关注股（002491/000555/002295/002733）的日线，含 ma5/ma10/ma20/volume_ratio
  - analysis_history：个股/大盘复盘报告（含情绪分、操作建议、趋势预测、raw_result）
  - decision_signals：结构化决策信号（action/confidence/score/entry/stop/target）

使用原则：
  1. **只读**（sqlite mode=ro），不写 DSA 数据库，不改 DSA 配置。
  2. **不比对**（用户 2026-12-31 决定）：DSA 信号仅作为本系统候选的一个“外部观点”特征，
     不读主系统选股结果，不做与主系统的胜负对照。
  3. **降权使用**：DSA 数据是 fallback/partial（数据质量不完整，且 SCHEDULE_ENABLED=false
     不保证每日更新），只作辅助加分/风险提示，不单独作为选股依据。
  4. 文件不存在或表为空时静默返回空，不阻断本系统出票。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

DSA_DIR = Path(r"G:\Daily Stock Analysis")
DSA_DB = DSA_DIR / "data" / "stock_analysis.db"


def _conn() -> Optional[sqlite3.Connection]:
    if not DSA_DB.exists():
        return None
    try:
        return sqlite3.connect(f"file:{DSA_DB}?mode=ro", uri=True, timeout=3)
    except Exception:
        return None


def latest_signal(code: str) -> Optional[dict]:
    """DSA 对某只股票的最新分析信号（analysis_history 的 full 报告）。"""
    con = _conn()
    if con is None:
        return None
    try:
        cur = con.cursor()
        row = cur.execute(
            "select code, name, report_type, sentiment_score, operation_advice, trend_prediction, "
            "analysis_summary, raw_result, created_at from analysis_history "
            "where code=? and report_type='full' order by created_at desc limit 1",
            (code,),
        ).fetchone()
        if not row:
            return None
        out = {
            "code": row[0], "name": row[1], "sentiment_score": row[3],
            "operation_advice": row[4], "trend_prediction": row[5],
            "analysis_summary": (row[6] or "")[:200],
            "created_at": row[8],
        }
        try:
            raw = json.loads(row[7] or "{}")
            d = raw.get("dashboard") or {}
            out["core_conclusion"] = ((d.get("core_conclusion") or {}).get("one_sentence") or "")[:160]
            out["one_sentence"] = out["core_conclusion"]
        except Exception:
            pass
        return out
    except Exception:
        return None
    finally:
        con.close()


def latest_decision_signal(code: str) -> Optional[dict]:
    """DSA decision_signals 的最新一条（结构化观点）。"""
    con = _conn()
    if con is None:
        return None
    try:
        cur = con.cursor()
        row = cur.execute(
            "select stock_code, stock_name, action, action_label, confidence, score, horizon, "
            "entry_low, entry_high, stop_loss, target_price, reason, created_at "
            "from decision_signals where stock_code=? order by created_at desc limit 1",
            (code,),
        ).fetchone()
        if not row:
            return None
        return {"code": row[0], "name": row[1], "action": row[2], "action_label": row[3],
                "confidence": row[4], "score": row[5], "horizon": row[6], "entry_low": row[7],
                "entry_high": row[8], "stop_loss": row[9], "target_price": row[10],
                "reason": (row[11] or "")[:200], "created_at": row[12]}
    except Exception:
        return None
    finally:
        con.close()


def daily_bars(code: str, limit: int = 30) -> List[dict]:
    """DSA 本地 stock_daily 的日线（只有少数股票的覆盖）。"""
    con = _conn()
    if con is None:
        return []
    try:
        cur = con.cursor()
        rows = cur.execute(
            "select date, open, high, low, close, volume, amount, pct_chg, ma5, ma10, ma20, volume_ratio "
            "from stock_daily where code=? order by date desc limit ?",
            (code, limit),
        ).fetchall()
        return [dict(zip(("date", "open", "high", "low", "close", "volume", "amount", "pct_chg",
                           "ma5", "ma10", "ma20", "volume_ratio"), r)) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def stats() -> Dict[str, Any]:
    """DSA 本地数据的概况（供自检/文档用）。"""
    con = _conn()
    if con is None:
        return {"available": False}
    try:
        cur = con.cursor()
        n_daily = cur.execute("select count(*) from stock_daily").fetchone()[0]
        n_hist = cur.execute("select count(*) from analysis_history").fetchone()[0]
        n_sig = cur.execute("select count(*) from decision_signals").fetchone()[0]
        max_date = cur.execute("select max(date) from stock_daily").fetchone()[0]
        return {"available": True, "stock_daily": n_daily, "analysis_history": n_hist,
                "decision_signals": n_sig, "last_data_date": max_date}
    except Exception:
        return {"available": False}
    finally:
        con.close()
