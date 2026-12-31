"""四路独立智能体每周成绩打分、系统对比与改进督促（只读评分，分文件写入各通道文件夹）。

复用 AGENT-REVIEW/review.py 的出票归集与 T+1 验证口径，避免另起一套。
评分、系统对照与改进任务均由确定性规则生成；不修改系统 src/、config/ 或各通道原有规则。
仅当部分智能体达到优秀准入门槛时才产出《系统修正提案》草案，且须人工复核与R5独立审批。

GOV-006 §七 E2（已批准）：周评分与优秀门槛判定的唯一出口 = 主系统复盘智能体（src/experiment）。
本脚本成绩判定输出已停用（`review.SCORING_OUTPUT_ENABLED = False`），运行即返回 disabled。
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from review import (CHANNELS, ROOT, HOME, GATE_FILE, DISCLAIMER, SCORING_OUTPUT_ENABLED,
                    SCORING_DISABLED_NOTE, SYSTEM_LABEL, as_day,
                    aggregate, calendar_days, clean_pct, collect_records,
                    collect_system_picks, decorate, load_json, local_price_files)

SCORE_FILE = HOME / "rules/weekly_scoring_v2.json"
TARGET_DIR = {
    "LocModel": ROOT / "LocModel/weekly",
    "QwenGoStocks": ROOT / "QwenGoStocks/reviews",
    "RaccoonStocks": ROOT / "RaccoonStocks/weekly",
    "finance-select": ROOT / "finance-select/reports",
}
OWN_REVIEW_DIR = {
    "LocModel": ROOT / "LocModel/daily",
    "QwenGoStocks": ROOT / "QwenGoStocks/reviews",
    "RaccoonStocks": ROOT / "RaccoonStocks/daily",
    "finance-select": ROOT / "finance-select/reports",
}


def clip(value, low, high):
    return max(low, min(high, value))


def week_bounds(end_day: str) -> tuple[str, str]:
    end = datetime.strptime(end_day, "%Y%m%d").date()
    start = end - timedelta(days=end.weekday())
    return start.strftime("%Y%m%d"), end_day


def week_trading_days(start: str, end: str) -> list[str]:
    cal = calendar_days()
    files = local_price_files()
    universe = sorted(cal | set(files))
    return [d for d in universe if start <= d <= end]


def read_tasks(channel: str) -> dict:
    path = TARGET_DIR[channel] / "AGENT-REVIEW_improvement_tasks.json"
    payload = load_json(path)
    if isinstance(payload, dict) and isinstance(payload.get("tasks"), list):
        return payload
    return {"channel": channel, "tasks": []}


def verify_previous_tasks(channel: str, prev_tasks: list[dict], records: list[dict],
                          anomalies: list[str], start: str, end: str) -> list[dict]:
    """以本周档案证据逐条核验上周任务；不凭主观判断。"""
    week_records = [r for r in records if r["channel"] == channel and start <= r["pick_date"] <= end]
    out = []
    for task in prev_tasks:
        if task.get("status") != "open":
            out.append(task)
            continue
        key = task.get("verify_key")
        if key == "loc_filename_fixed":
            ok = not any("LocModel 文件名沿用基准日" in a for a in anomalies)
            evidence = "本周档案异常中无按基准日命名提示" if ok else "仍存在按基准日命名的运行档案"
        elif key == "loc_tail_window":
            bad = [r for r in week_records if r.get("exclude_from_stats") and r["mode"] == "tail"]
            ok = not bad
            evidence = "本周尾盘清单均落在14:30—15:00盘中窗口" if ok else f"仍有 {len(bad)} 条非盘中窗口清单被排除统计"
        elif key == "freshness_window":
            bad = []
            for mode in ("morning", "tail"):
                p = ROOT / channel / "runs" / f"{end}_{mode}.json"
                payload = load_json(p)
                if not isinstance(payload, dict):
                    continue
                run_at = str(payload.get("run_at") or "")
                sources = payload.get("sources") or {}
                limit = 20 if mode == "morning" else 15
                for src_name, src_time in sources.items():
                    if not isinstance(src_time, str):
                        continue
                    m = re.match(r"\d{4}-\d{2}-\d{2} (\d{2}):(\d{2})", src_time)
                    if not m or not re.match(r"\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2})", run_at):
                        continue
                    sm = re.match(r"\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2})", run_at)
                    delta = (int(sm.group(1)) * 60 + int(sm.group(2))) - (int(m.group(1)) * 60 + int(m.group(2)))
                    if delta > limit:
                        bad.append(f"{mode}/{src_name} 时差 {delta} 分钟 > {limit} 分钟")
            ok = not bad
            evidence = "本周运行档案与上游快照时差在新鲜度窗口内" if ok else "；".join(bad)
        elif key == "sample_accumulation":
            valid = [r for r in week_records if r["status"] == "verified_proxy" and not r.get("exclude_from_stats")]
            ok = len(valid) >= 5
            evidence = f"本周可核实 T+1 样本 {len(valid)} 条" + ("，达标" if ok else "，不足5条")
        elif key == "fs_in_window":
            eligible = [r for r in week_records if not r.get("exclude_from_stats")]
            ok = bool(eligible) and not any(r.get("exclude_from_stats") for r in week_records)
            evidence = f"本周盘中窗口有效出票 {len(eligible)} 条，无补算排除" if ok else "本周仍存在非盘中窗口生成的出票档案"
        elif key == "own_review_artifact":
            d = OWN_REVIEW_DIR[channel]
            fresh = [p for p in d.glob("*") if p.is_file() and start <= p.stem[:8] <= end] if d.exists() else []
            ok = bool(fresh)
            evidence = f"本周自有复盘留痕 {len(fresh)} 份" if ok else "本周未发现自有复盘留痕"
        else:
            ok, evidence = False, "无自动核验规则，保留待核"
        item = dict(task)
        item["status"] = "completed" if ok else "open"
        item["verified_at"] = end
        item["verification_evidence"] = evidence
        out.append(item)
    return out


def detect_issues(channel: str, records: list[dict], anomalies: list[str],
                  start: str, end: str, metrics: dict) -> list[dict]:
    """规则驱动生成本周改进任务，每条带可自动核验的验收口径。"""
    tasks = []
    week_records = [r for r in records if r["channel"] == channel and start <= r["pick_date"] <= end]
    ch_anomalies = [a for a in anomalies if a.startswith(channel) or
                    (channel == "LocModel" and "LocModel" in a)]

    if channel == "LocModel" and any("文件名沿用基准日" in a for a in ch_anomalies):
        tasks.append({
            "id": f"{start}-loc-filename", "channel": channel, "priority": 1,
            "issue": "9:27 运行档案按基准日命名，与实际运行日错开一天，复盘需按 generated_at 纠偏",
            "action": "修改 LocModel/scheduler/run_morning.py 与 auction_pick_927.py 的输出文件名为实际运行日 execution_date",
            "acceptance": "下一运行日生成的 *_927.json 文件名日期与 generated_at 运行日一致",
            "verify_key": "loc_filename_fixed",
        })
    if channel == "LocModel" and any(r.get("exclude_from_stats") and r["mode"] == "tail" for r in week_records):
        tasks.append({
            "id": f"{start}-loc-tail-window", "channel": channel, "priority": 1,
            "issue": "尾盘候选清单在 14:30—15:00 盘中窗口之外生成，不能作为当时实时推荐",
            "action": "将 live_pool.py candidates 的落盘时间固定在 14:30—15:00，收盘后重建另存为 rebuild 档案",
            "acceptance": "新生成 candidates_<date>.json 的 generated_at 落在 14:30—15:00，且不再触发 exclude_from_stats",
            "verify_key": "loc_tail_window",
        })
    for mode, limit in (("morning", 20), ("tail", 15)):
        p = ROOT / channel / "runs" / f"{end}_{mode}.json"
        payload = load_json(p)
        if not isinstance(payload, dict):
            continue
        run_at = str(payload.get("run_at") or "")
        sources = payload.get("sources") or {}
        sm = re.match(r"\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2})", run_at)
        stale = []
        if sm:
            for src_name, src_time in sources.items():
                m = re.match(r"\d{4}-\d{2}-\d{2}[T ](\d{2}):(\d{2})", str(src_time or ""))
                if not m:
                    continue
                delta = (int(sm.group(1)) * 60 + int(sm.group(2))) - (int(m.group(1)) * 60 + int(m.group(2)))
                if delta > limit:
                    stale.append(f"{src_name} 时差 {delta} 分钟 > {limit} 分钟")
        if stale:
            tasks.append({
                "id": f"{start}-{channel.lower()}-freshness-{mode}",
                "channel": channel, "priority": 1,
                "issue": f"{mode} 运行档案与上游快照超出 {limit} 分钟新鲜度窗口（{'；'.join(stale)}）",
                "action": f"把该通道 {mode} 实际运行前移到上游快照生成后 {limit} 分钟内，并核对定时触发时刻",
                "acceptance": "下一周 runs/<date>_<mode>.json 中来源快照与 run_at 时差均不超过窗口",
                "verify_key": "freshness_window",
            })
            break
    if channel == "finance-select" and week_records and all(r.get("exclude_from_stats") for r in week_records):
        bad_clocks = sorted({r["timing_warning"] or "" for r in week_records if r.get("timing_warning")})
        tasks.append({
            "id": f"{start}-fs-window", "channel": channel, "priority": 1,
            "issue": "本周出票档案均为非盘中窗口补算/生成，不能作为当时实时推荐（" + "；".join(bad_clocks[:2]) + "）",
            "action": "把 finance-select 0927/1430 出票前移到当日盘中窗口执行并落盘原始生成时刻，避免凌晨补算冒充实时推荐",
            "acceptance": "下周 data/picks/*.json 对应报告的生成时刻落在早盘09:15—11:35或尾盘14:25—15:05，且不再触发 exclude_from_stats",
            "verify_key": "fs_in_window",
        })
    if metrics["verified_proxy"] < 5:
        tasks.append({
            "id": f"{start}-{channel.lower()}-samples", "channel": channel, "priority": 2,
            "issue": f"本周可核实 T+1 代理样本仅 {metrics['verified_proxy']} 条，不足以评价策略有效性",
            "action": "保持当前冻结阈值不变，按既有调度连续出票并保留完整 runs/picks 留痕，积累样本",
            "acceptance": "下周该通道可核实 T+1 样本达到5条后再启动成绩分与改进假设检验",
            "verify_key": "sample_accumulation",
        })
    d = OWN_REVIEW_DIR[channel]
    fresh = [p for p in d.glob("*") if p.is_file() and start <= p.stem[:8] <= end] if d.exists() else []
    if not fresh:
        tasks.append({
            "id": f"{start}-{channel.lower()}-own-review", "channel": channel, "priority": 3,
            "issue": "本周未发现该通道自有复盘留痕",
            "action": "在通道自有复盘目录补齐每日复盘记录，形成自省闭环",
            "acceptance": "下周该目录出现本周日期范围内的复盘文件",
            "verify_key": "own_review_artifact",
        })
    return sorted(tasks, key=lambda x: x["priority"])[:3]


def archived_days_for_channel(channel: str, records: list[dict], start: str, end: str) -> set[str]:
    """统计有运行留痕的交易日；no_pick 的 fail-closed 档案同样算合规留痕。"""
    days = {r["pick_date"] for r in records
            if r["channel"] == channel and start <= r["pick_date"] <= end}
    if channel in ("QwenGoStocks", "RaccoonStocks"):
        runs = ROOT / channel / "runs"
        for p in runs.glob("????????_*.json"):
            if re.fullmatch(r"\d{8}_(morning|tail)", p.stem) and start <= p.stem[:8] <= end:
                days.add(p.stem[:8])
    elif channel == "finance-select":
        for p in (ROOT / "finance-select/data/picks").glob("????????_*.json"):
            if re.fullmatch(r"\d{8}_(0927|1430)", p.stem) and start <= p.stem[:8] <= end:
                days.add(p.stem[:8])
        for p in (ROOT / "finance-select/reports").glob("每日总结_????????.md"):
            if start <= p.stem[-8:] <= end:
                days.add(p.stem[-8:])
    else:
        for p in (ROOT / "LocModel/picks").glob("*_927.json"):
            payload = load_json(p)
            if isinstance(payload, dict):
                d = as_day(payload.get("generated_at"))
                if start <= d <= end:
                    days.add(d)
        for p in (ROOT / "LocModel/tail_picks").glob("*_1430.json"):
            payload = load_json(p)
            if isinstance(payload, dict):
                d = as_day(payload.get("generated_at")) or as_day(payload.get("trade_date"))
                if start <= d <= end:
                    days.add(d)
        for p in (ROOT / "LocModel/pool").glob("candidates_*.json"):
            payload = load_json(p)
            if isinstance(payload, dict):
                d = as_day(payload.get("generated_at")) or as_day(payload.get("date"))
                if start <= d <= end:
                    days.add(d)
    return {d for d in days if start <= d <= end}


def score_channel(channel: str, records: list[dict], anomalies: list[str],
                  start: str, end: str, rules: dict, tr_days: list[str]) -> dict:
    week_records = [r for r in records if r["channel"] == channel and start <= r["pick_date"] <= end]
    eligible = [r for r in week_records if not r.get("exclude_from_stats")]
    verified = [r for r in eligible if r["status"] == "verified_proxy"]
    metrics = aggregate(week_records)
    metrics_by_mode = {mode: aggregate([r for r in week_records if r["mode"] == mode])
                       for mode in ("morning", "tail")}

    tasks_doc = read_tasks(channel)
    prev_open = [t for t in tasks_doc["tasks"] if t.get("week_start") != start and t.get("status") == "open"]
    checked = verify_previous_tasks(channel, prev_open, records, anomalies, start, end)
    completed = sum(1 for t in checked if t["status"] == "completed")
    delivery_ratio = completed / len(checked) if checked else 1.0

    pw = rules["process_score"]["weights"]
    archived_set = archived_days_for_channel(channel, records, start, end)
    archived_days = len(archived_set)
    archive_score = round(pw["archive_integrity"] * archived_days / len(tr_days), 2) if tr_days else 0.0

    ch_anomalies = [a for a in anomalies if a.startswith(channel) or
                    (channel == "LocModel" and "LocModel" in a)]
    timing_deduct = min(15, 5 * len(ch_anomalies))
    timing_score = round(pw["timing_and_attribution"] - timing_deduct, 2)

    over_quota = sum(1 for r in week_records if r["rank"] > 3)
    bad_status = sum(1 for r in week_records if r["status"].startswith("unverified_invalid"))
    discipline_score = round(max(0, pw["discipline"] - 5 * (over_quota + bad_status)), 2)
    delivery_score = round(pw["improvement_delivery"] * delivery_ratio, 2)
    process_score = round(archive_score + timing_score + discipline_score + delivery_score, 2)

    ps = rules["performance_score"]
    enough = len(verified) >= ps["min_verified_samples"] and len({r["pick_date"] for r in verified}) >= ps["min_pick_days"]
    a = ps["anchors"]
    if enough:
        hit_rate = metrics["t1_close_ge_4_rate_pct"] or 0.0
        avg_ret = metrics["t1_avg_close_return_pct"] or 0.0
        neg_rate = round(100.0 - (metrics["t1_close_positive_rate_pct"] or 0.0), 2)
        hit_score = ps["weights"]["t1_close_ge_4_rate"] * min(1.0, hit_rate / a["hit_rate_target_pct"])
        avg_score = ps["weights"]["t1_avg_close_return"] * clip(
            (avg_ret - a["avg_return_floor_pct"]) / (a["avg_return_full_pct"] - a["avg_return_floor_pct"]), 0, 1)
        down_score = ps["weights"]["downside_control"] * clip(
            (a["negative_rate_zero_pct"] - neg_rate) / (a["negative_rate_zero_pct"] - a["negative_rate_full_pct"]), 0, 1)
        performance_score = round(hit_score + avg_score + down_score, 2)
        breakdown = {"hit_rate_score": round(hit_score, 2), "avg_return_score": round(avg_score, 2),
                     "downside_score": round(down_score, 2), "negative_close_rate_pct": neg_rate}
        tw = rules["total_score_weights"]
        total_score = round(tw["process"] * process_score + tw["performance"] * performance_score, 2)
    else:
        performance_score, breakdown, total_score = None, {}, None

    new_tasks = detect_issues(channel, records, anomalies, start, end, metrics)
    return {
        "channel": channel,
        "week_start": start, "week_end": end,
        "trading_days_in_week": len(tr_days),
        "pick_days": len({r["pick_date"] for r in eligible}),
        "archived_days": archived_days,
        "metrics": metrics,
        "metrics_by_mode": metrics_by_mode,
        "process_score": process_score,
        "process_breakdown": {
            "archive_integrity": archive_score,
            "timing_and_attribution": timing_score,
            "discipline": discipline_score,
            "improvement_delivery": delivery_score,
            "first_week_baseline": not bool(checked),
            "previous_tasks_checked": len(checked),
            "previous_tasks_completed": completed,
        },
        "performance_status": "scored" if enough else "insufficient_sample",
        "performance_score": performance_score,
        "performance_breakdown": breakdown,
        "total_score": total_score,
        "previous_tasks_verification": checked,
        "new_improvement_tasks": new_tasks,
        "anomalies": ch_anomalies,
        "week_records": week_records,
        "disclaimer": DISCLAIMER,
    }


def evaluate_excellent_channels(results: list[dict], records: list[dict],
                                system_records: list[dict], rules: dict, end: str) -> dict:
    """v2 优秀准入：部分智能体成绩优秀才允许产出《系统修正提案》草案。"""
    eg = rules["excellent_gate"]
    sys_agg = aggregate(system_records)
    sys_hit, sys_avg = sys_agg["t1_close_ge_4_rate_pct"], sys_agg["t1_avg_close_return_pct"]
    eligible, per_channel = [], {}
    for res in results:
        ch = res["channel"]
        cum = [r for r in records if r["channel"] == ch and not r.get("exclude_from_stats")
               and r["pick_date"] <= end]
        days = sorted({r["pick_date"] for r in cum})
        weeks = {date(int(d[:4]), int(d[4:6]), int(d[6:8])).isocalendar()[:2] for d in days}
        a = aggregate(cum)
        hit, avg, pos = a["t1_close_ge_4_rate_pct"], a["t1_avg_close_return_pct"], a["t1_close_positive_rate_pct"]
        eh = round(hit - sys_hit, 2) if hit is not None and sys_hit is not None else None
        ea = round(avg - sys_avg, 2) if avg is not None and sys_avg is not None else None
        checks = {
            "cumulative_samples": a["verified_proxy"] >= eg["min_cumulative_verified_samples"],
            "cumulative_days": len(days) >= eg["min_cumulative_pick_days"],
            "iso_weeks": len(weeks) >= eg["min_cumulative_iso_weeks"],
            "week_process_score": res["process_score"] >= eg["min_week_process_score"],
            "week_total_score": res["total_score"] is not None and res["total_score"] >= eg["min_week_total_score"],
            "hit_rate_abs": hit is not None and hit >= eg["min_cumulative_close_ge_4_rate_pct"],
            "avg_return_abs": avg is not None and avg >= eg["min_cumulative_avg_close_return_pct"],
            "positive_rate": pos is not None and pos >= eg["min_cumulative_positive_rate_pct"],
            "excess_hit_vs_system": eh is not None and eh >= eg["min_excess_hit_vs_system_pct"],
            "excess_avg_vs_system": ea is not None and ea >= eg["min_excess_avg_vs_system_pct"],
        }
        ok = all(checks.values())
        if ok:
            eligible.append(ch)
        per_channel[ch] = {
            "cumulative_verified_samples": a["verified_proxy"], "cumulative_pick_days": len(days),
            "iso_weeks": len(weeks), "cumulative_hit_rate_pct": hit,
            "cumulative_avg_return_pct": avg, "cumulative_positive_rate_pct": pos,
            "excess_hit_vs_system_pct": eh, "excess_avg_vs_system_pct": ea,
            "checks": checks, "excellent": ok,
        }
    return {
        "trigger": eg["trigger"],
        "proposal_eligible": eg["trigger"] == "any_channel_excellent" and bool(eligible),
        "eligible_channels": eligible,
        "system_benchmark": sys_agg,
        "per_channel": per_channel,
        "on_pass": eg["on_pass"], "on_fail": eg["on_fail"],
    }


def render_channel_report(res: dict, rules: dict, excellence: dict | None = None) -> str:
    ch = res["channel"]
    m = res["metrics"]
    lines = [
        f"# {ch} 周成绩评分与改进督促（{res['week_start']}—{res['week_end']}）",
        "",
        "> " + DISCLAIMER,
        "",
        f"- 评分规则：`AGENT-REVIEW/rules/weekly_scoring_v1.json`（{rules['version']}，冻结基线）",
        f"- 过程分：**{res['process_score']} / 100**｜成绩分："
        f"{res['performance_score'] if res['performance_score'] is not None else '暂不评分（样本不足）'}"
        f"｜综合分：{res['total_score'] if res['total_score'] is not None else '暂不评分'}",
        f"- 本周交易日 {res['trading_days_in_week']} 日、出票日 {res['pick_days']} 日、"
        f"留痕 {m['selected']} 条（排除非盘中窗口 {m['excluded_timing']} 条）、可核实 T+1 代理样本 {m['verified_proxy']} 条",
        "",
        "## 一、过程分拆解",
        "",
        "| 项目 | 得分 | 满分 | 依据 |",
        "|---|---:|---:|---|",
    ]
    pb = res["process_breakdown"]
    notes = {
        "archive_integrity": f"有运行留痕日 {res['archived_days']} / 周内交易日 {res['trading_days_in_week']}（含 no_pick 的 fail-closed 留痕；出票日 {res['pick_days']}）",
        "timing_and_attribution": f"本周通道档案异常 {len(res['anomalies'])} 条，每条扣5分，最多扣15分",
        "discipline": "单日超过3只或无效行情记录每条扣5分",
        "improvement_delivery": ("首周基线，无上周任务" if pb["first_week_baseline"]
                                 else f"上周任务完成 {pb['previous_tasks_completed']} / {pb['previous_tasks_checked']}"),
    }
    for k, label in (("archive_integrity", "档案完整性"), ("timing_and_attribution", "时点与归属合规"),
                     ("discipline", "纪律执行"), ("improvement_delivery", "改进落实")):
        lines.append(f"| {label} | {pb[k]} | {rules['process_score']['weights'][k]} | {notes[k]} |")

    lines += ["", "## 二、成绩口径与表现（快照价代理）", "",
              "| 指标 | 早盘 | 尾盘 | 合计 |",
              "|---|---:|---:|---:|"]
    am, tm = res["metrics_by_mode"]["morning"], res["metrics_by_mode"]["tail"]
    for label, key in (("留痕条数", "selected"), ("可核实样本", "verified_proxy"),
                       ("T+1收盘≥4%", "t1_close_ge_4_count"), ("T+1最高≥4%（仅观察）", "t1_high_ge_4_count"),
                       ("T+1收盘>0", "t1_close_positive_count")):
        lines.append(f"| {label} | {am[key]} | {tm[key]} | {m[key]} |")
    pct = lambda v: f"{v}%" if v is not None else "—"
    lines.append(
        f"| T+1收盘≥4%命中率 | {pct(am['t1_close_ge_4_rate_pct'])} | {pct(tm['t1_close_ge_4_rate_pct'])} | {pct(m['t1_close_ge_4_rate_pct'])} |"
    )
    lines.append(
        f"| 平均收盘相对快照% | {am['t1_avg_close_return_pct'] if am['t1_avg_close_return_pct'] is not None else '—'} | "
        f"{tm['t1_avg_close_return_pct'] if tm['t1_avg_close_return_pct'] is not None else '—'} | "
        f"{m['t1_avg_close_return_pct'] if m['t1_avg_close_return_pct'] is not None else '—'} |"
    )
    if res["performance_status"] != "scored":
        lines += ["", f"成绩分暂不评定：需可核实样本 ≥{rules['performance_score']['min_verified_samples']} 条"
                  f"且出票日 ≥{rules['performance_score']['min_pick_days']} 日；当前 {m['verified_proxy']} 条 / "
                  f"{res['pick_days']} 日。禁止以不足样本评价策略优劣或调参。"]

    lines += ["", "## 三、上周改进任务核验", ""]
    if res["previous_tasks_verification"]:
        for t in res["previous_tasks_verification"]:
            lines.append(f"- [{t['status']}] {t['id']}：{t.get('verification_evidence', '')}")
    else:
        lines.append("- 首周基线，无上周任务。")

    lines += ["", "## 四、本周改进任务单（请在本通道自有目录内落实）", ""]
    if res["new_improvement_tasks"]:
        for t in res["new_improvement_tasks"]:
            lines += [
                f"### P{t['priority']} {t['id']}",
                f"- 问题证据：{t['issue']}",
                f"- 改进动作：{t['action']}",
                f"- 验收标准：{t['acceptance']}",
                f"- 核验键：`{t['verify_key']}`｜完成期限：{rules['improvement_loop']['deadline']}",
                "",
            ]
    else:
        lines.append("- 本周未检出需整改项；保持冻结规则，继续积累样本。")

    if res["anomalies"]:
        lines += ["## 五、档案异常", ""] + [f"- {a}" for a in res["anomalies"]] + [""]
    if excellence:
        ex = excellence["per_channel"].get(ch, {})
        sb = excellence["system_benchmark"]
        lines += ["## 系统对照与优秀准入门槛", "",
                  f"- 系统正式放行基准：可核实 {sb['verified_proxy']} 条，"
                  f"收盘≥4% 命中率 {sb['t1_close_ge_4_rate_pct'] if sb['t1_close_ge_4_rate_pct'] is not None else '—'}%，"
                  f"平均收盘相对参考 {sb['t1_avg_close_return_pct'] if sb['t1_avg_close_return_pct'] is not None else '—'}%。",
                  f"- 本通道累计：可核实 {ex.get('cumulative_verified_samples', 0)} 条、出票日 "
                  f"{ex.get('cumulative_pick_days', 0)} 日、跨 {ex.get('iso_weeks', 0)} 周、"
                  f"命中率 {ex.get('cumulative_hit_rate_pct') if ex.get('cumulative_hit_rate_pct') is not None else '—'}%、"
                  f"平均收盘相对参考 {ex.get('cumulative_avg_return_pct') if ex.get('cumulative_avg_return_pct') is not None else '—'}%。",
                  f"- 相对系统超额：命中率 {ex.get('excess_hit_vs_system_pct') if ex.get('excess_hit_vs_system_pct') is not None else '—'} pct、"
                  f"平均收益 {ex.get('excess_avg_vs_system_pct') if ex.get('excess_avg_vs_system_pct') is not None else '—'} pct。",
                  f"- 优秀判定：**{'达到优秀门槛（提案草案候选）' if ex.get('excellent') else '未达优秀门槛'}**；"
                  "仅部分通道优秀才可起草《系统修正提案》，须人工复核与R5独立审批，禁止自动改系统。", ""]
    lines += [
        "## 口径与边界",
        "- 出票价为盘中快照价，T+1 收益为相对快照价的代理观察，与系统「次日4%」（相对涨停日收盘价）不混比；"
        "T+1最高≥4%不代表可兑现收益。",
        "- 缺失日线或停牌不计入分母、不以0填充；非14:30—15:00生成的尾盘清单留痕但排除统计。",
        "- 本评分仅写入本通道文件夹，不修改系统 `src/`、`config/`、生产出票链路或其他通道目录。",
        "",
        "> " + DISCLAIMER,
    ]
    return "\n".join(lines) + "\n"


def render_summary(results: list[dict], start: str, end: str, rules: dict,
                   excellence: dict | None = None) -> str:
    lines = [
        f"# 四路独立智能体周成绩评分与系统对比汇总（{start}—{end}）",
        "",
        "> " + DISCLAIMER,
        "",
        f"- 评分规则：`AGENT-REVIEW/rules/weekly_scoring_v2.json`（{rules['version']}）",
        "- 过程分每周必评；成绩分仅在可核实样本 ≥5 且出票日 ≥2 时评定，未达标者不给成绩分与综合分。",
        "",
        "| 通道 | 过程分 | 成绩分 | 综合分 | 留痕 | 可核实样本 | T+1收盘≥4% | 改进任务 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        m = r["metrics"]
        pf = r["performance_score"] if r["performance_score"] is not None else "样本不足"
        tot = r["total_score"] if r["total_score"] is not None else "样本不足"
        lines.append(
            f"| {r['channel']} | {r['process_score']} | {pf} | {tot} | {m['selected']} | "
            f"{m['verified_proxy']} | {m['t1_close_ge_4_count']} | {len(r['new_improvement_tasks'])} |"
        )
    if excellence:
        sb = excellence["system_benchmark"]
        lines += ["", "## 与系统正式放行基准对比（统一 T+1 日线代理，全历史累计）", "",
                  f"- 系统基准（`次日4%互查终审` + `涨停股热度三选` 放行清单）：留痕 {sb['selected']} 条，"
                  f"可核实 {sb['verified_proxy']} 条，收盘≥4% 命中率 "
                  f"{sb['t1_close_ge_4_rate_pct'] if sb['t1_close_ge_4_rate_pct'] is not None else '—'}%，"
                  f"平均收盘相对参考 {sb['t1_avg_close_return_pct'] if sb['t1_avg_close_return_pct'] is not None else '—'}%，"
                  f"收盘为正率 {sb['t1_close_positive_rate_pct'] if sb['t1_close_positive_rate_pct'] is not None else '—'}%。",
                  "",
                  "| 通道 | 累计可核实 | 命中率 | 平均收益% | 命中率超额(pct) | 均值超额(pct) | 优秀门槛 |",
                  "|---|---:|---:|---:|---:|---:|---|"]
        for ch, ex in excellence["per_channel"].items():
            f = lambda k: ex.get(k) if ex.get(k) is not None else "—"
            hit_txt = f"{ex['cumulative_hit_rate_pct']}%" if ex.get("cumulative_hit_rate_pct") is not None else "—"
            lines.append(
                f"| {ch} | {ex['cumulative_verified_samples']} | {hit_txt} | "
                f"{f('cumulative_avg_return_pct')} | {f('excess_hit_vs_system_pct')} | "
                f"{f('excess_avg_vs_system_pct')} | {'通过' if ex['excellent'] else '未通过'} |"
            )
        lines += ["", "## 系统修正准入门槛（部分智能体成绩优秀才推进）", "",
                  f"- 触发方式：{excellence['trigger']}｜当前判定：**"
                  f"{'已达优秀，可起草提案草案' if excellence['proposal_eligible'] else '未达优秀'}**",
                  f"- 优秀通道：{' / '.join(excellence['eligible_channels']) if excellence['eligible_channels'] else '暂无'}",
                  f"- 动作：{excellence['on_pass'] if excellence['proposal_eligible'] else excellence['on_fail']}",
                  "- 硬性指标：累计可核实 ≥10 条、出票日 ≥5 日、跨 ≥2 自然周、本周过程分 ≥80、综合分 ≥75、"
                  "累计命中率 ≥35% 且优于系统 ≥5pct、累计平均收益 ≥1.0% 且优于系统 ≥1.0pct、收盘为正率 ≥55%。"]
    lines += ["", "各通道专属评分与改进任务单已写入其自有文件夹：",
              "- `LocModel/weekly/AGENT-REVIEW_<start>_<end>.md`",
              "- `QwenGoStocks/reviews/AGENT-REVIEW_<start>_<end>.md`",
              "- `RaccoonStocks/weekly/AGENT-REVIEW_<start>_<end>.md`",
              "- `finance-select/reports/AGENT-REVIEW_<start>_<end>.md`",
              "", "改进任务按 `AGENT-REVIEW_improvement_tasks.json` 跨周追踪，下周自动以档案证据核验。",
              "", "> " + DISCLAIMER]
    return "\n".join(lines).replace("<start>", start).replace("<end>", end) + "\n"


def write_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main():
    if not SCORING_OUTPUT_ENABLED:
        print(json.dumps({
            "status": "disabled",
            "scoring_output_enabled": False,
            "reason": SCORING_DISABLED_NOTE,
            "authority": "GOV-006 §七 E2（用户已批准停用旧链路成绩判定）",
        }, ensure_ascii=False, indent=2))
        return 0
    parser = argparse.ArgumentParser(description="四路独立智能体每周评分、系统对比与改进督促")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--no-save", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"\d{8}", args.date):
        raise ValueError("日期格式 YYYYMMDD")
    rules = load_json(SCORE_FILE)
    if not isinstance(rules, dict):
        raise ValueError(f"评分规则缺失：{SCORE_FILE}")
    start, end = week_bounds(args.date)
    tr_days = week_trading_days(start, end)
    files = local_price_files()
    records, anomalies = collect_records()
    system_records, sys_anomalies = collect_system_picks()
    anomalies.extend(sys_anomalies)
    records = decorate(records, end, files)
    system_records = decorate(system_records, end, files)
    results = [score_channel(ch, records, anomalies, start, end, rules, tr_days) for ch in CHANNELS]
    excellence = evaluate_excellent_channels(results, records, system_records, rules, end)

    if not args.no_save:
        for res in results:
            ch = res["channel"]
            target = TARGET_DIR[ch]
            report = render_channel_report(res, rules, excellence)
            write_text(target / f"AGENT-REVIEW_{start}_{end}.md", report)
            write_text(target / f"AGENT-REVIEW_{start}_{end}.json",
                       json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            tasks_doc = read_tasks(ch)
            kept = [t for t in tasks_doc["tasks"] if t.get("status") != "completed"]
            for t in res["new_improvement_tasks"]:
                item = dict(t)
                item["week_start"] = start
                item["week_end"] = end
                item["status"] = "open"
                item["created_at"] = end
                if not any(x["id"] == item["id"] for x in kept):
                    kept.append(item)
            kept.sort(key=lambda x: x.get("priority", 9))
            payload = {"channel": ch, "updated_at": end, "tasks": kept}
            write_text(target / "AGENT-REVIEW_improvement_tasks.json",
                       json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        summary = render_summary(results, start, end, rules, excellence)
        write_text(HOME / "weekly" / f"week_{start}_{end}.md", summary)
        write_text(HOME / "weekly" / f"week_{start}_{end}.json",
                   json.dumps({"week_start": start, "week_end": end, "scoring_version": rules["version"],
                               "results": [{k: v for k, v in r.items() if k != "week_records"} for r in results],
                               "excellence": excellence, "anomalies": anomalies},
                              ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({
        "week_start": start, "week_end": end,
        "results": [{"channel": r["channel"], "process_score": r["process_score"],
                     "performance_score": r["performance_score"], "total_score": r["total_score"],
                     "verified_proxy": r["metrics"]["verified_proxy"],
                     "new_tasks": len(r["new_improvement_tasks"])} for r in results],
        "proposal_eligible": excellence["proposal_eligible"],
        "eligible_channels": excellence["eligible_channels"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
