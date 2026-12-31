"""独立选股台账：只读原始出票与日线，生成每日复盘和每周汇总。"""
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
RAW = ROOT / "var/factor_cache/raw"
TZ = ZoneInfo("Asia/Shanghai")
DISCLAIMER = "仅为研究复盘；快照价不是实际成交价，最高涨幅不是可兑现收益，不构成投资建议。"


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def safe_num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def as_day(s):
    return str(s or "").replace("-", "")[:8]


def trading_files():
    files = {p.stem: p for p in RAW.glob("????????.parquet") if re.fullmatch(r"\d{8}", p.stem)}
    quote_dir = HOME / "data/quotes"
    if quote_dir.exists():
        for path in quote_dir.glob("????????.json"):
            if re.fullmatch(r"\d{8}", path.stem):
                # 连接器取回的日线优先；缺失代码仍可由本地面板补齐。
                files[path.stem] = path
    return files


def next_trade_day(day):
    calendar = read_json(ROOT / "var/trading_calendar.json")
    if not isinstance(calendar, dict):
        return None
    trading = sorted(d for year in calendar.values() if isinstance(year, dict)
                     for d, opened in year.items()
                     if re.fullmatch(r"\d{8}", d) and opened == 1 and d > day)
    return trading[0] if trading else None


def day_prices(path, codes):
    import pandas as pd
    day = path.stem

    def from_frame(frame, label):
        if frame.empty or set(frame["trade_date"].astype(str)) != {day}:
            raise ValueError(f"日线面板为空或交易日与文件名不符：{label}")
        if frame["ts_code"].duplicated().any():
            raise ValueError(f"日线面板代码重复：{label}")
        frame = frame.copy()
        frame["code"] = frame["ts_code"].astype(str).str.split(".").str[0]
        rows = frame[frame["code"].isin(codes)]
        if rows["code"].duplicated().any():
            raise ValueError("同日股票代码重复，停止计算")
        return {r["code"]: {k: safe_num(r[k]) for k in ("open", "high", "low", "close")}
                for r in rows.to_dict("records")}

    records = {}
    if path.suffix == ".json":
        payload = read_json(path)
        rows = payload.get("rows") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"连接器日线文件为空或结构错误：{path.name}")
        frame = pd.DataFrame(rows)
        missing = {"ts_code", "trade_date", "open", "high", "low", "close"} - set(frame.columns)
        if missing:
            raise ValueError(f"连接器日线缺少字段：{sorted(missing)}")
        records.update(from_frame(frame, path.name))
        local = RAW / f"{day}.parquet"
        if local.exists():
            try:
                local_frame = pd.read_parquet(local, columns=["ts_code", "trade_date", "open", "high", "low", "close"])
                for code, quote in from_frame(local_frame, local.name).items():
                    records.setdefault(code, quote)
            except (OSError, ValueError):
                pass
        return records

    frame = pd.read_parquet(path, columns=["ts_code", "trade_date", "open", "high", "low", "close"])
    return from_frame(frame, path.name)


def entries():
    records = []
    seen = set()
    for path in sorted((HOME / "runs").glob("*.json")):
        match = re.fullmatch(r"(\d{8})_(morning|tail)\.json", path.name)
        if not match:
            continue
        payload = read_json(path)
        if not isinstance(payload, dict) or payload.get("date") != match.group(1) or payload.get("mode") != match.group(2):
            raise ValueError(f"运行档案不一致：{path.name}")
        picks = payload.get("picks") or []
        if payload.get("status") != "candidates" and picks:
            raise ValueError(f"非候选状态含股票：{path.name}")
        if payload.get("status") == "candidates" and not picks:
            raise ValueError(f"候选状态却无股票：{path.name}")
        for rank, r in enumerate(picks, 1):
            code = str(r.get("code", ""))
            ref = safe_num(r.get("price"))
            if not re.fullmatch(r"\d{6}", code) or ref is None or ref <= 0:
                raise ValueError(f"股票记录缺关键字段：{path.name} #{rank}")
            key = (match.group(1), match.group(2), code)
            if key in seen:
                raise ValueError(f"重复推荐记录：{key}")
            seen.add(key)
            records.append({"pick_date": match.group(1), "mode": match.group(2),
                            "code": code, "name": r.get("name"), "rank": rank,
                            "reference_price": ref, "run_at": payload.get("run_at"),
                            "score": safe_num(r.get("score")),
                            "reasons_at_pick": r.get("reasons") or r.get("reason") or [],
                            "risk_at_pick": r.get("risk"), "source_run": str(path.relative_to(ROOT)),
                            "rule_version": payload.get("rule_version") or "未标记版本（旧档案）"})
    return records


