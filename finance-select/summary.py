"""每日总结

盘后跑一次：把今天的出票、今天 10:00 卖出的结算结果、滚动成功率汇总成一份
日报，并跑一次「按成功率调整我自己的策略」的进化检查（判据写死在 evolve.py）。

时间线（与用户约定的时点表一致）：
  09:00 自检 → 09:27 早盘推荐 → 10:00 卖出结算 → 14:30 尾盘推荐
  → 次日 10:00 卖出 → 每日总结 + 调整策略
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DISCLAIMER = ("免责声明：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
              "市场有风险，投资需谨慎。")


def _fmt_picks(rec: Optional[Dict[str, Any]]) -> List[str]:
    if not rec:
        return ["- 无出票档案"]
    if not rec.get("ok"):
        return [f"- 未出票：{rec.get('reason', '未知')}"]
    picks = rec.get("picks") or []
    if not picks:
        return ["- 按闸门不出票"]
    out = []
    for p in picks:
        out.append(f"- {p['ts_code'][:6]} {p['name']}（{p.get('industry', '')}）"
                   f" 得分 {p.get('score')} 买入基准 {p.get('buy_price')}")
    return out


def _monday_of(day: str) -> str:
    """取 day 所在周的周一（YYYYMMDD）。"""
    from datetime import date, timedelta
    d = date(int(day[:4]), int(day[4:6]), int(day[6:8]))
    monday = d - timedelta(days=d.weekday())
    return monday.strftime("%Y%m%d")


def build(day: str, commit: bool = True) -> Dict[str, Any]:
    from core import compact_day, is_trading_day, prev_trading_day
    from report import load_pick, summary_stats, verify_day

    day = compact_day(day)
    now = datetime.now()
    lines = [f"# 每日总结 · {day}", "",
             f"> 生成 {now.strftime('%Y-%m-%d %H:%M:%S')}｜"
             f"口径：09:27 / 14:30 出票，统一**次日 10:00 卖出**", ""]

    # 一、今日出票
    lines += ["## 一、今日出票", ""]
    for mode, title in (("0927", "09:27 早盘"), ("1430", "14:30 尾盘")):
        lines.append(f"**{title}**")
        lines += _fmt_picks(load_pick(day, mode))
        lines.append("")

    # 二、今日 10:00 卖出的结算（上一交易日的两批出票）
    lines += ["## 二、今日 10:00 卖出结算", ""]
    prev = prev_trading_day(day)
    settle: Dict[str, Any] = {}
    if prev:
        settle = verify_day(prev)
        for v in settle.get("verified", []):
            for p in v.get("picks", []):
                if not p.get("verified"):
                    lines.append(f"- [{v['mode']}] {p['ts_code'][:6]} {p['name']} 未结算：{p.get('note')}")
                    continue
                lines.append(f"- [{v['mode']}] {p['ts_code'][:6]} {p['name']} "
                             f"买 {p['buy_price']} → 卖 {p['sell_price']}"
                             f"（{p.get('sell_at')}） 收益 **{p['ret']*100:+.2f}%**"
                             f" {'胜' if p['ret'] > 0 else '负'}")
        for m in settle.get("missing", []):
            lines.append(f"- [{m['mode']}] {m['reason']}")
    if not prev:
        lines.append(f"- {day} 不在交易日历内，无法定位上一交易日")
    lines.append("")

    # 三、滚动成功率
    stats = summary_stats()
    lines += ["## 三、滚动成功率（全部已验证样本）", ""]
    if stats.get("total"):
        lines.append("| 时点 | 样本 | 交易日 | 胜率 | 平均收益 | 中位收益 | 命中4% | 止损率 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for mode in ("0927", "1430"):
            s = stats.get(mode)
            if not s:
                continue
            def pct(v):
                return "—" if v is None else f"{v:.1%}"
            lines.append(f"| {mode} | {s['n']} | {s.get('days', '—')} | {pct(s['win_rate'])} | "
                         f"{s['mean_ret']*100:+.2f}% | {s['median_ret']*100:+.2f}% | "
                         f"{pct(s['hit4_rate'])} | {pct(s['stop_rate'])} |")
        lines.append("")
        lines.append(f"合计 {stats['total']} 只 / {stats['days']} 天，"
                     f"胜率 {(stats['all']['win_rate']):.1%}，"
                     f"平均 {stats['all']['mean_ret']*100:+.2f}%")
    else:
        lines.append("还没有已验证的样本：10:00 卖出价只能实盘采集，"
                     "2026-12-31 10:00 起开始累积。")
    lines.append("")

    # 三·附、本周累计（仅在周五给出，代替单独的周总结任务）
    from datetime import date
    _d = date(int(day[:4]), int(day[4:6]), int(day[6:8]))
    if _d.weekday() == 4:
        lines += ["### 本周累计（周一至周五）", ""]
        if stats.get("total"):
            ledger = json.loads((ROOT / "data" / "ledger.json").read_text(encoding="utf-8"))
            days = sorted(ledger.get("days", {}).keys())
            week_days = [d for d in days if d >= _monday_of(day)]
            if week_days:
                wk = []
                for d in week_days:
                    for mode, mm in (ledger["days"][d].get("modes") or {}).items():
                        for p in mm.get("picks", []):
                            if p.get("verified") and p.get("ret") is not None:
                                wk.append(p["ret"])
                if wk:
                    lines.append(f"- 本周已验证 {len(wk)} 只，胜率 {sum(1 for r in wk if r > 0)/len(wk):.1%}，"
                                 f"平均 {sum(wk)/len(wk)*100:+.2f}%")
                else:
                    lines.append("- 本周尚无已验证样本")
            else:
                lines.append("- 本周尚无已验证样本")
        else:
            lines.append("- 本周尚无已验证样本")
        lines.append("")

    # 四、策略自动调整
    lines += ["## 四、策略自动调整", ""]
    evo: Dict[str, Any] = {}
    try:
        import evolve
        evo = evolve.check_and_apply(day, commit=commit)
        if evo.get("applied"):
            lines.append(f"✅ 已按判据调整策略，版本 → **{evo.get('version')}**")
            for c in evo.get("changes", []):
                lines.append(f"- {c.get('mode')} {c.get('type')}: {c.get('from')} → {c.get('to')}（{c.get('reason')}）")
        else:
            lines.append("本次**不调整**策略：")
            for n in evo.get("notes", []):
                lines.append(f"- {n}")
    except Exception as e:
        lines.append(f"⚠️ 进化检查失败（不影响出票与结算）：{type(e).__name__}: {e}")
    lines.append("")
    lines.append(DISCLAIMER)

    text = "\n".join(lines)
    out = ROOT / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"每日总结_{day}.md").write_text(text, encoding="utf-8")
    return {"day": day, "text": text, "path": str(out / f"每日总结_{day}.md"),
            "stats": stats, "evolve": {k: evo.get(k) for k in ("applied", "version", "notes", "changes")}}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="每日总结")
    ap.add_argument("--as-of", dest="as_of", default=None)
    ap.add_argument("--no-commit", action="store_true", help="只检查不写入策略")
    args = ap.parse_args()
    day = args.as_of or datetime.now().strftime("%Y%m%d")
    res = build(day, commit=not args.no_commit)
    print(res["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
