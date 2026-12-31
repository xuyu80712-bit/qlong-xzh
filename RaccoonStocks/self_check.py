"""09:00 盘前自检：只读检查规则、数据源与当日档案，不生成候选。"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "RaccoonStocks"
TZ = ZoneInfo("Asia/Shanghai")


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def trading_days():
    calendar = load(ROOT / "var/trading_calendar.json") or {}
    return sorted(day for year in calendar.values() if isinstance(year, dict)
                  for day, opened in year.items()
                  if re.fullmatch(r"\d{8}", day) and opened == 1)


def prev_trade_day(day):
    days = [d for d in trading_days() if d < day]
    return days[-1] if days else None


def _token_present(path, key):
    payload = load(path)
    return bool(isinstance(payload, dict) and payload.get(key))


def check(day, now=None, save=True):
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    prev = prev_trade_day(day)
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("交易日", day in set(trading_days()), "交易日历确认" if day in set(trading_days()) else "非交易日，09:27/14:30 不运行")
    pointer = load(HOME / "rules/active.json") or {}
    version = pointer.get("active_version")
    rule = load(HOME / "rules" / f"{version}.json") if version else None
    add("规则版本", isinstance(rule, dict), f"active={version or '缺失'}")
    add("当日早盘档案未占用", not (HOME / "runs" / f"{day}_morning.json").exists(),
        "09:27 可写入" if not (HOME / "runs" / f"{day}_morning.json").exists() else "已存在，09:27 会拒绝覆盖")
    add("当日尾盘档案未占用", not (HOME / "runs" / f"{day}_tail.json").exists(),
        "14:30 可写入" if not (HOME / "runs" / f"{day}_tail.json").exists() else "已存在，14:30 会拒绝覆盖")
    prev_runs = {mode: (load(HOME / "runs" / f"{prev}_{mode}.json") if prev else None)
                 for mode in ("morning", "tail")}
    add("前日早盘/尾盘待卖", all(prev_runs.values()),
        f"前交易日 {prev or '缺失'} 早盘={'有' if prev_runs['morning'] else '无'}，尾盘={'有' if prev_runs['tail'] else '无'}")
    add("系统09:27目录", (ROOT / "var/auction_picks").exists(), "var/auction_picks")
    add("前交易日涨停档案", bool(prev and (ROOT / "var/limitup_archive" / f"{prev[:4]}-{prev[4:6]}-{prev[6:]}.json").exists()),
        f"var/limitup_archive/{prev[:4]}-{prev[4:6]}-{prev[6:]}.json" if prev else "无前交易日")
    add("系统14:30输出目录", (ROOT / "output").exists(), "output/")
    add("Tushare凭证", _token_present(ROOT / "var/settings.json", "tushare_token"), "仅检查存在，不输出内容")
    add("妙想凭证", _token_present(ROOT / "var/settings.json", "mx_apikey"), "10:00 实时行情回退通道")
    critical = {"交易日", "规则版本", "当日早盘档案未占用", "当日尾盘档案未占用", "系统09:27目录", "系统14:30输出目录"}
    ok = all(item["ok"] for item in checks if item["name"] in critical)
    result = {"date": day, "checked_at": now.isoformat(timespec="seconds"),
              "status": "ready" if ok else "blocked", "checks": checks}
    if save:
        folder = HOME / "selfcheck"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{day}_0900.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        lines = [f"# 09:00 自检（{day}）", "",
                 f"- 状态：{result['status']}｜时点：{result['checked_at']}", "",
                 "| 检查 | 结果 | 说明 |", "|---|---|---|"]
        for item in checks:
            lines.append(f"| {item['name']} | {'通过' if item['ok'] else '缺口'} | {item['detail']} |")
        lines += ["", "只读自检，不生成候选、不改主系统。"]
        (folder / f"{day}_0900.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=datetime.now(TZ).strftime("%Y%m%d"))
    args = parser.parse_args()
    result = check(args.date)
    print(json.dumps({"date": result["date"], "status": result["status"],
                      "gaps": [x["name"] for x in result["checks"] if not x["ok"]]}, ensure_ascii=False))