def decorate(records, upto, files):
    # 用交易日历确定严格 T+1；缺该交易日的面板时绝不跳到 T+2。
    jobs = {}
    for r in records:
        future = next_trade_day(r["pick_date"])
        r["t1_date"] = future
        r["status"] = ("unverified_calendar" if future is None else
                       "awaiting_t1" if future > upto else
                       "unverified_missing_day_data" if future not in files else "pending_quote")
        r["t1_close_return_pct"] = None
        r["t1_high_reach_pct"] = None
        if r["status"] == "pending_quote":
            jobs.setdefault(future, set()).add(r["code"])
    prices = {d: day_prices(files[d], codes) for d, codes in jobs.items()}
    for r in records:
        d = r["t1_date"]
        if r["status"] != "pending_quote":
            continue
        quote = prices[d].get(r["code"])
        if not quote or quote["close"] is None or quote["high"] is None:
            r["status"] = "unverified_missing_quote"
            continue
        if quote["close"] <= 0 or quote["high"] < quote["close"]:
            r["status"] = "unverified_invalid_quote"
            continue
        r["status"] = "verified_proxy"
        r["t1_close_return_pct"] = round((quote["close"] / r["reference_price"] - 1) * 100, 2)
        r["t1_high_reach_pct"] = round((quote["high"] / r["reference_price"] - 1) * 100, 2)
        r["t1_open"] = quote["open"]
        r["t1_high"] = quote["high"]
        r["t1_low"] = quote["low"]
        r["t1_close"] = quote["close"]
    return records


def snapshot(upto):
    files = trading_files()
    return decorate(entries(), upto, files), files


def aggregate(records):
    valid = [r for r in records if r["status"] == "verified_proxy"]
    close_hit = sum(r["t1_close_return_pct"] >= 4 for r in valid)
    high_hit = sum(r["t1_high_reach_pct"] >= 4 for r in valid)
    return {"selected": len(records), "verified_proxy": len(valid),
            "awaiting_or_unverified": len(records) - len(valid),
            "t1_close_ge_4_count": close_hit, "t1_high_ge_4_count": high_hit,
            "t1_close_ge_4_rate_pct": round(close_hit / len(valid) * 100, 2) if valid else None,
            "t1_high_ge_4_rate_pct": round(high_hit / len(valid) * 100, 2) if valid else None}


def by_mode(records):
    return {mode: aggregate([r for r in records if r["mode"] == mode])
            for mode in ("morning", "tail")}


