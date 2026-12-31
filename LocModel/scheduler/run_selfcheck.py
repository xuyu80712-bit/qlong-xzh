# -*- coding: utf-8 -*-
"""LocModel 盘前自检（09:00 由 Windows 任务计划调用）。

只读检查当日能否正常出票，全部结果写入 daily/selfcheck_{date}.md 与 logs/selfcheck_{date}.log。
检查项：
  1. 交易日历：今日是否交易日
  2. 数据源：Tushare token 可用 / 腾讯实时行情 / 东财涨停池 / 主系统主线快照与活跃股池
  3. 规则文件可读（config/rules.json 版本）
  4. 计划任务状态（LocModel 自己的 4 个任务）
  5. 待验证记录数（ledger pending）
  6. 昨日产出文件是否存在（picks/tail_picks）
输出 PASS/FAIL 每项一行；有 FAIL 时仍继续，不阻断后续出票（fail-closed 由引擎处理）。
"""
from __future__ import annotations

import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

from config import DAILY_DIR, LOG_DIR, rules as rules_mod  # noqa: E402

TODAY = datetime.now().strftime("%Y%m%d")
FAIL = 0
LINES = []


def _log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    LINES.append(line)


def check(name: str, fn) -> None:
    global FAIL
    try:
        r = fn()
        _log(f"PASS {name}{(' — ' + str(r)) if r is not None else ''}")
    except Exception as e:  # noqa: BLE001
        FAIL += 1
        _log(f"FAIL {name} — {type(e).__name__}: {e}")


def main() -> None:
    _log(f"=== LocModel 盘前自检 {TODAY} ===")

    # 1) 交易日历
    def _trade():
        from data import is_trade_day
        v = is_trade_day(TODAY)
        return f"is_trade_day={v}"
    check("交易日历", _trade)

    # 2) 数据源
    def _tushare():
        from data import ts_token
        t = ts_token()
        if not t:
            raise RuntimeError("未找到 TUSHARE_TOKEN")
        return f"token 已配置({t[:4]}…)"
    check("Tushare token", _tushare)

    def _tencent():
        from data.quotes import fetch_qt_quotes
        q = fetch_qt_quotes(["000001", "600000"])
        if not q:
            raise RuntimeError("腾讯实时行情返回空")
        return f"{len(q)} 只"
    check("腾讯实时行情", _tencent)

    def _ztpool():
        from data import fetch_em_zt_pool
        p = fetch_em_zt_pool(TODAY)
        return f"{len(p)} 只涨停（今日实时；盘前可能为空，正常）"
    check("东财涨停池", _ztpool)

    def _mainline():
        from data import load_mainline_snapshot
        s = load_mainline_snapshot()
        if not s:
            raise RuntimeError("主系统主线快照缺失")
        return f"date={s.get('date')} generated_at={s.get('generated_at')}"
    check("主系统主线快照", _mainline)

    def _pool():
        from engine.tail import _load_pool_codes
        p = _load_pool_codes()
        if not p:
            raise RuntimeError("主系统活跃股池缺失")
        return f"{len(p)} 只"
    check("主系统活跃股池", _pool)

    # 3) 规则
    def _rules():
        r = rules_mod.load_rules()
        return f"version={r.get('version')} top_n={r.get('top_n')}"
    check("规则文件", _rules)

    # 4) 计划任务状态（只查 LocModel 自己的）
    def _tasks():
        import subprocess
        names = ["QLong_Morning_Pick_927", "LocModel_Tail_Pick_1430",
                 "LocModel_SellVerify_1000", "LocModel_Evolve_1550", "LocModel_SelfCheck_0900"]
        out = {}
        for n in names:
            try:
                r = subprocess.run(["schtasks", "/query", "/tn", n, "/fo", "LIST"],
                                   capture_output=True, text=True, timeout=10)
                out[n] = "OK" if r.returncode == 0 else "MISSING"
            except Exception:
                out[n] = "ERR"
        bad = [k for k, v in out.items() if v != "OK"]
        if bad:
            raise RuntimeError(f"缺失任务: {bad}")
        return f"{len(out)} 个任务就绪"
    check("计划任务", _tasks)

    # 5) 待验证记录
    def _pending():
        from core import ledger
        n = len(ledger.pending_codes())
        return f"pending={n}"
    check("待验证记录", _pending)

    # 6) 昨日产出
    def _yesterday():
        from data import prev_trade_day
        pd = prev_trade_day(TODAY)
        m = LM / "picks" / f"{pd}_927.json"
        t = LM / "tail_picks" / f"{pd}_1430.json"
        return f"prev={pd} morning={m.exists()} tail={t.exists()}"
    check("昨日产出文件", _yesterday)

    _log(f"RESULT: {'ALL PASS' if FAIL == 0 else str(FAIL) + ' FAIL'}")
    DAILY_DIR.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)
    (LOG_DIR / f"selfcheck_{TODAY}.log").write_text("\n".join(LINES), encoding="utf-8")
    md = [f"# LocModel 盘前自检 {TODAY}", "", "```"] + LINES + ["```"]
    (DAILY_DIR / f"selfcheck_{TODAY}.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
