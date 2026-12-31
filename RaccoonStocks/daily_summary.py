"""每日 10:00 卖出总结：统计胜率、更新本通道策略、成熟后才给主系统建议。"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "RaccoonStocks"
TZ = ZoneInfo("Asia/Shanghai")
DISCLAIMER = "仅为研究复盘；10:00 价格为行情快照/分钟收盘代理，不是实际成交回报，不构成投资建议。"


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def trading_days():
    calendar = load(ROOT / "var/trading_calendar.json") or {}
    return sorted(day for year in calendar.values() if isinstance(year, dict)
                  for day, opened in year.items()
                  if re.fullmatch(r"\d{8}", day) and opened == 1)


def next_trade_day(day):
    days = [d for d in trading_days() if d > day]
    return days[0] if days else None


def all_sales(upto):
    records = []
    for path in sorted((HOME / "sales").glob("????????_1000.json")):
        day = path.stem[:8]
        if not re.fullmatch(r"\d{8}", day) or day > upto:
            continue
        payload = load(path)
        if not isinstance(payload, dict):
            continue
        for job in payload.get("jobs") or []:
            if isinstance(job, dict):
                row = dict(job)
                row["sale_date"] = day
                records.append(row)
    return records


def aggregate(records):
    verified = [r for r in records if r.get("status") == "verified_1000" and r.get("return_pct") is not None]
    wins = sum(1 for r in verified if r["return_pct"] > 0)
    hit4 = sum(1 for r in verified if r["return_pct"] >= 4)
    avg = sum(r["return_pct"] for r in verified) / len(verified) if verified else None
    return {"selected": len(records), "verified": len(verified),
            "pending_or_unverified": len(records) - len(verified),
            "wins": wins, "win_rate_pct": round(wins / len(verified) * 100, 2) if verified else None,
            "hit4": hit4, "hit4_rate_pct": round(hit4 / len(verified) * 100, 2) if verified else None,
            "avg_return_pct": round(avg, 2) if avg is not None else None}


def by_mode(records):
    return {mode: aggregate([r for r in records if r.get("mode") == mode])
            for mode in ("morning", "tail")}


def sample_stats(records):
    verified = [r for r in records if r.get("status") == "verified_1000" and r.get("return_pct") is not None]
    pick_days = sorted({r.get("pick_date") for r in verified if r.get("pick_date")})
    weeks = sorted({datetime.strptime(day, "%Y%m%d").isocalendar()[:2] for day in pick_days})
    overall = aggregate(records)
    coverage = overall["verified"] / overall["selected"] if overall["selected"] else None
    return {"verified": overall["verified"], "pick_days": len(pick_days),
            "weeks": len(weeks), "coverage": round(coverage, 4) if coverage is not None else None,
            "overall": overall}


def strategy_tuner(day, records, config, save=True):
    local = config.get("local_adaptation") or {}
    stats = sample_stats(records)
    overall = stats["overall"]
    enough = (stats["verified"] >= int(local.get("min_verified", 10)) and
              stats["pick_days"] >= int(local.get("min_pick_days", 5)) and
              stats["coverage"] is not None and stats["coverage"] >= float(local.get("min_coverage", 0.8)))
    base = {"action": "hold", "reason": "样本不足，保持当前规则", "stats": stats,
            "effective_from": None, "override": None}
    if not enough:
        base["reason"] = (f"样本不足（需≥{local.get('min_verified', 10)}条可核实、"
                          f"≥{local.get('min_pick_days', 5)}个出票日、覆盖率≥{local.get('min_coverage', 0.8)}），保持当前规则")
        return base
    import selector
    rule = selector.current_rule(day)
    current_min = int(rule["morning"].get("min_score", 0) or 0)
    current_max = int(rule["morning"].get("max_candidates", 3) or 3)
    win_rate = overall["win_rate_pct"]
    avg = overall["avg_return_pct"] or 0.0
    step = int(local.get("score_step", 5))
    max_step = int(local.get("max_candidates_step", 1))
    ceiling = int(local.get("score_ceiling", 85))
    max_ceiling = int(local.get("max_candidates_ceiling", 3))
    max_floor = int(local.get("max_candidates_floor", 1))
    new_min, new_max, action = current_min, current_max, "hold"
    if win_rate is not None and win_rate < float(local.get("weak_win_rate_pct", 40)):
        action = "tighten"
        new_min = min(ceiling, current_min + step)
        new_max = max(max_floor, current_max - max_step)
        reason = f"10:00胜率 {win_rate}% 低于 {local.get('weak_win_rate_pct', 40)}%，收紧研究分下限并减少候选数"
    elif (win_rate is not None and win_rate > float(local.get("strong_win_rate_pct", 60))
          and avg > float(local.get("strong_avg_return_pct", 1.0))):
        action = "loosen"
        new_min = max(0, current_min - step)
        new_max = min(max_ceiling, current_max + max_step)
        reason = f"10:00胜率 {win_rate}% 且均值 {avg}% 高于强势门槛，小幅放宽"
    else:
        reason = f"10:00胜率 {win_rate}%，均值 {avg}%，处于观察区间，保持"
    override = None
    if action != "hold" and (new_min != current_min or new_max != current_max):
        override = {"version": "local-1", "effective_from": next_trade_day(day) or day,
                    "min_score": new_min, "max_candidates": new_max, "action": action,
                    "reason": reason, "sample": {"verified": stats["verified"], "pick_days": stats["pick_days"],
                                                 "win_rate_pct": win_rate, "avg_return_pct": avg},
                    "updated_at": datetime.now(TZ).isoformat(timespec="seconds")}
        if save:
            (HOME / "rules/local_override.json").write_text(
                json.dumps(override, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    base.update({"action": action, "reason": reason, "effective_from": override["effective_from"] if override else None,
                 "override": override, "current_min_score": current_min, "current_max_candidates": current_max,
                 "new_min_score": new_min, "new_max_candidates": new_max})
    return base


def system_advice(day, records, config, save=True):
    gate = config.get("system_advice") or {}
    stats = sample_stats(records)
    overall = stats["overall"]
    enough = (stats["verified"] >= int(gate.get("min_verified", 20)) and
              stats["pick_days"] >= int(gate.get("min_pick_days", 10)) and
              stats["weeks"] >= int(gate.get("min_weeks", 2)) and
              stats["coverage"] is not None and stats["coverage"] >= float(gate.get("min_coverage", 0.8)))
    if not enough:
        return {"mature": False, "text": (f"本通道结果未成熟（需≥{gate.get('min_verified', 20)}条可核实、"
                                          f"≥{gate.get('min_pick_days', 10)}个出票日、≥{gate.get('min_weeks', 2)}周、"
                                          f"覆盖率≥{gate.get('min_coverage', 0.8)}），暂不提出主系统选股意见。")}
    rate = overall["win_rate_pct"]
    if rate is not None and rate < 50:
        text = (f"本通道已积累 {stats['verified']} 条可核实样本，10:00胜率 {rate}%。"
                "建议主系统优先复核09:27竞价快照时点与14:30尾盘降级口径，并补齐10:00可卖出性数据；"
                "暂不建议直接修改主系统参数。")
    else:
        text = (f"本通道已积累 {stats['verified']} 条可核实样本，10:00胜率 {rate}%。"
                "建议主系统把10:00卖出验证纳入只读复盘，并保留并行通道做样本外对照；不自动修改主系统。")
    if save:
        folder = HOME / "suggestions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"system_{day}.md").write_text(
            f"# 对主系统选股意见（{day}）\n\n{text}\n\n{DISCLAIMER}\n", encoding="utf-8")
    return {"mature": True, "text": text}


def render_md(day, out):
    lines = [f"# 小浣熊 10:00 卖出日报（{day}）", "", DISCLAIMER, "",
             f"- 今日已平仓：{out['today']['selected']} 条；已验证 {out['today']['verified']} 条；"
             f"胜率 {out['today']['win_rate_pct'] if out['today']['win_rate_pct'] is not None else '—'}%；"
             f"≥4% 比例 {out['today']['hit4_rate_pct'] if out['today']['hit4_rate_pct'] is not None else '—'}%",
             f"- 累计：{out['overall']['verified']} / {out['overall']['selected']} 条可核实；"
             f"胜率 {out['overall']['win_rate_pct'] if out['overall']['win_rate_pct'] is not None else '—'}%；"
             f"平均收益 {out['overall']['avg_return_pct'] if out['overall']['avg_return_pct'] is not None else '—'}%", "",
             "| 通道 | 选股 | 已验证 | 胜 | 胜率 | ≥4% | 平均收益% |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for mode, m in out["by_mode"].items():
        lines.append(f"| {mode} | {m['selected']} | {m['verified']} | {m['wins']} | "
                     f"{m['win_rate_pct'] if m['win_rate_pct'] is not None else '—'} | "
                     f"{m['hit4']} | {m['avg_return_pct'] if m['avg_return_pct'] is not None else '—'} |")
    lines += ["", "## 今日 10:00 卖出明细", "",
              "| 推荐日 | 通道 | 代码 | 名称 | 参考价 | 10:00价 | 收益% | 胜 | ≥4% | 状态 |",
              "|---|---|---|---|---:|---:|---:|---|---|---|"]
    for job in out["today_records"]:
        ret = job.get("return_pct")
        lines.append(f"| {job['pick_date']} | {job['mode']} | {job['code']} | {job.get('name') or ''} | "
                     f"{job['reference_price']} | {job.get('sell_price') if job.get('sell_price') is not None else '待回填'} | "
                     f"{ret if ret is not None else '未验证'} | "
                     f"{'是' if job.get('win') is True else '否' if job.get('win') is False else '—'} | "
                     f"{'是' if job.get('hit4') is True else '否' if job.get('hit4') is False else '—'} | "
                     f"{job.get('status')} |")
    if not out["today_records"]:
        lines.append("| — | — | — | — | — | — | — | — | — | 无平仓记录 |")
    lines += ["", "## 策略调整", "",
              f"- 动作：{out['strategy']['action']}；{out['strategy']['reason']}",
              f"- 生效日：{out['strategy'].get('effective_from') or '不调整'}；"
              f"研究分下限 {out['strategy'].get('new_min_score', '—')}；最多 {out['strategy'].get('new_max_candidates', '—')} 只",
              "", "## 对主系统意见", "", out["system_advice"]["text"], "",
              "只调整 RaccoonStocks 自己的规则；主系统 src/、LocModel/ 与调度不被修改。"]
    return "\n".join(lines) + "\n"


def daily(day, final=False, save=True):
    if not re.fullmatch(r"\d{8}", day):
        raise ValueError("日期需为 YYYYMMDD")
    config = load(HOME / "rules/strategy-config.json") or {}
    records = all_sales(day)
    today_records = [r for r in records if r["sale_date"] == day]
    out = {"date": day, "final": final, "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
           "today_records": today_records, "today": aggregate(today_records),
           "overall": aggregate(records), "by_mode": by_mode(records),
           "sample_stats": sample_stats(records)}
    out["strategy"] = strategy_tuner(day, records, config, save=save)
    out["system_advice"] = system_advice(day, records, config, save=save)
    if save:
        folder = HOME / "daily"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{day}_1000.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (folder / f"{day}_1000.md").write_text(render_md(day, out), encoding="utf-8")
        perf = HOME / "performance"
        perf.mkdir(parents=True, exist_ok=True)
        (perf / "ledger.json").write_text(json.dumps(
            {"through": day, "updated_at": out["generated_at"], "overall": out["overall"],
             "by_mode": out["by_mode"], "sample_stats": out["sample_stats"]},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=datetime.now(TZ).strftime("%Y%m%d"))
    parser.add_argument("--final", action="store_true", help="收盘后回填完成后的最终总结")
    args = parser.parse_args()
    result = daily(args.date, final=args.final)
    print(json.dumps({"date": result["date"], "today": result["today"], "overall": result["overall"],
                      "strategy": {k: result["strategy"].get(k) for k in ("action", "reason", "effective_from")},
                      "system_advice_mature": result["system_advice"]["mature"]}, ensure_ascii=False))