def improvement_advice(records):
    """样本达标后才给出规则或主系统改进意见；不足时明确不调参。"""
    metrics = aggregate(records)
    pick_days = len({r["pick_date"] for r in records})
    coverage = metrics["verified_proxy"] / metrics["selected"] if metrics["selected"] else None
    if metrics["selected"] == 0 or pick_days < 10 or metrics["verified_proxy"] < 20 or coverage is None or coverage < 0.8:
        return ("样本未成熟（需至少10个出票交易日、20条可核实个股、覆盖率≥80%）；"
                "暂不提出主系统选股意见，继续积累本通道结果。")
    rate = metrics["t1_close_ge_4_rate_pct"]
    if rate < 30:
        return (f"已有 {metrics['verified_proxy']} 条可核实样本，T+1收盘相对快照≥4%命中率 {rate}%（低于30%）。"
                "建议下一版本通道先把早盘竞价高开区间收紧到1%—4%、尾盘量比门槛提高到2.5，并把单次上限降到2只，"
                "先离线回测再启用；对主系统的建议：把09:24竞价末段升级为09:25最终竞价，并补齐尾盘均线字段，避免降级口径混用。")
    if rate < 50:
        return (f"已有 {metrics['verified_proxy']} 条可核实样本，T+1收盘相对快照≥4%命中率 {rate}%。"
                "建议保持基线，新增T+1开盘/收盘双口径和板块过滤做样本外回测；"
                "对主系统的建议：统一尾盘降级时的候选池字段与来源标识，避免不同来源不可比。")
    return (f"已有 {metrics['verified_proxy']} 条可核实样本，T+1收盘相对快照≥4%命中率 {rate}%。"
            "当前样本有效，不调参；建议扩大样本外验证。对主系统的建议：继续保持只读并行，不把本通道结果混入生产排序。")


def adaptive_decision(mode, decision_day):
    """只用决策日前已验证的独立推荐；返回下次运行的收紧门槛与证据。"""
    from selector import current_rule
    rule = current_rule(decision_day)
    policy_name = rule.get("adaptive_policy") or "adaptive-v1.json"
    policy = read_json(HOME / "rules" / policy_name)
    expected = "adaptive-v1.1" if policy_name == "adaptive-v1.1.json" else "adaptive-v1"
    if not isinstance(policy, dict) or policy.get("version") != expected:
        raise ValueError("独立自适应规则缺失或版本不符")
    base = rule[mode]
    calendar = read_json(ROOT / "var/trading_calendar.json")
    if not isinstance(calendar, dict):
        raise ValueError("交易日历不可用，不执行自适应选股")
    prior_days = sorted((d for year in calendar.values() if isinstance(year, dict)
                         for d, opened in year.items() if opened == 1 and
                         re.fullmatch(r"\d{8}", d) and d < decision_day), reverse=True)
    window = set(prior_days[:int(policy["lookback_trading_days"])])
    records, files = snapshot(max(window) if window else "00000000")
    eligible = [r for r in records if r["mode"] == mode and r["pick_date"] in window and
                r["t1_date"] and r["t1_date"] < decision_day]
    # 缺少本应已完成的交易日日线时，不根据残缺样本收紧策略。
    missing_observation_days = sorted({r["t1_date"] for r in eligible
                                       if r["status"] == "unverified_missing_day_data"})
    metrics = aggregate(eligible)
    pick_days = sorted({r["pick_date"] for r in eligible})
    coverage = metrics["verified_proxy"] / metrics["selected"] if metrics["selected"] else None
    enough = (not missing_observation_days and
              len(pick_days) >= policy["minimum_pick_days_per_mode"] and
              metrics["verified_proxy"] >= policy["minimum_verified_per_mode"] and
              coverage is not None and coverage >= policy["minimum_coverage_ratio"])
    weak = enough and metrics["t1_close_ge_4_rate_pct"] < policy["weak_t1_close_ge_4_rate_below_pct"]
    strict = policy["when_weak"] if weak else {}
    decision = {"decision_day": decision_day, "mode": mode, "policy_version": policy["version"],
                "lookback_trading_days": len(window), "pick_days": pick_days,
                "metrics": metrics, "coverage_ratio": round(coverage, 4) if coverage is not None else None,
                "missing_observation_days": missing_observation_days,
                "action": "tighten" if weak else "hold",
                "reason": ("收盘代理命中率低于阈值，下一交易日仅收紧独立筛选" if weak else
                           "样本或覆盖不足，不调整" if not enough else "未触发低命中阈值，维持基线"),
                "mainline_min": max(base.get("mainline_min", 0), strict.get("mainline_min", base.get("mainline_min", 0))),
                "min_score": max(base.get("min_score", 0), strict.get("min_score", base.get("min_score", 0))),
                "max_candidates": min(base["max_candidates"], strict.get("max_candidates", base["max_candidates"])),
                "price_range": base.get("price_range"),
                "gap_pct_range": base.get("gap_pct_range"),
                "change_pct_range": base.get("change_pct_range"),
                "turnover_range": base.get("turnover_range"),
                "min_volume_ratio": base.get("min_volume_ratio"),
                "min_distance_to_limit_pct": base.get("min_distance_to_limit_pct"),
                "snapshot_max_age_minutes": base.get("snapshot_max_age_minutes"),
                "source_scope": "RaccoonStocks/runs 与 var/factor_cache/raw 只读；截至决策日前一交易日"}
    return decision


