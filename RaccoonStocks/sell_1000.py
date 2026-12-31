"""10:00 卖出验证：前一交易日早盘与尾盘推荐，统一在次一交易日 10:00 卖出。只读留痕，不交易。"""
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


def prev_trade_day(day):
    days = [d for d in trading_days() if d < day]
    return days[-1] if days else None


def next_trade_day(day):
    days = [d for d in trading_days() if d > day]
    return days[0] if days else None


def is_trading_day(day):
    return day in set(trading_days())


def sales_path(day):
    return HOME / "sales" / f"{day}_1000.json"


def pick_jobs(day):
    jobs = []
    prev = prev_trade_day(day)
    if prev:
        for mode in ("morning", "tail"):
            payload = load(HOME / "runs" / f"{prev}_{mode}.json")
            if not isinstance(payload, dict) or payload.get("status") != "candidates":
                continue
            for rank, item in enumerate(payload.get("picks") or [], 1):
                jobs.append({"pick_date": prev, "mode": mode, "rank": rank,
                             "code": str(item.get("code", "")).zfill(6), "name": item.get("name"),
                             "reference_price": number(item.get("price")),
                             "sell_date": day, "sell_time": "10:00"})
    return [job for job in jobs if job["code"] and job["reference_price"] and job["reference_price"] > 0]


def _key(job):
    return f"{job['pick_date']}_{job['mode']}_{job['code']}"


def _result(day, mode, jobs, status, gaps):
    return {"date": day, "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
            "mode": mode, "status": status, "jobs": jobs, "gaps": gaps,
            "disclaimer": DISCLAIMER}


def render_md(result):
    lines = [f"# 10:00 卖出验证（{result['date']}）", "",
             f"- 状态：{result['status']}｜生成：{result['generated_at']}｜模式：{result['mode']}",
             f"- 缺口：{'；'.join(result['gaps']) or '无'}", "",
             "| 推荐日 | 通道 | 代码 | 名称 | 参考价 | 10:00价 | 收益% | 胜 | ≥4% | 状态 | 来源 |",
             "|---|---|---|---|---:|---:|---:|---|---|---|---|"]
    for job in result["jobs"]:
        ret = job.get("return_pct")
        lines.append(
            f"| {job['pick_date']} | {job['mode']} | {job['code']} | {job.get('name') or ''} | "
            f"{job['reference_price']} | {job.get('sell_price') if job.get('sell_price') is not None else '待回填'} | "
            f"{ret if ret is not None else '未验证'} | "
            f"{'是' if job.get('win') is True else '否' if job.get('win') is False else '—'} | "
            f"{'是' if job.get('hit4') is True else '否' if job.get('hit4') is False else '—'} | "
            f"{job.get('status')} | {job.get('source') or '—'} |")
    if not result["jobs"]:
        lines.append("| — | — | — | — | — | — | — | — | — | 无待卖出记录 | — |")
    lines.extend(["", DISCLAIMER])
    return "\n".join(lines) + "\n"


def run(day, now=None, mode="live", save=True):
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    if not re.fullmatch(r"\d{8}", day):
        raise ValueError("日期需为 YYYYMMDD")
    clock = now.strftime("%H:%M")
    if mode == "live" and not ("10:00" <= clock <= "10:10"):
        return _result(day, mode, [], "outside_window", ["10:00 卖出验证仅在北京时间 10:00—10:10 执行"])
    if mode == "backfill" and clock < "15:45":
        return _result(day, mode, [], "outside_window", ["10:00 回填仅在 15:45 后执行"])
    if not is_trading_day(day):
        return _result(day, mode, [], "no_jobs", ["非交易日，不生成卖出记录"])

    path = sales_path(day)
    existing = load(path) if save else None
    if mode == "live" and isinstance(existing, dict) and existing.get("jobs"):
        return existing
    existing_jobs = {_key(job): job for job in (existing or {}).get("jobs", []) if isinstance(job, dict)}
    jobs = pick_jobs(day)
    if not jobs and not existing_jobs:
        result = _result(day, mode, [], "no_jobs", ["前交易日无早盘/尾盘候选，无需卖出验证"])
        if save:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (path.with_suffix(".md")).write_text(render_md(result), encoding="utf-8")
        return result

    merged = []
    seen = set()
    for job in jobs:
        key = _key(job)
        seen.add(key)
        prior = existing_jobs.get(key)
        if prior and prior.get("status") == "verified_1000" and prior.get("sell_price") is not None:
            merged.append(prior)
            continue
        record = dict(job, status="pending_backfill", sell_price=None, return_pct=None,
                      win=None, hit4=None, source=None, quote_time=None, note="")
        if mode == "live":
            try:
                import mx_quote
                quote = mx_quote.fetch_quote(job["code"], ROOT, expected_day=day)
                price = number(quote.get("price"))
                if price is None or price <= 0:
                    raise RuntimeError("行情价格无效")
                record.update({"sell_price": price, "source": quote.get("source") or "eastmoney_mx",
                               "quote_time": now.isoformat(timespec="seconds"),
                               "as_of": quote.get("as_of"), "status": "verified_1000"})
            except Exception as exc:  # noqa: BLE001
                record.update({"status": "pending_backfill",
                               "note": f"10:00 实时行情失败：{type(exc).__name__}: {str(exc)[:160]}"})
        else:
            try:
                import tushare_minute
                price, quote_time = tushare_minute.fetch_1000(job["code"], day, ROOT)
                record.update({"sell_price": price, "source": "tushare.stk_mins",
                               "quote_time": quote_time, "as_of": day, "status": "verified_1000"})
            except Exception as exc:  # noqa: BLE001
                record.update({"status": "pending_backfill",
                               "note": f"Tushare 分钟线回填失败：{type(exc).__name__}: {str(exc)[:160]}"})
                if "频率" in str(exc) or "限" in str(exc):
                    record["note"] += "；当前账户分钟接口有频率限制"
        if record["status"] == "verified_1000":
            ref = job["reference_price"]
            ret = round((record["sell_price"] / ref - 1) * 100, 2)
            record.update({"return_pct": ret, "win": ret > 0, "hit4": ret >= 4})
        merged.append(record)
    for key, prior in existing_jobs.items():
        if key not in seen:
            merged.append(prior)
    verified = sum(1 for job in merged if job.get("status") == "verified_1000")
    status = "verified" if merged and verified == len(merged) else "partial" if verified else "pending"
    gaps = []
    pending = [job for job in merged if job.get("status") != "verified_1000"]
    if pending:
        gaps.append(f"{len(pending)} 只待回填/未验证：{', '.join(job['code'] for job in pending)}")
    result = _result(day, mode, merged, status, gaps)
    if save:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (path.with_suffix(".md")).write_text(render_md(result), encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=datetime.now(TZ).strftime("%Y%m%d"))
    parser.add_argument("--live", action="store_true", help="10:00 实时卖出验证")
    parser.add_argument("--backfill", action="store_true", help="收盘后用 Tushare 分钟线回填 10:00")
    parser.add_argument("--now", help="测试/回放时点 ISO 8601")
    args = parser.parse_args()
    mode = "backfill" if args.backfill else "live"
    now = datetime.fromisoformat(args.now) if args.now else None
    result = run(args.date, now=now, mode=mode)
    print(json.dumps({"date": result["date"], "mode": result["mode"], "status": result["status"],
                      "jobs": len(result["jobs"]), "gaps": result["gaps"]}, ensure_ascii=False))
