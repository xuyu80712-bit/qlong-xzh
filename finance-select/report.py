"""独立选股系统 · 输出、归档与验证

- 每日 09:27 / 14:30 各输出 3 只（弱势时自动减到 1 只）
- 每只票写清选股理由
- 次日自动验证：买价基准 / 收盘涨跌 / 是否触及 +4% / 是否触发止损
- 滚动统计：出票数、胜率、平均收益、分时点、分强弱档
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from core import (CACHE_DIR, DATA_DIR, DISCLAIMER, PICKS_DIR, PROJECT_ROOT,
                  REPORT_DIR, compact_day, eod_breadth, is_trading_day,
                  load_config, load_history, next_trading_day, prev_trading_day)
from rules import pick_0927, pick_1430
from sellprice import load_prices

LEDGER_PATH = DATA_DIR / "ledger.json"
TZ = "Asia/Shanghai"


# --------------------------------------------------------------------------
# 归档
# --------------------------------------------------------------------------
def archive_path(day: str, mode: str) -> Path:
    return PICKS_DIR / f"{day}_{mode}.json"


def save_pick(result: Dict[str, Any]) -> Path:
    path = archive_path(result["day"], result["mode"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    tmp.replace(path)
    return path


def load_pick(day: str, mode: str) -> Optional[Dict[str, Any]]:
    p = archive_path(day, mode)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------
def render_report(result: Dict[str, Any]) -> str:
    mode = result["mode"]
    day = result["day"]
    title = "09:27 竞价选股" if mode == "0927" else "14:30 尾盘选股"
    lines = [f"# {title} · {day}", ""]

    if not result.get("ok"):
        lines += [f"> ⚠️ 未出票：{result.get('reason', '未知原因')}", "", DISCLAIMER]
        return "\n".join(lines)

    reg = result["regime"]
    breadth = result.get("breadth")
    lines.append(f"> 生成 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}｜"
                 f"规则 {result['label']}｜买入基准：{result['buy_price_field']}")
    lines.append(f"> 市场档位：**{reg['level']}**（{reg.get('note', '') or '按宽度分档'}）"
                 f"｜出手上限 {result['max_picks']} 只｜合格候选 {result['candidate_count']} 只")
    if breadth is not None:
        lines.append(f"> 竞价广度 {breadth:.2%}（{result.get('breadth_note', '')}）")
    lines.append("")

    picks = result["picks"]
    if not picks:
        lines += [f"**今日 {reg['level']}，按闸门不出票。**", ""]
        lines.append("不出票也是一种决策：弱市里这两套规则的实测期望为负。")
        lines.append("")
        lines.append(DISCLAIMER)
        return "\n".join(lines)

    lines.append("| # | 代码 | 名称 | 行业 | 得分 | 买入价 | 核心数据 |")
    lines.append("|---|---|---|---|---|---|---|")
    for i, p in enumerate(picks, 1):
        if mode == "0927":
            g = p['gap']
            gtxt = f"低开 {abs(g):.2f}%" if g < 0 else (f"平开 {g:.2f}%" if g == 0 else f"高开 {g:.2f}%")
            core = (f"{gtxt}｜昨日 {p['prev_pct_chg']:.2f}%｜"
                    f"昨额 {p['prev_amount_yi']}亿｜流通 {p['float_mv_yi']}亿")
        else:
            core = (f"涨 {p['pct_chg']:.2f}%｜量比 {p['vol_ratio']}｜换手 {p['turnover_rate']:.2f}%｜"
                    f"额 {p['amount_yi']}亿｜流通 {p['float_mv_yi']}亿")
        lines.append(f"| {i} | {p['ts_code'][:6]} | {p['name']} | {p['industry']} | "
                     f"{p['score']} | {p['buy_price']} | {core} |")
    lines.append("")

    lines.append("## 选股理由")
    lines.append("")
    for i, p in enumerate(picks, 1):
        lines.append(f"**{i}. {p['name']}（{p['ts_code'][:6]}）｜{p['industry']}｜得分 {p['score']}**")
        lines.append("")
        for w in p["why"]:
            lines.append(f"- {w}")
        lines.append("")

    lines.append("## 验证口径")
    lines.append("")
    vf = result.get("verify_field", "")
    if mode == "0927":
        lines.append("- 买入价：当日开盘价（09:27 出票，09:30 开盘成交）")
        lines.append("- **卖出时点：次日 10:00**")
        lines.append("- 主口径：`次日10:00价 / 当日开盘 - 1`")
        lines.append("- 命中：买入后至次日 10:00 期间最高价 ≥ 买入价 × 1.04")
        lines.append("- 止损：买入后至次日 10:00 期间最低价 ≤ 买入价 × 0.95 无条件离场")
    else:
        lines.append("- 买入价：当日收盘价（14:30~14:57 出票）")
        lines.append("- **卖出时点：次日 10:00**")
        lines.append("- 主口径：`次日10:00价 / 当日收盘 - 1`")
        lines.append("- 命中：次日 09:30~10:00 最高价 ≥ 买入价 × 1.04")
        lines.append("- 止损：次日 09:30~10:00 最低价 ≤ 买入价 × 0.95 无条件离场")
    lines.append("- 10:00 价只能实盘抓取（腾讯分时无历史）：缺数据时标记待补，**不拿收盘价顶替**")
    lines.append("")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 验证
# --------------------------------------------------------------------------
def _day_panel(day: str) -> pd.DataFrame:
    p = PROJECT_ROOT / "var" / "factor_cache" / "raw" / f"{day}.parquet"
    if not p.exists():
        return pd.DataFrame()
    try:
        df = pd.read_parquet(p)
    except Exception:
        return pd.DataFrame()
    df["trade_date"] = df["trade_date"].astype(str)
    return df


def verify_day(day: str) -> Dict[str, Any]:
    """验证 day 的两份出票：统一次日 10:00 卖出。

    - 09:27 出票：T 日开盘买入 → T+1 10:00 卖出
    - 14:30 出票：T 日收盘买入 → T+1 10:00 卖出
    10:00 价来自 sellprice 实盘采集；当天还没采到就标记「待补」，不编造、
    不拿收盘价顶替，等次日 10:00 采集后再验证。
    """
    day = compact_day(day)
    out: Dict[str, Any] = {"day": day, "verified": [], "missing": []}
    val_day = next_trading_day(day)
    sp_all = load_prices(val_day) if val_day else {}

    for mode in ("0927", "1430"):
        rec = load_pick(day, mode)
        if not rec:
            out["missing"].append({"mode": mode, "reason": "当日没有出票档案"})
            continue
        if not rec.get("ok"):
            out["missing"].append({"mode": mode, "reason": rec.get("reason", "未出票")})
            continue
        picks = rec.get("picks") or []
        if not picks:
            out["verified"].append({"mode": mode, "picks": [], "note": "当日按闸门不出票"})
            continue
        if not val_day:
            out["missing"].append({"mode": mode, "reason": f"{day} 的下一交易日不在日历里，无法验证"})
            continue

        # 买入当日日线（09:27 票需要盘中的高/低来判断命中与止损）
        d_df = _day_panel(day)
        rows = []
        for p in picks:
            buy = float(p["buy_price"])
            sp = (sp_all or {}).get(p["ts_code"]) or {}
            p10 = sp.get("price_1000")
            if not p10:
                rows.append({**p, "verified": False,
                             "note": f"缺 {val_day} 10:00 价（待 10:00 采集后补齐）"})
                continue
            sell = float(p10)
            ret = sell / buy - 1.0
            ret_field = ("ret_open2n1_1000" if mode == "0927" else "ret_close2n1_1000")
            # 持仓窗口内的最高/最低：09:27 票从 T 日开盘算起；14:30 票从 T 日收盘后算起
            hi = sp.get("hi_1000")
            lo = sp.get("lo_1000")
            if mode == "0927" and not d_df.empty:
                r = d_df[d_df["ts_code"] == p["ts_code"]]
                if not r.empty:
                    r = r.iloc[0]
                    hi = max(hi, float(r["high"])) if hi else float(r["high"])
                    lo = min(lo, float(r["low"])) if lo else float(r["low"])
            hit4 = (hi / buy - 1.0 >= 0.04) if hi else None
            stop = (lo / buy - 1.0 <= -0.05) if lo else None
            rows.append({
                **p, "verified": True, "val_day": val_day,
                "sell_price": round(sell, 3), "sell_at": f"{val_day} 1000",
                "sell_price_at": sp.get("price_1000_at"),
                "win_high": hi, "win_low": lo, "ret": round(ret, 4),
                "ret_field": ret_field,
                "hit4": bool(hit4) if hit4 is not None else None,
                "stop": bool(stop) if stop is not None else None,
            })
        out["verified"].append({"mode": mode, "picks": rows})

    _update_ledger(out)
    return out


def _update_ledger(verify: Dict[str, Any]) -> None:
    ledger = {"updated": datetime.now().isoformat(timespec="seconds"), "days": {}}
    if LEDGER_PATH.exists():
        try:
            ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    ledger.setdefault("days", {})
    day = verify["day"]
    # 没有出票档案的日子不写空条目，避免台账被无意义日期污染
    if not verify.get("verified"):
        return
    entry = ledger["days"].setdefault(day, {"day": day, "modes": {}})
    for v in verify["verified"]:
        entry["modes"][v["mode"]] = {
            "picks": [{k: x.get(k) for k in
                       ("ts_code", "name", "score", "buy_price", "sell_price", "sell_at",
                        "sell_price_at", "val_day", "win_high", "win_low",
                        "ret", "ret_field", "hit4", "stop", "verified", "note")}
                      for x in v.get("picks", [])],
            "note": v.get("note"),
        }
    ledger["updated"] = datetime.now().isoformat(timespec="seconds")
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(LEDGER_PATH)


def summary_stats() -> Dict[str, Any]:
    """滚动统计：全部已验证的出票。"""
    if not LEDGER_PATH.exists():
        return {"note": "台账为空"}
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    rows: List[Dict[str, Any]] = []
    for day, d in ledger.get("days", {}).items():
        for mode, m in d.get("modes", {}).items():
            for p in m.get("picks", []):
                if p.get("verified") and p.get("ret") is not None:
                    rows.append({**p, "mode": mode, "day": day})
    if not rows:
        return {"note": "还没有已验证的样本"}
    df = pd.DataFrame(rows)
    out = {"total": int(len(df)), "days": int(df["day"].nunique())}
    for mode in ("0927", "1430"):
        sub = df[df["mode"] == mode]
        if len(sub) == 0:
            continue
        out[mode] = {
            "n": int(len(sub)),
            "days": int(sub["day"].nunique()),
            "win_rate": round(float((sub["ret"] > 0).mean()), 4),
            "mean_ret": round(float(sub["ret"].mean()), 4),
            "median_ret": round(float(sub["ret"].median()), 4),
            "hit4_rate": round(float(sub["hit4"].dropna().mean()), 4) if sub["hit4"].notna().any() else None,
            "stop_rate": round(float(sub["stop"].dropna().mean()), 4) if sub["stop"].notna().any() else None,
        }
    out["all"] = {
        "win_rate": round(float((df["ret"] > 0).mean()), 4),
        "mean_ret": round(float(df["ret"].mean()), 4),
        "hit4_rate": round(float(df["hit4"].dropna().mean()), 4) if df["hit4"].notna().any() else None,
    }
    return out


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _guard(day: str) -> Optional[str]:
    """交易日门禁，返回错误信息或 None。"""
    ok = is_trading_day(day)
    if ok is None:
        return f"交易日历不可用或未覆盖 {day}，不出票（不臆测）"
    if not ok:
        return f"{day} 不是交易日"
    return None


def cmd_pick(mode: str, day: Optional[str], top_n: int) -> int:
    day = compact_day(day)
    err = _guard(day)
    if err:
        print(f"⚠️ {err}")
        return 2
    fn = pick_0927 if mode == "0927" else pick_1430
    result = fn(day, top_n=top_n)
    save_pick(result)
    report = render_report(result)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"选股_{day}_{mode}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


def cmd_verify(day: Optional[str]) -> int:
    day = compact_day(day)
    out = verify_day(day)
    for v in out["verified"]:
        print(f"\n[{v['mode']}] {day}")
        if v.get("note"):
            print("  " + v["note"])
        for p in v.get("picks", []):
            if not p.get("verified"):
                print(f"  {p.get('ts_code')} {p.get('name')} 未验证：{p.get('note')}")
                continue
            sp = p.get("sell_price") or p.get("next_close")
            at = p.get("sell_at", "")
            wh, wl = p.get("win_high"), p.get("win_low")
            seg = ""
            if wh:
                seg += f" 最高+{(wh/p['buy_price']-1)*100:.2f}%"
            if wl:
                seg += f" 最低{(wl/p['buy_price']-1)*100:.2f}%"
            print(f"  {p['ts_code'][:6]} {p['name']:<6} 买{p['buy_price']:.2f} "
                  f"卖{sp:.2f}({at}) 收益{p['ret']*100:+.2f}%{seg} "
                  f"命中4%={'是' if p['hit4'] else '否'} 止损={'是' if p['stop'] else '否'}")
    for m in out["missing"]:
        print(f"  [{m['mode']}] {m['reason']}")
    print("\n累计：", json.dumps(summary_stats(), ensure_ascii=False, indent=2))
    return 0


def cmd_daily(day: Optional[str], mode: str) -> int:
    """供定时任务调用：出票 → 归档 → 报告 → 顺带验证前一交易日。"""
    day = compact_day(day)
    err = _guard(day)
    if err:
        print(f"⚠️ {err}")
        return 2
    rc = cmd_pick(mode, day, 3)
    prev = prev_trading_day(day)
    if prev:
        print(f"\n===== 验证上一交易日 {prev} =====")
        cmd_verify(prev)
    if mode == "1430":
        print("\n===== 进化检查（dry-run，不改规则）=====")
        try:
            import evolve
            evolve.run(dry_run=True, start="20260701")
        except Exception as e:      # 进化失败不能影响出票
            print(f"⚠️ 进化检查失败（不影响已出票）：{e}")
    return rc


def main() -> None:
    ap = argparse.ArgumentParser(description="独立选股系统")
    ap.add_argument("--mode", choices=["0927", "1430", "verify", "daily"], default="daily")
    ap.add_argument("--as-of", dest="as_of", default=None)
    ap.add_argument("--top-n", dest="top_n", type=int, default=3)
    args = ap.parse_args()
    day = args.as_of or datetime.now().strftime("%Y%m%d")

    if args.mode == "verify":
        raise SystemExit(cmd_verify(day))
    if args.mode == "daily":
        raise SystemExit(cmd_daily(day, "0927" if datetime.now().hour < 12 else "1430"))
    raise SystemExit(cmd_pick(args.mode, day, args.top_n))


if __name__ == "__main__":
    main()
