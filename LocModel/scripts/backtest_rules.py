# -*- coding: utf-8 -*-
"""LocModel 规则校准回测（本地历史数据，输出命中率报告）。

对 2026-12-29、2026-12-30 两个已收盘交易日：
  早盘模拟：base=前一日涨停池 → trade 日开盘价当 9:27 竞价价 → 打分 Top3 → 当日收盘/最高
  尾盘模拟：trade 日收盘数据 → tail 打分 Top3 → 次日（若有）开盘/收盘
输出：output 到 LocModel/verify/backtest_YYYYMMDD.md，不写主线/不改规则。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
for p in (str(ROOT), str(LM)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pandas as pd

from config import rules as rules_mod
from core import scoring
from core.data_tushare import fetch_daily_cached, fetch_limit_cached
from data import prev_trade_day


def _snap_at(date8: str) -> dict:
    fp = ROOT / "var" / "hot_mainline" / f"hot_mainline_{date8}.json"
    if not fp.exists():
        return {}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {"date": d.get("date") or "", "generated_at": d.get("generated_at") or "",
            "mainline_count": d.get("mainline_count"),
            "stock_mainline": d.get("stock_mainline") or {}}


def _streaks(base: str, days: int = 4) -> dict:
    dates = [base]
    for _ in range(days - 1):
        try:
            dates.append(prev_trade_day(dates[-1]))
        except Exception:
            break
    dates = sorted(dates)
    lim = {d: fetch_limit_cached(d) for d in dates}
    daily = {d: fetch_daily_cached(d) for d in dates}
    daily = {d: df.set_index("ts_code") if not df.empty else df for d, df in daily.items()}
    out = {}
    all_ts = list(daily[dates[-1]].index) if not daily[dates[-1]].empty else []
    for ts in all_ts:
        code = str(ts)[:6]
        n = 0
        for d in dates:
            ul = lim[d].get(code)
            df = daily[d]
            if ul and not df.empty and ts in df.index:
                r = df.loc[ts]
                r = r.iloc[0] if hasattr(r, "iloc") and getattr(r, "ndim", 1) == 2 else r
                if abs(float(r["close"]) - ul) < 0.005:
                    n += 1
                    continue
            n = 0
        out[str(ts)] = n
    return out


def backtest_morning(base: str, trade: str) -> list[dict]:
    rules = rules_mod.load_rules()
    snap = _snap_at(base)
    prev = fetch_daily_cached(base).set_index("ts_code")
    limit = fetch_limit_cached(base)
    today = fetch_daily_cached(trade).set_index("ts_code")
    st_map = _streaks(base)
    scored = []
    for ts, row in prev.iterrows():
        code = str(ts)[:6]
        ul = limit.get(code)
        if not ul or abs(float(row["close"]) - ul) > 0.005:
            continue
        if code[:3] not in ("600", "601", "603", "605", "000", "001", "002", "003"):
            continue
        st = st_map.get(str(ts), 0)
        if not (1 <= st <= 2):
            continue
        close = float(row["close"])
        if not (4.0 <= close <= 15.0):
            continue
        if str(ts) not in today.index:
            continue
        tr = today.loc[ts]
        tr = tr.iloc[0] if getattr(tr, "ndim", 1) == 2 else tr
        open_p = float(tr["open"])
        if open_p <= 0:
            continue
        gap = (open_p / close - 1) * 100
        cand = {"code": code, "name": "", "streak": st, "price": open_p, "prev_close": close,
                "open": open_p, "gap_pct": gap, "amount": float(tr["amount"]) * 1000,
                "turnover": 5.0, "float_mv": 0.0, "industry": "", "lhb_net": None}
        res = scoring.score_morning(cand, rules, snap)
        scored.append({"code": code, "ts_code": str(ts), "streak": st, "gap": round(gap, 2),
                       "open": open_p, "score": res["score"],
                       "ret_close": round((float(tr["close"]) / open_p - 1) * 100, 2),
                       "ret_high": round((float(tr["high"]) / open_p - 1) * 100, 2),
                       "reasons": res["reasons"][:2]})
    scored.sort(key=lambda x: -x["score"])
    return scored


def backtest_tail(trade: str, next_day: str | None = None) -> list[dict]:
    """尾盘：trade 日收盘数据 + 活跃股池（主系统 pool_{trade}）→ 打分，验证 next_day。"""
    rules = rules_mod.load_rules()
    snap = _snap_at(trade)
    pool_fp = ROOT / "var" / "active_stock_pool" / f"pool_{trade}.json"
    codes = []
    if pool_fp.exists():
        try:
            d = json.loads(pool_fp.read_text(encoding="utf-8"))
            codes = [str(c)[:6] for c in (d.get("codes") or [])]
        except Exception:
            codes = []
    today = fetch_daily_cached(trade).set_index("ts_code")
    # 近 30 日窗口
    from core.data_tushare import build_window
    win = build_window(trade, 30)
    win["ts_code6"] = win["ts_code"].astype(str).str[:6]
    win["trade_date"] = win["trade_date"].astype(str)
    kmap = {c: g.sort_values("trade_date") for c, g in win.groupby("ts_code6")}
    nxt = fetch_daily_cached(next_day).set_index("ts_code") if next_day else None
    scored = []
    for code in codes:
        ts = code + (".SH" if code.startswith("6") else ".SZ")
        if ts not in today.index:
            continue
        tr = today.loc[ts]
        tr = tr.iloc[0] if getattr(tr, "ndim", 1) == 2 else tr
        k = kmap.get(code)
        if k is None or len(k) < 5:
            continue
        closes = k["close"].astype(float).tolist()
        ma = {f"ma{n}": round(sum(closes[-n:]) / n, 2) for n in (5, 10, 20) if len(closes) >= n}
        zt = int((k["pct_chg"].astype(float) >= 9.5).sum())
        cand = {"code": code, "name": "", "price": float(tr["close"]),
                "pct": float(tr["pct_chg"]), "turnover": 6.0, "amount": float(tr["amount"]) * 1000,
                "ma5": ma.get("ma5", 0), "ma10": ma.get("ma10", 0), "ma20": ma.get("ma20", 0),
                "zt_recent_days": zt, "streak": 0}
        res = scoring.score_tail(cand, rules, snap)
        nret = None
        if nxt is not None and ts in nxt.index:
            nr = nxt.loc[ts]
            nr = nr.iloc[0] if getattr(nr, "ndim", 1) == 2 else nr
            nret = round((float(nr["close"]) / float(tr["close"]) - 1) * 100, 2)
        scored.append({"code": code, "score": res["score"], "pct": float(tr["pct_chg"]),
                       "ret_next": nret})
    scored.sort(key=lambda x: -x["score"])
    return scored


def _agg(rows: list[dict], key: str) -> str:
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not vals:
        return "n/a"
    wins = sum(1 for x in vals if x > 0)
    return f"n={len(vals)} 胜率{wins}/{len(vals)}={wins / len(vals):.0%} 均值{sum(vals) / len(vals):+.2f}%"


if __name__ == "__main__":
    lines = ["# LocModel 规则校准回测（历史数据）", ""]
    for base, trade in [("20261229", "20261230"), ("20261228", "20261229")]:
        try:
            rows = backtest_morning(base, trade)
            lines.append(f"## 早盘 base={base} → trade={trade}：候选 {len(rows)} 只")
            top = rows[:3]
            for r in top:
                lines.append(f"- {r['code']} 评分{r['score']} gap{r['gap']:+.2f}% 开→收 {r['ret_close']:+.2f}% 最高{r['ret_high']:+.2f}%")
            lines.append(f"- TOP3 收盘绩效：{_agg(top, 'ret_close')}；最高绩效：{_agg(top, 'ret_high')}")
            allp = rows
            lines.append(f"- 全部候选：{_agg(allp, 'ret_close')}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"早盘 {base} 失败: {e}")
    for trade, nxt in [("20261229", "20261230"), ("20261230", None)]:
        rows = backtest_tail(trade, nxt)
        lines.append(f"## 尾盘 trade={trade}：合格 {len(rows)} 只")
        top = rows[:3]
        for r in top:
            lines.append(f"- {r['code']} 评分{r['score']} 当日{r['pct']:+.2f}% 次日{r['ret_next']}")
        if nxt:
            lines.append(f"- TOP3 次日绩效：{_agg(top, 'ret_next')}")
    out = LM / "verify" / "backtest_20261231.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