def render_daily(day, relevant, runs, advice=None):
    lines = [f"# 小浣熊每日选股复盘（{day}）", "", DISCLAIMER, "",
             "| 来源日/通道 | 状态 | 个数 | 缺口 |", "|---|---|---:|---|"]
    for run in runs:
        lines.append(f"| {run['date']} / {run['mode']} | {run['status']} | {len(run['picks'])} | {'；'.join(run['gaps']) or '无'} |")
    if not runs:
        lines.append("| — | 当日无独立出票记录 | 0 | 不推断系统或其他工作区结果 |")
    lines += ["", "| 推荐日/通道 | 代码 名称 | 快照价 | T+1交易日 | 状态 | T+1收盘相对快照% | T+1最高相对快照% |",
              "|---|---|---:|---|---|---:|---:|"]
    for r in relevant:
        a = r["t1_close_return_pct"]
        b = r["t1_high_reach_pct"]
        lines.append(f"| {r['pick_date']}/{r['mode']} | {r['code']} {r['name'] or ''} | {r['reference_price']} | {r['t1_date'] or '待数据'} | {r['status']} | {a if a is not None else '未验证'} | {b if b is not None else '未验证'} |")
    if not relevant:
        lines.append("| — | 无新增可验证个股 | — | — | — | — | — |")
    lines += ["", "## 选股理由留痕", ""]
    reason_rows = [r for r in relevant if r.get("reasons_at_pick")]
    if reason_rows:
        for r in reason_rows:
            reasons = "；".join(str(x) for x in r["reasons_at_pick"])
            lines.append(f"- {r['pick_date']} / {r['mode']} / {r['code']} {r['name'] or ''}：{reasons}")
    else:
        lines.append("- 当日复盘范围内无带理由的出票记录。")
    lines += ["", "## 改进意见", "", advice or improvement_advice(relevant), "",
              "统计仅覆盖已核实的代理价格；T+1日线缺失或标的停牌不计为0，也不计入胜率分母。",
              "个股明细随当日台账存档；建议积累至少5个独立交易日样本后再讨论调参。"]
    return "\n".join(lines) + "\n"


