"""四路独立智能体 + 主系统正式出票统一每日复盘（只读观察层）。

读取 LocModel / QwenGoStocks / RaccoonStocks / finance-select 的原始出票留痕，
以及主系统「次日4%互查终审」与「涨停股热度三选」正式放行清单；
用本地 Tushare 日线做统一的 T+1 代理验证，输出每日复盘、系统对比与成熟度闸门判定。
不修改任何独立智能体目录，不修改 src/ 或 config/，不自动调参。
"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "AGENT-REVIEW"
RAW = ROOT / "var/factor_cache/raw"
CALENDAR = ROOT / "var/trading_calendar.json"
GATE_FILE = HOME / "rules/maturity_gate_v2.json"
CHANNELS = ("LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select")
SYSTEM_LABEL = "SYSTEM(主系统)"
DISCLAIMER = (
    "仅为研究复盘与只读对照；出票价为盘中快照价或开盘价，不是实际成交价，"
    "T+1最高涨幅不是可兑现收益，不构成投资建议。"
    "仅当部分智能体达到成熟度优秀门槛时才可产出《系统修正提案》草案，且须人工复核与R5独立审批。"
)

# GOV-006 §七 E2（已批准）：四路正式成绩/排名/优秀门槛判定的唯一出口 =
# 主系统复盘智能体（src/experiment）。本脚本「成绩判定/优秀门槛」输出停用，
# 只保留出票归集与 T+1 代理明细（数据采集）。改 True 即恢复旧判定，须重新报批。
SCORING_OUTPUT_ENABLED = False
SCORING_DISABLED_NOTE = (
    "成绩判定与优秀门槛输出已按 GOV-006 §七 E2 停用：正式成绩、排名与异常判定"
    "唯一出口为主系统复盘智能体（`src/experiment`）发布的复盘日报/周报/月报。"
    "本节保留数据采集与留痕，不再产出排名或门槛结论。"
)


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def safe_num(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def as_day(value) -> str:
    return str(value or "").replace("-", "")[:8]


def run_day(value) -> str:
    """从 ISO 时间串取本地运行日；无时区换算，避免 tzdata 依赖。"""
    return as_day(value)


def clock_of(value) -> str:
    m = re.search(r"[T ](\d{2}):(\d{2})", str(value or ""))
    return f"{m.group(1)}:{m.group(2)}" if m else ""


def off_window(clock: str, mode: str) -> bool:
    """盘中运行窗口：早盘 09:15—11:35，尾盘 14:25—15:05。"""
    if not clock:
        return False
    return not (("09:15" <= clock <= "11:35") if mode == "morning" else ("14:25" <= clock <= "15:05"))


def calendar_days() -> set[str]:
    cal = load_json(CALENDAR)
    if not isinstance(cal, dict):
        return set()
    days = set()
    for year_block in cal.values():
        if isinstance(year_block, dict):
            for key in year_block:
                if re.fullmatch(r"\d{8}", str(key)):
                    days.add(str(key))
        elif isinstance(year_block, list):
            for key in year_block:
                if re.fullmatch(r"\d{8}", str(key)):
                    days.add(str(key))
    return days


def local_price_files() -> dict[str, Path]:
    if not RAW.exists():
        return {}
    return {p.stem: p for p in RAW.glob("????????.parquet") if re.fullmatch(r"\d{8}", p.stem)}


def day_prices(path: Path, codes: set[str]) -> dict[str, dict]:
    import pandas as pd

    frame = pd.read_parquet(path, columns=["ts_code", "trade_date", "open", "high", "low", "close"])
    frame["code"] = frame["ts_code"].astype(str).str.split(".").str[0]
    rows = frame[frame["code"].isin(codes)]
    if rows["code"].duplicated().any():
        raise ValueError(f"同日行情代码重复，停止计算：{path.name}")
    if not rows.empty and set(rows["trade_date"].astype(str)) != {path.stem}:
        raise ValueError(f"行情文件交易日与文件名不符，停止计算：{path.name}")
    return {
        r["code"]: {k: round(safe_num(r[k]), 2) if safe_num(r[k]) is not None else None
                    for k in ("open", "high", "low", "close")}
        for r in rows.to_dict("records")
    }


def clean_pct(value):
    v = round(value, 2)
    return 0.0 if v == 0 else v


def make_record(channel, pick_date, mode, rank, code, name, price, score, source, run_at, selection_rule):
    return {
        "channel": channel,
        "pick_date": pick_date,
        "mode": mode,
        "rank": rank,
        "code": code,
        "name": name,
        "reference_price": price,
        "score": score,
        "source_run": str(source.relative_to(ROOT)).replace("\\", "/"),
        "run_at": run_at,
        "selection_rule": selection_rule,
        "timing_warning": None,
        "exclude_from_stats": False,
    }


def mark_off_window(rec, mode: str):
    clock = clock_of(rec.get("run_at"))
    if off_window(clock, mode):
        rec["timing_warning"] = f"档案于 {clock} 生成（非{mode}盘中窗口），留痕但不计入成绩分母"
        rec["exclude_from_stats"] = True
    return rec


def collect_records() -> tuple[list[dict], list[str]]:
    records: list[dict] = []
    anomalies: list[str] = []
    seen = set()

    def add(rec):
        key = (rec["channel"], rec["pick_date"], rec["mode"], rec["code"])
        if key in seen:
            anomalies.append(f"重复推荐记录，已去重：{key}")
            return
        if not re.fullmatch(r"\d{6}", str(rec["code"])):
            anomalies.append(f"非6位代码已跳过：{rec['source_run']} {rec['code']}")
            return
        if rec["reference_price"] is None or rec["reference_price"] <= 0:
            anomalies.append(f"参考价无效已跳过：{rec['source_run']} {rec['code']}")
            return
        seen.add(key)
        records.append(rec)

    # 1. LocModel 早盘 9:27
    loc_picks = ROOT / "LocModel/picks"
    if loc_picks.exists():
        for path in sorted(loc_picks.glob("*_927.json")):
            payload = load_json(path)
            if not isinstance(payload, dict):
                anomalies.append(f"LocModel 档案无法解析：{path.name}")
                continue
            generated = payload.get("generated_at")
            actual_day = run_day(generated)
            base_day = as_day(payload.get("base_date"))
            if not re.fullmatch(r"\d{8}", actual_day):
                anomalies.append(f"LocModel 缺运行日，档案跳过：{path.name}")
                continue
            if base_day and base_day != path.stem[:8]:
                anomalies.append(f"LocModel base_date 与文件名不符：{path.name}")
            if path.stem[:8] != actual_day:
                anomalies.append(
                    f"LocModel 文件名沿用基准日 {path.stem[:8]}，实际运行日 {actual_day}（按运行日归属）"
                )
            picks = payload.get("picks") or []
            top = sorted(picks, key=lambda x: safe_num(x.get("rank")) or 999)[:3]
            for rank, row in enumerate(top, 1):
                code = str(row.get("ts_code") or row.get("code") or "").split(".")[0]
                add(mark_off_window(make_record(
                    "LocModel", actual_day, "morning", rank, code, row.get("name"),
                    safe_num(row.get("now") or row.get("price") or row.get("ref_price")),
                    safe_num(row.get("score")),
                    path, generated, "9:27竞价评分TOP3（按generated_at归属运行日）",
                ), "morning"))

    # 1b. LocModel 正式尾盘出票 tail_picks/<day>_1430.json（v1.1 起）
    loc_tail_picks = ROOT / "LocModel/tail_picks"
    tail_pick_days = set()
    if loc_tail_picks.exists():
        for path in sorted(loc_tail_picks.glob("*_1430.json")):
            payload = load_json(path)
            if not isinstance(payload, dict):
                anomalies.append(f"LocModel 正式尾盘档案无法解析：{path.name}")
                continue
            generated = payload.get("generated_at")
            actual_day = run_day(generated) or as_day(payload.get("trade_date"))
            if not re.fullmatch(r"\d{8}", actual_day):
                anomalies.append(f"LocModel 尾盘缺运行日：{path.name}")
                continue
            tail_pick_days.add(actual_day)
            for rank, row in enumerate((payload.get("picks") or [])[:3], 1):
                code = str(row.get("ts_code") or row.get("code") or "").split(".")[0]
                add(mark_off_window(make_record(
                    "LocModel", actual_day, "tail", rank, code, row.get("name"),
                    safe_num(row.get("price") or row.get("now") or row.get("ref_price")),
                    safe_num(row.get("score")),
                    path, generated, "14:30正式尾盘出票TOP3",
                ), "tail"))

    # 1c. LocModel 旧尾盘候选池：仅在没有同日正式 tail_picks 档案时作为历史留痕读取
    loc_pool = ROOT / "LocModel/pool"
    if loc_pool.exists():
        for path in sorted(loc_pool.glob("candidates_*.json")):
            payload = load_json(path)
            if not isinstance(payload, dict):
                continue
            actual_day = run_day(payload.get("generated_at")) or as_day(payload.get("date"))
            if actual_day in tail_pick_days:
                continue
            if not re.fullmatch(r"\d{8}", actual_day) or actual_day != as_day(payload.get("date")):
                anomalies.append(f"LocModel 尾盘候选运行日与date不符：{path.name}")
            cands = (payload.get("candidates") or [])[:3]
            gen_str = str(payload.get("generated_at") or "")
            clock = clock_of(gen_str)
            late_generated = bool(clock and (clock < "14:30" or clock > "15:00"))
            for rank, row in enumerate(cands, 1):
                rec = make_record(
                    "LocModel", actual_day, "tail", rank, str(row.get("code")), row.get("name"),
                    safe_num(row.get("price")), safe_num(row.get("score")), path,
                    payload.get("generated_at"), "历史尾盘活股池候选清单TOP3（原序）",
                )
                if late_generated:
                    rec["timing_warning"] = f"清单于 {clock} 生成（非14:30—15:00盘中窗口），不计入胜率分母"
                    rec["exclude_from_stats"] = True
                add(rec)
            if late_generated and cands:
                anomalies.append(f"LocModel 尾盘清单时点异常，已排除统计：{path.name} {clock}")

    # 2 & 3. QwenGoStocks / RaccoonStocks：runs/<YYYYMMDD>_<mode>.json
    for channel in ("QwenGoStocks", "RaccoonStocks"):
        runs = ROOT / channel / "runs"
        if not runs.exists():
            continue
        for path in sorted(runs.glob("*.json")):
            match = re.fullmatch(r"(\d{8})_(morning|tail)\.json", path.name)
            if not match:
                continue
            day, mode = match.group(1), match.group(2)
            payload = load_json(path)
            if not isinstance(payload, dict):
                anomalies.append(f"{channel} 档案无法解析：{path.name}")
                continue
            if as_day(payload.get("date")) != day or payload.get("mode") != mode:
                anomalies.append(f"{channel} 档案日期/模式与文件名不符：{path.name}")
            for rank, row in enumerate(payload.get("picks") or [], 1):
                add(mark_off_window(make_record(
                    channel, day, mode, rank, str(row.get("code")), row.get("name"),
                    safe_num(row.get("price")), safe_num(row.get("score")), path,
                    payload.get("run_at"), f"{channel} {mode} 原始出票",
                ), mode))

    # 4. finance-select：data/picks/<YYYYMMDD>_<0927|1430>.json（千问Go新独立入口）
    fs_picks = ROOT / "finance-select/data/picks"
    if fs_picks.exists():
        for path in sorted(fs_picks.glob("*.json")):
            match = re.fullmatch(r"(\d{8})_(0927|1430)", path.stem)
            if not match:
                continue
            day, slot = match.group(1), match.group(2)
            mode = "morning" if slot == "0927" else "tail"
            payload = load_json(path)
            if not isinstance(payload, dict):
                anomalies.append(f"finance-select 档案无法解析：{path.name}")
                continue
            if as_day(payload.get("day")) != day:
                anomalies.append(f"finance-select 档案日期与文件名不符：{path.name}")
            # 档案本身无运行时刻，从对应报告首部「生成 YYYY-MM-DD HH:MM:SS」读取
            report = ROOT / "finance-select/reports" / f"选股_{day}_{slot}.md"
            head = report.read_text(encoding="utf-8")[:600] if report.exists() else ""
            gm = re.search(r"生成\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", head)
            run_at = gm.group(1) if gm else None
            for rank, row in enumerate((payload.get("picks") or [])[:3], 1):
                code = str(row.get("ts_code") or row.get("code") or "").split(".")[0]
                add(mark_off_window(make_record(
                    "finance-select", day, mode, rank, code, row.get("name"),
                    safe_num(row.get("buy_price") or row.get("price")), safe_num(row.get("score")),
                    path, run_at, f"finance-select {slot} 低开/尾盘池独立出票",
                ), mode))
    return records, anomalies


def collect_system_picks() -> tuple[list[dict], list[str]]:
    """解析主系统正式放行清单，纳入统一 T+1 日线代理基准。"""
    records: list[dict] = []
    anomalies: list[str] = []
    seen = set()
    configs = (
        ("gain4", ROOT / "output/次日4%互查终审_<DAY>.md", "一、放行清单", (1, 2, 3), "系统次日4%终审放行（参考价=T日收盘）"),
        ("hot3", ROOT / "output/涨停股热度三选_<DAY>.md", "一、放行清单", (0, 1, 3), "系统09:30热度三选放行（参考价=09:30现价）"),
    )
    for mode, templ, section, cols, rule in configs:
        for path in sorted((ROOT / "output").glob(templ.name.replace("<DAY>", "????????"))):
            day = re.search(r"(\d{8})\.md$", path.name)
            if not day:
                continue
            day = day.group(1)
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                anomalies.append(f"系统基准报告无法读取：{path.name}")
                continue
            start = text.find("## " + section)
            if start < 0:
                anomalies.append(f"系统基准报告缺少「{section}」：{path.name}")
                continue
            body = text[start:]
            end = body.find("\n## ", 1)
            if end > 0:
                body = body[:end]
            for line in body.splitlines():
                if not line.strip().startswith("|"):
                    continue
                parts = [p.strip() for p in line.strip().strip("|").split("|")]
                if max(cols) >= len(parts) or not re.fullmatch(r"\d{6}", parts[cols[0]]):
                    continue
                code = parts[cols[0]]
                price = safe_num(re.sub(r"[^\d.]", "", parts[cols[2]]))
                if price is None or price <= 0:
                    continue
                key = (SYSTEM_LABEL, day, mode, code)
                if key in seen:
                    continue
                seen.add(key)
                records.append(make_record(
                    SYSTEM_LABEL, day, mode, len([x for x in records if x["channel"] == SYSTEM_LABEL and x["mode"] == mode]) + 1,
                    code, parts[cols[1]], price, None, path, f"{day} 15:51" if mode == "gain4" else f"{day} 09:34", rule,
                ))
    return records, anomalies


def decorate(records: list[dict], upto: str, files: dict[str, Path]) -> list[dict]:
    days = sorted(d for d in files if d <= upto)
    jobs: dict[str, set[str]] = {}
    for r in records:
        future = next((d for d in days if d > r["pick_date"]), None)
        r["t1_date"] = future
        r["status"] = "awaiting_t1" if future is None else "pending_quote"
        for key in ("t1_close_return_pct", "t1_high_reach_pct", "t1_open", "t1_high", "t1_low", "t1_close"):
            r[key] = None
        if future:
            jobs.setdefault(future, set()).add(r["code"])
    prices = {d: day_prices(files[d], codes) for d, codes in jobs.items()}
    for r in records:
        d = r["t1_date"]
        if not d:
            continue
        quote = prices[d].get(r["code"])
        if not quote or quote["close"] is None or quote["high"] is None:
            r["status"] = "unverified_missing_quote"
            continue
        if quote["close"] <= 0 or quote["high"] < quote["close"]:
            r["status"] = "unverified_invalid_quote"
            continue
        r["status"] = "verified_proxy"
        r["t1_close_return_pct"] = clean_pct((quote["close"] / r["reference_price"] - 1) * 100)
        r["t1_high_reach_pct"] = clean_pct((quote["high"] / r["reference_price"] - 1) * 100)
        for k in ("open", "high", "low", "close"):
            r[f"t1_{k}"] = quote[k]
    return records


def aggregate(records: list[dict]) -> dict:
    eligible = [r for r in records if not r.get("exclude_from_stats")]
    valid = [r for r in eligible if r["status"] == "verified_proxy"]
    close_hit = sum(r["t1_close_return_pct"] >= 4 for r in valid)
    high_hit = sum(r["t1_high_reach_pct"] >= 4 for r in valid)
    positive = sum(r["t1_close_return_pct"] > 0 for r in valid)
    return {
        "selected": len(records),
        "excluded_timing": len(records) - len(eligible),
        "verified_proxy": len(valid),
        "awaiting_or_unverified": len(eligible) - len(valid),
        "t1_close_ge_4_count": close_hit,
        "t1_high_ge_4_count": high_hit,
        "t1_close_positive_count": positive,
        "t1_close_ge_4_rate_pct": round(close_hit / len(valid) * 100, 2) if valid else None,
        "t1_high_ge_4_rate_pct": round(high_hit / len(valid) * 100, 2) if valid else None,
        "t1_close_positive_rate_pct": round(positive / len(valid) * 100, 2) if valid else None,
        "t1_avg_close_return_pct": round(sum(r["t1_close_return_pct"] for r in valid) / len(valid), 2) if valid else None,
    }


def maturity(records: list[dict], system_records: list[dict], gate: dict) -> dict:
    """v2：部分智能体成绩优秀即可进入《系统修正提案》草案准备（仍须人工/R5审批）。"""
    ex = gate["excellence"]
    sys_agg = aggregate(system_records)
    sys_hit = sys_agg["t1_close_ge_4_rate_pct"]
    sys_avg = sys_agg["t1_avg_close_return_pct"]
    per_channel = {}
    excellent = []
    all_pick_days = set()
    all_verified = 0
    for ch in CHANNELS:
        sub = [r for r in records if r["channel"] == ch and not r.get("exclude_from_stats")]
        days = sorted({r["pick_date"] for r in sub})
        valid = [r for r in sub if r["status"] == "verified_proxy"]
        weeks = {date(int(d[:4]), int(d[4:6]), int(d[6:8])).isocalendar()[:2] for d in days}
        a = aggregate(sub)
        all_pick_days.update(days)
        all_verified += len(valid)
        hit, avg, pos = a["t1_close_ge_4_rate_pct"], a["t1_avg_close_return_pct"], a["t1_close_positive_rate_pct"]
        excess_hit = round(hit - sys_hit, 2) if hit is not None and sys_hit is not None else None
        excess_avg = round(avg - sys_avg, 2) if avg is not None and sys_avg is not None else None
        checks = {
            "samples": len(valid) >= ex["min_verified_samples"],
            "pick_days": len(days) >= ex["min_pick_days"],
            "iso_weeks": len(weeks) >= ex["min_iso_weeks"],
            "hit_rate_abs": hit is not None and hit >= ex["min_close_ge_4_rate_pct"],
            "avg_return_abs": avg is not None and avg >= ex["min_avg_close_return_pct"],
            "positive_rate": pos is not None and pos >= ex["min_positive_rate_pct"],
            "excess_hit_vs_system": excess_hit is not None and excess_hit >= ex["min_excess_vs_system_hit_pct"],
            "excess_avg_vs_system": excess_avg is not None and excess_avg >= ex["min_excess_vs_system_avg_pct"],
        }
        data_ok = all(checks.values())
        if data_ok:
            excellent.append(ch)
        per_channel[ch] = {
            "pick_days": len(days), "verified_samples": len(valid), "iso_weeks": len(weeks),
            "t1_close_ge_4_rate_pct": hit, "t1_avg_close_return_pct": avg,
            "t1_close_positive_rate_pct": pos,
            "excess_hit_vs_system_pct": excess_hit, "excess_avg_vs_system_pct": excess_avg,
            "checks": checks, "data_excellent": data_ok,
        }
    all_weeks = {date(int(d[:4]), int(d[4:6]), int(d[6:8])).isocalendar()[:2] for d in all_pick_days}
    ready = gate["trigger"] == "any_channel_excellent" and bool(excellent)
    return {
        "gate_version": gate["version"],
        "trigger": gate["trigger"],
        "ready_for_system_proposal": ready,
        "excellent_channels": excellent,
        "system_benchmark": sys_agg,
        "checks": {"any_channel_excellent": bool(excellent)},
        "totals": {"pick_days_union": len(all_pick_days), "verified_samples": all_verified,
                   "iso_weeks": len(all_weeks)},
        "per_channel": per_channel,
        "action": "数据门槛已达优秀：可起草《系统修正提案》，叠加周过程分≥80并交人工复核与R5独立审批；禁止自动改系统"
                  if ready else "仅统计四路结果、系统对比、样本缺口与改进任务；禁止调参或修正系统",
    }


def render_daily(day: str, out: dict) -> str:
    summary = out["summary"]
    mat = out["maturity"]
    sys_agg = out["system_summary"]
    lines = [
        f"# 四路独立智能体 + 主系统对照每日复盘（{day}）",
        "",
        "> " + DISCLAIMER,
        "",
        f"- 运行时点：{out['generated_at']}｜本地日线覆盖至：{out['data_latest'] or '无'}",
        f"- 覆盖通道：{' / '.join(CHANNELS)}｜系统基准：{' / '.join(out['system_benchmarks_used'])}",
        f"- 当日四路出票记录：{len(out['today_records'])} 条｜历史与当日累计：{summary['selected']} 条，"
        f"可核实 T+1 代理样本 {summary['verified_proxy']} 条",
    ]
    if not SCORING_OUTPUT_ENABLED:
        lines += ["", "> " + SCORING_DISABLED_NOTE]
    lines += [
        "",
        "## 一、四路通道当日状态",
        "",
        "| 通道 | 早盘出票 | 尾盘出票 | 当日状态说明 |",
        "|---|---:|---:|---|",
    ]
    for ch in CHANNELS:
        mr = [r for r in out["today_records"] if r["channel"] == ch and r["mode"] == "morning"]
        tr = [r for r in out["today_records"] if r["channel"] == ch and r["mode"] == "tail"]
        note = out["channel_notes"].get(ch, "无当日出票留痕")
        lines.append(f"| {ch} | {len(mr)} | {len(tr)} | {note} |")

    lines += ["", "## 二、系统正式出票基准（当日）", "",
              "| 系统基准 | 放行/留痕数 | 参考价口径 | 来源 |", "|---|---:|---|---|"]
    for name, key in (("次日4%终审放行", "gain4"), ("09:30热度三选放行", "hot3")):
        rows = [r for r in out["today_system_records"] if r["mode"] == key]
        ref = "T日收盘价" if key == "gain4" else "09:30盘中现价"
        src = rows[0]["source_run"] if rows else "当日无放行档案"
        lines.append(f"| {name} | {len(rows)} | {ref} | {src} |")
    lines += ["- 尾盘降级候选（如 `output/尾盘选股_<日>.md`）在核对清单保留为 0 时属降级留痕，"
              "不作为正式放行、不计入系统基准分母。",
              "- 系统报告解析异常已在文末「档案异常与口径提示」逐条列出，缺失日期不填 0。"]

    lines += ["", "## 三、四路 vs 系统统一 T+1 代理对比（全历史可核实样本）", "",
              "统一公式：`(T+1收盘 / T日参考价 - 1) × 100`；系统基准为正式放行票的合并口径。"
              "四路参考价与各系统口径不完全相同，超额仅作方向性证据。", "",
              "| 通道/基准 | 留痕 | 可核实 | 收盘≥4% | 命中率 | 平均收盘相对参考% | 收盘>0率 | 命中率超额(pct) | 平均收益超额(pct) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    sys_hit, sys_avg = sys_agg["t1_close_ge_4_rate_pct"], sys_agg["t1_avg_close_return_pct"]
    pct = lambda v: f"{v}%" if v is not None else "—"
    for ch in CHANNELS + (SYSTEM_LABEL,):
        s = out["per_channel_summary"][ch] if ch != SYSTEM_LABEL else sys_agg
        hit, avg, pos = s["t1_close_ge_4_rate_pct"], s["t1_avg_close_return_pct"], s["t1_close_positive_rate_pct"]
        eh = f"{round(hit - sys_hit, 2):+}" if ch != SYSTEM_LABEL and hit is not None and sys_hit is not None else "—"
        ea = f"{round(avg - sys_avg, 2):+}" if ch != SYSTEM_LABEL and avg is not None and sys_avg is not None else "—"
        lines.append(
            f"| {ch} | {s['selected']} | {s['verified_proxy']} | {s['t1_close_ge_4_count']} | "
            f"{pct(hit)} | {avg if avg is not None else '—'} | {pct(pos)} | {eh} | {ea} |"
        )

    lines += ["", "## 四、当日出票明细（快照价口径）", "",
              "| 通道/模式 | 排名 | 代码 名称 | 快照价 | 研究分 | 运行日 | T+1交易日 | 验证状态 | 口径提示 |",
              "|---|---:|---|---:|---:|---|---|---|---|"]
    for r in out["today_records"]:
        lines.append(
            f"| {r['channel']}/{r['mode']} | {r['rank']} | {r['code']} {r['name'] or ''} | "
            f"{r['reference_price']} | {r['score'] if r['score'] is not None else '—'} | "
            f"{r['pick_date']} | {r['t1_date'] or '待数据'} | {r['status']} | "
            f"{r['timing_warning'] or '—'} |"
        )
    if not out["today_records"]:
        lines.append("| — | — | 当日无出票 | — | — | — | — | — | — |")

    lines += ["", "## 五、全部 T+1 代理表现明细（含四路与系统；标注是否计入分母）", "",
              "| 通道/模式 | 推荐日 | 代码 名称 | 参考价 | T+1日 | T+1收盘 | 收盘相对参考% | 最高相对参考% | 计入分母 | 口径提示 |",
              "|---|---|---|---:|---|---:|---:|---:|---|---|"]
    verified = [r for r in out["all_records"] + out["all_system_records"] if r["status"] == "verified_proxy"]
    for r in verified:
        lines.append(
            f"| {r['channel']}/{r['mode']} | {r['pick_date']} | {r['code']} {r['name'] or ''} | "
            f"{r['reference_price']} | {r['t1_date']} | {r['t1_close']} | "
            f"{r['t1_close_return_pct']} | {r['t1_high_reach_pct']} | "
            f"{'否' if r.get('exclude_from_stats') else '是'} | {r['timing_warning'] or '—'} |"
        )
    if not verified:
        lines.append("| — | — | 暂无可核实样本 | — | — | — | — | — | — | — |")

    lines += ["", "## 六、优秀准入门槛（部分智能体成绩优秀后才讨论修正系统）", ""]
    if not SCORING_OUTPUT_ENABLED:
        lines += ["- 已停用；正式成绩、排名与异常判定见主系统复盘智能体（`src/experiment`）发布的复盘日报。", ""]
    else:
        lines += [f"- 闸门版本：{mat['gate_version']}｜触发方式：{mat['trigger']}｜"
                  f"当前判定：**{'数据门槛已达优秀' if mat['ready_for_system_proposal'] else '未达优秀'}**",
                  f"- 动作：{mat['action']}",
                  f"- 优秀通道：{' / '.join(mat['excellent_channels']) if mat['excellent_channels'] else '暂无'}",
                  "", "| 通道 | 出票日 | 可核实样本 | 自然周 | 命中率 | 平均收益% | 命中率超额 | 均值超额 | 数据门槛 |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
        for ch in CHANNELS:
            v = mat["per_channel"][ch]
            lines.append(
                f"| {ch} | {v['pick_days']} | {v['verified_samples']} | {v['iso_weeks']} | "
                f"{pct(v['t1_close_ge_4_rate_pct'])} | {v['t1_avg_close_return_pct'] if v['t1_avg_close_return_pct'] is not None else '—'} | "
                f"{v['excess_hit_vs_system_pct'] if v['excess_hit_vs_system_pct'] is not None else '—'} | "
                f"{v['excess_avg_vs_system_pct'] if v['excess_avg_vs_system_pct'] is not None else '—'} | "
                f"{'通过' if v['data_excellent'] else '未通过'} |"
            )
        lines += ["", "门槛细则：可核实样本 ≥10、独立出票日 ≥5、跨 ≥2 自然周、收盘≥4% 命中率 ≥35%、"
                  "平均收盘相对参考 ≥1.0%、收盘为正率 ≥55%、命中率与平均收益分别优于系统基准 ≥5pct 与 ≥1.0pct；"
                  "周评分过程分 ≥80 由 `weekly_score.py` 复核。达标也仅产出提案草案，须人工复核与 R5 独立审批。"]

    lines += ["", "## 七、口径与数据缺口", "",
              "- 四路出票价为各自盘中快照价、竞价价或开盘价，系统 `gain4` 参考价为 T 日收盘价，"
              "系统 `hot3` 参考价为 09:30 现价；统一 T+1 日线代理仅作同窗口横向对照，不混比绝对收益。",
              "- T+1 取推荐运行日之后首个本地日线缓存交易日；日线未落盘记 `awaiting_t1`，"
              "停牌或行情缺失记 `unverified_missing_quote`，均不计入分母、不以 0 填充。",
              "- 非盘中窗口生成或凌晨补算的档案保留留痕但标记 `exclude_from_stats`，"
              "不计入胜率分母与优秀门槛样本；LocModel 9:27 历史档案按 `generated_at` 归属运行日。",
              "- `finance-select` 为千问Go独立选股新入口，与 `QwenGoStocks` 旧入口按时点并存留痕，"
              "不重复计同一交易时点的同一票；历史档案按各自目录原样归集。",
              "- 四路均为只读观察，未修改 `src/`、`config/`、各独立智能体规则与生产出票链路。"]
    if out["anomalies"]:
        lines += ["", "### 档案异常与口径提示", ""] + [f"- {a}" for a in out["anomalies"]]
    lines += ["", "> " + DISCLAIMER]
    return "\n".join(lines) + "\n"


def build(day: str) -> dict:
    gate = load_json(GATE_FILE)
    if not isinstance(gate, dict):
        raise ValueError(f"成熟度闸门规则缺失：{GATE_FILE}")
    files = local_price_files()
    records, anomalies = collect_records()
    system_records, sys_anomalies = collect_system_picks()
    anomalies.extend(sys_anomalies)
    records = decorate(records, day, files)
    system_records = decorate(system_records, day, files)
    today = [r for r in records if r["pick_date"] == day]
    today_system = [r for r in system_records if r["pick_date"] == day]
    per_channel_summary = {ch: aggregate([r for r in records if r["channel"] == ch]) for ch in CHANNELS}
    per_channel_summary[SYSTEM_LABEL] = aggregate(system_records)

    channel_notes = {}
    for ch in CHANNELS:
        mr = [r for r in today if r["channel"] == ch and r["mode"] == "morning"]
        tr = [r for r in today if r["channel"] == ch and r["mode"] == "tail"]
        parts = []
        if ch == "LocModel":
            p = ROOT / "LocModel/tail_picks" / f"{day}_1430.json"
            payload = load_json(p) if p.exists() else None
            if isinstance(payload, dict):
                parts.append(f"正式尾盘档案{len(payload.get('picks') or [])}只（{payload.get('note') or '—'}）")
            parts.append("早盘TOP3按generated_at归属")
        elif ch == "finance-select":
            for slot, mode in (("0927", "morning"), ("1430", "tail")):
                p = ROOT / "finance-select/data/picks" / f"{day}_{slot}.json"
                payload = load_json(p) if p.exists() else None
                if isinstance(payload, dict):
                    parts.append(f"{slot}={len(payload.get('picks') or [])}只"
                                 + (f"（{payload.get('regime', {}).get('level', '—')}）"
                                    if isinstance(payload.get("regime"), dict) else ""))
            fs_today = [r for r in today if r["channel"] == ch]
            if fs_today and all(r.get("exclude_from_stats") for r in fs_today):
                parts.append("非盘中窗口补算，已排除统计")
        else:
            for mode in ("morning", "tail"):
                p = ROOT / ch / "runs" / f"{day}_{mode}.json"
                payload = load_json(p)
                if isinstance(payload, dict):
                    parts.append(
                        f"{mode}={payload.get('status')}" +
                        (f"（缺口：{'；'.join(payload.get('gaps') or [])}）" if payload.get("gaps") else "")
                    )
        if not mr and not tr and not parts:
            parts.append("未发现当日出票档案或尾盘尚未到点")
        channel_notes[ch] = "｜".join(parts)

    return {
        "date": day,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data_latest": max((d for d in files if d <= day), default=None),
        "channels": list(CHANNELS),
        "system_benchmarks_used": [b["id"] for b in gate.get("system_benchmarks", [])],
        "today_records": today,
        "all_records": records,
        "today_system_records": today_system,
        "all_system_records": system_records,
        "per_channel_summary": per_channel_summary,
        "summary": aggregate(records),
        "system_summary": aggregate(system_records),
        "maturity": maturity(records, system_records, gate),
        "channel_notes": channel_notes,
        "anomalies": anomalies,
        "disclaimer": DISCLAIMER,
    }


def main():
    parser = argparse.ArgumentParser(description="四路独立智能体 + 主系统对照每日复盘（只读）")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--no-save", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"\d{8}", args.date):
        raise ValueError("日期格式 YYYYMMDD")
    out = build(args.date)
    report = render_daily(args.date, out)
    if not args.no_save:
        daily_dir = HOME / "daily"
        daily_dir.mkdir(parents=True, exist_ok=True)
        (daily_dir / f"{args.date}.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (daily_dir / f"{args.date}.md").write_text(report, encoding="utf-8")
    print(json.dumps({
        "date": args.date,
        "data_latest": out["data_latest"],
        "today_records": len(out["today_records"]),
        "today_system_records": len(out["today_system_records"]),
        "summary": out["summary"],
        "system_summary": out["system_summary"],
        # GOV-006 §七 E2：成绩判定已停用，不再对外给出门槛结论
        "scoring_output_enabled": SCORING_OUTPUT_ENABLED,
        "excellent_channels": out["maturity"]["excellent_channels"] if SCORING_OUTPUT_ENABLED else [],
        "ready_for_system_proposal": out["maturity"]["ready_for_system_proposal"] if SCORING_OUTPUT_ENABLED else False,
        "report": str((HOME / "daily" / f"{args.date}.md").relative_to(ROOT)).replace("\\", "/"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
