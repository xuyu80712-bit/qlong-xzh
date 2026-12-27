"""次日 4% 候选选股：推荐归档与次日成绩对账。

用法：
  python -m src.strategy.verify_picks --archive 20261225        # 归档当日推荐清单
  python -m src.strategy.verify_picks --verify 20261225         # 对账：取推荐日次日实际收益

归档落 var/pick_archive/<as_of>.json，校验报告落 output/次日4%选股对账_<as_of>.md。
数据源：var/factor_cache 已缓存的 Tushare 复权日线面板；无次日数据时如实标注「待验证」，不编造。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

import pandas as pd

from src.strategy.gain4_pick import pick_gain4_stocks

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_DIR = PROJECT_ROOT / "var" / "pick_archive"
OUTPUT_DIR = PROJECT_ROOT / "output"

# 历史基线（用于报告对比，需随样本更新；来自历史回测统计，非收益保证）
BASELINE_HIT4_RATE = 34.70
BASELINE_WIN_RATE = 57.16
BASELINE_AVG_NEXT_RET = 1.94


def _load_panel_dates() -> list[str]:
    from src.factor.tushare_data import DEFAULT_CACHE_DIR
    raw = DEFAULT_CACHE_DIR / "raw"
    if not raw.exists():
        return []
    return sorted(p.stem for p in raw.glob("*.parquet"))


def archive_picks(as_of: str, top_n: int = 30) -> Dict[str, Any]:
    """把某交易日的推荐结果结构化归档，供后续对账与每周复盘读取。"""
    r = pick_gain4_stocks(as_of=as_of, top_n=top_n)
    dates = _load_panel_dates()
    idx = dates.index(as_of) if as_of in dates else -1
    verify_date = dates[idx + 1] if 0 <= idx < len(dates) - 1 else None
    payload = {
        "as_of": as_of,
        "archived_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "expected_verify_date": verify_date,
        "verify_status": "pending" if verify_date else "awaiting_next_trading_day",
        "rule_name": r["rule_name"],
        "candidate_total": r["candidate_total"],
        "pick_total": r["pick_total"],
        "yizi_excluded": r.get("yizi_excluded", []),
        "results": r["results"],
        "history_note": r["history_note"],
        "seal_note": r["seal_note"],
    }
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    out = ARCHIVE_DIR / f"{as_of}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def verify_picks(as_of: str) -> Dict[str, Any]:
    """读取归档并用推荐日次日复权收益率校验命中率。"""
    arc_path = ARCHIVE_DIR / f"{as_of}.json"
    if not arc_path.exists():
        raise FileNotFoundError(f"推荐归档不存在：{arc_path}；请先运行 --archive {as_of}")
    arc = json.loads(arc_path.read_text(encoding="utf-8"))
    dates = _load_panel_dates()
    idx = dates.index(as_of) if as_of in dates else -1
    vdate = dates[idx + 1] if 0 <= idx < len(dates) - 1 else None

    if not vdate:
        return {
            "as_of": as_of,
            "status": "pending",
            "message": f"推荐日 {as_of} 之后尚无交易日缓存数据，无法校验次日成绩",
            "latest_cache_date": dates[-1] if dates else None,
            "pick_total": arc["pick_total"],
        }

    from src.factor.tushare_data import build_panel, stock_basic, DEFAULT_CACHE_DIR
    panel = build_panel(as_of, vdate, DEFAULT_CACHE_DIR, workers=4, verbose=False)
    nxt = panel[panel["trade_date"] == vdate].set_index("ts_code")["pct_chg"] / 100.0

    rows = []
    for x in arc["results"]:
        ret = float(nxt.get(x["ts_code"], float("nan")))
        rows.append({
            **x,
            "verify_date": vdate,
            "next_ret": None if pd.isna(ret) else round(ret * 100, 2),
            "hit4": None if pd.isna(ret) else bool(ret >= 0.04),
        })

    valid = [x for x in rows if x["next_ret"] is not None]
    n = len(valid)
    hits = sum(1 for x in valid if x["hit4"])
    wins = sum(1 for x in valid if x["next_ret"] > 0)
    avg = sum(x["next_ret"] for x in valid) / n if n else 0.0
    gain = sum(x["next_ret"] for x in valid if x["next_ret"] > 0) / wins if wins else 0.0
    loss = abs(sum(x["next_ret"] for x in valid if x["next_ret"] < 0)) / (n - wins) if n > wins else 0.0
    summary = {
        "as_of": as_of,
        "verify_date": vdate,
        "status": "verified",
        "n": n,
        "hit4": hits,
        "hit4_rate": round(hits / n * 100, 2) if n else 0.0,
        "win_rate": round(wins / n * 100, 2) if n else 0.0,
        "avg_next_ret": round(avg, 2),
        "pl_ratio": round(gain / loss, 2) if loss else None,
        "baseline_hit4_rate": BASELINE_HIT4_RATE,
        "results": rows,
    }
    return summary


def render_report(s: Dict[str, Any]) -> str:
    lines = ["# 次日 4% 候选选股 · 推荐对账", ""]
    lines.append(f"- 推荐日：{s['as_of']}｜次日：{s.get('verify_date', '待定')}")
    lines.append(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("- 数据源：Tushare 复权日线面板（var/factor_cache）")
    lines.append("")
    if s["status"] != "verified":
        lines.append(f"**状态：待验证** — {s['message']}")
        lines.append("")
        return "\n".join(lines)
    lines.append("## 汇总")
    lines.append("")
    lines.append(f"| 指标 | 实测 | 基线 |")
    lines.append("|---|---|---|")
    lines.append(f"| 推荐数 | {s['n']} | — |")
    lines.append(f"| 次日 ≥4% 命中 | {s['hit4']} / {s['n']} = **{s['hit4_rate']}%** | {s['baseline_hit4_rate']}% |")
    lines.append(f"| 次日不亏(>0) | {s['win_rate']}% | {BASELINE_WIN_RATE}% |")
    lines.append(f"| 平均次日涨幅 | {s['avg_next_ret']:+.2f}% | +{BASELINE_AVG_NEXT_RET}% |")
    lines.append(f"| 盈亏比 | {s['pl_ratio']} | — |")
    lines.append("")
    lines.append("## 明细")
    lines.append("")
    lines.append("| 代码 | 名称 | 封板评级 | low/close | 共振 | 次日涨幅 | ≥4% |")
    lines.append("|---|---|---|---|---|---|---|")
    for x in s["results"]:
        r = "—" if x["next_ret"] is None else f"{x['next_ret']:+.2f}%"
        h = "—" if x["hit4"] is None else ("✅" if x["hit4"] else "❌")
        lines.append(f"| {x['code']} | {x['name']} | {x['seal_grade']} | {x['seal_proxy']:.4f} | {x['board_resonance']} | {r} | {h} |")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="推荐归档与次日成绩对账")
    ap.add_argument("--archive", metavar="YYYYMMDD", help="归档指定交易日推荐")
    ap.add_argument("--verify", metavar="YYYYMMDD", help="校验指定交易日推荐次日成绩")
    ap.add_argument("--top-n", type=int, default=30)
    args = ap.parse_args()
    if args.archive:
        a = archive_picks(args.archive, args.top_n)
        print(json.dumps({k: v for k, v in a.items() if k != "results"}, ensure_ascii=False, indent=2))
        print("已归档推荐:", a["pick_total"], "只")
    if args.verify:
        s = verify_picks(args.verify)
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out = OUTPUT_DIR / f"次日4%选股对账_{args.verify}.md"
        out.write_text(render_report(s), encoding="utf-8")
        print(json.dumps({k: v for k, v in s.items() if k != "results"}, ensure_ascii=False, indent=2))
        print("已写出:", out)
