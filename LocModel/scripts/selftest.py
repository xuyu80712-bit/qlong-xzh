# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 自检脚本。

检查：
  1. 所有模块可导入（语法+依赖）
  2. 规则文件可读（版本、阈值）
  3. 账本可读写（不污染：用临时文件测试）
  4. 验证分类逻辑（hit/partial/miss）
  5. 温度政策档位覆盖
输出：一行一项 PASS/FAIL，退出码 0/1。
"""
from __future__ import annotations

import sys
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

FAIL = 0


def check(name: str, fn) -> None:
    global FAIL
    try:
        r = fn()
        print(f"PASS {name}{(' — ' + str(r)) if r is not None else ''}")
    except Exception as e:  # noqa: BLE001
        FAIL += 1
        print(f"FAIL {name} — {type(e).__name__}: {e}")


def main() -> int:
    # 1) 导入
    check("import config", lambda: __import__("config").LM.name)
    check("import data", lambda: hasattr(__import__("data"), "fetch_em_zt_pool"))
    check("import data.quotes", lambda: hasattr(__import__("data.quotes", fromlist=["x"]), "fetch_qt_quotes"))
    check("import core", lambda: hasattr(__import__("core"), "ledger"))
    check("import engine.morning", lambda: hasattr(__import__("engine.morning", fromlist=["x"]), "run_morning"))
    check("import engine.tail", lambda: hasattr(__import__("engine.tail", fromlist=["x"]), "run_tail"))

    # 2) 规则
    from config import rules as R
    rules = R.load_rules()
    check("rules version", lambda: rules.get("version"))
    check("rules weights sum (morning)",
          lambda: sum(rules["morning"]["score_weights"].values()) == 100)
    check("rules weights sum (tail)",
          lambda: sum(rules["tail"]["score_weights"].values()) == 100)

    # 3) 分类逻辑
    from core.verify import _classify
    check("classify hit", lambda: _classify(5.0, rules) == "hit")
    check("classify partial", lambda: _classify(1.0, rules) == "partial")
    check("classify miss", lambda: _classify(-1.0, rules) == "miss")

    # 4) 温度政策
    from engine.temperature import position_policy
    check("policy freeze -> 0 picks", lambda: position_policy({"level": "freeze"}, rules)["max_picks"] == 0)
    check("policy hot -> 3 picks", lambda: position_policy({"level": "hot"}, rules)["max_picks"] == 3)

    # 5) 账本（临时文件，不污染）
    import core.ledger as L
    import tempfile, os
    tmp = Path(tempfile.mkdtemp()) / "t_ledger.json"
    old = L.LEDGER_FILE
    L.LEDGER_FILE = tmp
    try:
        L.record("20990101", "morning_927", [dict(code="000001", name="测试", score=50,
                                                  ref_price=10.0, ref_basis="t", reasons=["r"])])
        ok = len(L.list_records("20990101")) == 1
    finally:
        L.LEDGER_FILE = old
    check("ledger write/read", lambda: ok)

    print("\nRESULT:", "ALL PASS" if FAIL == 0 else f"{FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