def write_once(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        old = path.read_text(encoding="utf-8")
        if old != data:
            raise FileExistsError(f"已有不同内容，保留原件：{path}")
        return "unchanged"
    path.write_text(data, encoding="utf-8")
    return "created"


def daily(day, save=True):
    if not re.fullmatch(r"\d{8}", day):
        raise ValueError("日期格式 YYYYMMDD")
    if day > datetime.now(TZ).strftime("%Y%m%d"):
        raise ValueError("不可对未来日期生成复盘")
    if save and day == datetime.now(TZ).strftime("%Y%m%d") and datetime.now(TZ).strftime("%H:%M") < "15:45":
        raise ValueError("当日复盘须在北京时间15:45后执行，避免遗漏尾盘档案")
    if save and day not in trading_files():
        raise ValueError("该交易日日线尚未落盘，仅可只读诊断，不封存复盘")
    records, files = snapshot(day)
    advice_scope = [r for r in records if r["pick_date"] <= day and r["t1_date"] and r["t1_date"] <= day]
    advice = improvement_advice(advice_scope)
    runs = []
    for mode in ("morning", "tail"):
        p = HOME / "runs" / f"{day}_{mode}.json"
        r = read_json(p)
        if isinstance(r, dict):
            runs.append({"date": day, "mode": mode, "status": r.get("status"),
                         "picks": r.get("picks") or [], "gaps": r.get("gaps") or []})
    if save and not runs and not any(r["t1_date"] == day for r in records):
        raise ValueError("当日无独立出票且无待核验个股；不生成空白复盘")
    if save and any(r["t1_date"] == day and r["status"] == "unverified_calendar" for r in records):
        raise ValueError("交易日历未覆盖 T+1，不能封存该日复盘")
    relevant = [r for r in records if r["pick_date"] == day or r["t1_date"] == day]
    out = {"date": day, "data_latest": max((d for d in files if d <= day), default=None),
           "runs": runs, "stock_records": relevant, "summary": aggregate(relevant),
           "by_mode": by_mode(relevant), "improvement_advice": advice, "disclaimer": DISCLAIMER}
    if save:
        # 每日快照是首次执行时的观察留痕；后续日线补齐后不覆盖，可生成下一日复盘。
        write_once(HOME / "daily" / f"{day}.json", json.dumps(out, ensure_ascii=False, indent=2) + "\n")
        write_once(HOME / "daily" / f"{day}.md", render_daily(day, relevant, runs, advice))
        for r in relevant:
            record_file = HOME / "stock_records" / r["code"] / f"{day}_{r['pick_date']}_{r['mode']}.json"
            write_once(record_file, json.dumps(r, ensure_ascii=False, indent=2) + "\n")
    return out


def weekly(end_day, save=True):
    from datetime import timedelta
    if not re.fullmatch(r"\d{8}", end_day):
        raise ValueError("日期格式 YYYYMMDD")
    if end_day > datetime.now(TZ).strftime("%Y%m%d"):
        raise ValueError("不可对未来日期生成周报")
    if save and end_day == datetime.now(TZ).strftime("%Y%m%d") and datetime.now(TZ).strftime("%H:%M") < "15:45":
        raise ValueError("当日未收盘，不能封存周报")
    end = datetime.strptime(end_day, "%Y%m%d").date()
    if save and end.weekday() < 4:
        raise ValueError("周报只在周五收盘后或周末封存；盘中请使用只读诊断")
    monday = end - timedelta(days=end.weekday())
    start = monday.strftime("%Y%m%d")
    files = trading_files()
    observed_through = max((d for d in files if d <= datetime.now(TZ).strftime("%Y%m%d")), default=end_day)
    records = decorate(entries(), observed_through, files)
    group = [r for r in records if start <= r["pick_date"] <= end_day]
    run_paths = [p for p in (HOME / "runs").glob("*.json")
                 if re.fullmatch(r"\d{8}_(morning|tail)\.json", p.name) and start <= p.stem[:8] <= end_day]
    if save and not run_paths:
        raise ValueError("本周无独立运行档案；不可封存为有效周报")
    runs = run_paths
    trade_days = sorted(d for d in files if start <= d <= end_day)
    calendar = read_json(ROOT / "var/trading_calendar.json") or {}
    expected_days = sorted(d for year in calendar.values() if isinstance(year, dict)
                           for d, opened in year.items()
                           if re.fullmatch(r"\d{8}", d) and opened == 1 and start <= d <= end_day)
    missing_days = sorted(set(expected_days) - set(trade_days))
    pending_t1_days = sorted({r["t1_date"] or "交易日历缺失" for r in group
                              if r["t1_date"] is None or r["t1_date"] > observed_through or
                              r["t1_date"] not in files})
    actual_pick_days = sorted({r["pick_date"] for r in group})
    metrics = aggregate(group)
    mode_metrics = by_mode(group)
    mode_pick_days = {mode: sorted({r["pick_date"] for r in group if r["mode"] == mode})
                      for mode in ("morning", "tail")}
    sufficient = {mode: not missing_days and not pending_t1_days and
                  len(mode_pick_days[mode]) >= 5 and
                  mode_metrics[mode]["verified_proxy"] >= 10 and
                  mode_metrics[mode]["verified_proxy"] / mode_metrics[mode]["selected"] >= 0.8
                  for mode in ("morning", "tail")}
    lines = [f"# 小浣熊周复盘（{start}—{end_day}）", "", DISCLAIMER, "",
             f"- 独立运行档案：{len(runs)} 份；本地日线覆盖本周 {len(trade_days)} 日；有出票交易日 {len(actual_pick_days)} 日。",
             f"- 日线缺口：{'、'.join(missing_days) if missing_days else '无'}；无原始出票的交易日不视作零候选。",
             f"- T+1资料待齐：{'、'.join(pending_t1_days) if pending_t1_days else '无'}；观察截至 {observed_through}。",
             f"- 候选 {metrics['selected']} 条；可核实代理表现 {metrics['verified_proxy']} 条；待核实/不可核实 {metrics['awaiting_or_unverified']} 条。",
             f"- T+1收盘相对快照 ≥4%：{metrics['t1_close_ge_4_count']} / {metrics['verified_proxy']}；最高相对快照 ≥4%：{metrics['t1_high_ge_4_count']} / {metrics['verified_proxy']}（最高不等于可成交）。", "",
             "## 分通道代理命中与规则审查", "", "| 通道 | 选出 | 可核实 | 收盘代理命中≥4% | 可审查 |",
             "|---|---:|---:|---:|---|"]
    for mode, m in mode_metrics.items():
        lines.append(f"| {mode} | {m['selected']} | {m['verified_proxy']} | {m['t1_close_ge_4_count']} / {m['verified_proxy']} | {'是' if sufficient[mode] else '否'} |")
    lines += ["", "本周表只作复盘提示。实际收紧决策在下一次独立选股时，按此前20个交易日、分通道的5个出票日/10条可核实个股/覆盖率≥80%门槛计算；命中率低于30%才收紧，绝不据未核实样本放宽。", ""]
    lines += ["| 推荐日 | 通道 | 股票 | T+1日 | 状态 | 收盘相对快照% |",
              "|---|---|---|---|---|---:|"]
    for r in group:
        lines.append(f"| {r['pick_date']} | {r['mode']} | {r['code']} {r['name'] or ''} | {r['t1_date'] or '待数据'} | {r['status']} | {r['t1_close_return_pct'] if r['t1_close_return_pct'] is not None else '未验证'} |")
    if not group:
        lines.append("| — | — | 无独立出票 | — | — | — |")
    weekly_advice = improvement_advice(group)
    lines += ["", "## 改进意见", "", weekly_advice, "",
              "规则版本基线：`rules/v1.1.json`；仅项目独立目录后续以新版本记录调整，不修改系统。"]
    report = "\n".join(lines) + "\n"
    out = {"week_start": start, "week_end": end_day, "observed_through": observed_through,
           "run_count": len(runs), "market_data_days": trade_days,
           "missing_market_days": missing_days, "pending_t1_days": pending_t1_days,
           "pick_days": actual_pick_days, "pick_days_by_mode": mode_pick_days,
           "metrics": metrics, "by_mode": mode_metrics,
           "eligible_for_parameter_review": sufficient,
           "improvement_advice": weekly_advice,
           "records": group, "disclaimer": DISCLAIMER}
    if save and (missing_days or pending_t1_days):
        raise ValueError("本周日线或选股 T+1 日线未齐；暂不封存周报")
    if save:
        write_once(HOME / "weekly" / f"week_{start}_{end_day}.json", json.dumps(out, ensure_ascii=False, indent=2) + "\n")
        write_once(HOME / "weekly" / f"week_{start}_{end_day}.md", report)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("daily", "weekly"))
    parser.add_argument("--date", default=datetime.now(TZ).strftime("%Y%m%d"))
    args = parser.parse_args()
    result = daily(args.date) if args.mode == "daily" else weekly(args.date)
    print(json.dumps({k: result[k] for k in ("date", "summary") if k in result} or
                     {k: result[k] for k in ("week_start", "week_end", "metrics", "eligible_for_parameter_review")},
                     ensure_ascii=False))
