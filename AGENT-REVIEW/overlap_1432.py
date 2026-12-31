"""14:32 四路独立智能体同名票统计（只读考核，不改主系统与任何通道档案）。

用法：
    python AGENT-REVIEW/overlap_1432.py [--date YYYYMMDD]
输出：
    AGENT-REVIEW/overlap/<YYYYMMDD>_1432.md / .json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "AGENT-REVIEW" / "overlap"
CHANNELS = ("LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select")
ARCHIVES = {
    "LocModel": {
        "morning": "LocModel/picks/{day}_927.json",
        "tail": "LocModel/tail_picks/{day}_1430.json",
    },
    "QwenGoStocks": {
        "morning": "QwenGoStocks/runs/{day}_morning.json",
        "tail": "QwenGoStocks/runs/{day}_tail.json",
    },
    "RaccoonStocks": {
        "morning": "RaccoonStocks/runs/{day}_morning.json",
        "tail": "RaccoonStocks/runs/{day}_tail.json",
    },
    "finance-select": {
        "morning": "finance-select/data/picks/{day}_0927.json",
        "tail": "finance-select/data/picks/{day}_1430.json",
    },
}
CUTOFF = {"morning": "09:32", "tail": "14:32"}
PRICE_MIN, PRICE_MAX = 4.0, 15.0


def load_json(path: Path):
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def safe_num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def clock_of(value) -> str | None:
    text = str(value or "")
    match = re.search(r"(\d{2}):(\d{2})", text)
    return f"{match.group(1)}:{match.group(2)}" if match else None


def norm_code(value) -> str:
    return str(value or "").strip().split(".")[0]


def parse_archive(channel: str, mode: str, day: str) -> dict:
    rel = ARCHIVES[channel][mode]
    path = ROOT / rel.format(day=day)
    result = {
        "channel": channel,
        "mode": mode,
        "archive": rel.format(day=day),
        "exists": path.exists(),
        "generated_at": None,
        "clock": None,
        "on_time": False,
        "status": "missing",
        "picks": [],
        "price_violations": [],
    }
    if not path.exists():
        return result
    payload = load_json(path)
    if not isinstance(payload, dict):
        result["status"] = "unreadable"
        return result
    stamp = payload.get("generated_at") or payload.get("run_at") or payload.get("generated")
    if not stamp:
        stamp = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
    clock = clock_of(stamp)
    result["generated_at"] = stamp
    result["clock"] = clock
    result["on_time"] = bool(clock and clock <= CUTOFF[mode])
    result["status"] = str(payload.get("status") or ("picks" if payload.get("picks") else "no_pick"))
    seen = set()
    for rank, row in enumerate(payload.get("picks") or [], 1):
        code = norm_code(row.get("code") or row.get("ts_code"))
        if not re.fullmatch(r"\d{6}", code) or code in seen:
            continue
        seen.add(code)
        price = safe_num(row.get("reference_price") or row.get("ref_price") or row.get("price") or row.get("now") or row.get("buy_price"))
        in_range = bool(price is not None and PRICE_MIN <= price <= PRICE_MAX)
        item = {
            "rank": rank,
            "code": code,
            "name": row.get("name"),
            "reference_price": price,
            "price_in_range": in_range,
            "score": safe_num(row.get("score")),
        }
        result["picks"].append(item)
        if not in_range:
            result["price_violations"].append(code)
    if result["status"] == "picks" and not result["picks"]:
        result["status"] = "no_pick"
    return result


def find_overlaps(archives: list[dict], on_time_only: bool) -> list[dict]:
    by_mode: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(dict))
    for arc in archives:
        if on_time_only and not arc["on_time"]:
            continue
        for pick in arc["picks"]:
            by_mode[arc["mode"]][pick["code"]][arc["channel"]] = pick
    overlap = []
    for mode in ("morning", "tail"):
        for code, hits in sorted(by_mode[mode].items()):
            if len(hits) < 2:
                continue
            names = sorted({str(v.get("name") or "") for v in hits.values() if v.get("name")})
            overlap.append({
                "mode": mode,
                "code": code,
                "name": names[0] if names else "",
                "channels": sorted(hits.keys()),
                "prices": {ch: v.get("reference_price") for ch, v in sorted(hits.items())},
                "all_in_price_range": all(v.get("price_in_range") for v in hits.values()),
            })
    return overlap


def render_md(day: str, archives: list[dict], on_time: list[dict], full: list[dict]) -> str:
    lines = [
        f"# 四路独立智能体 14:32 同名票统计（{day}）",
        "",
        "> 只读统计；不修改主系统、各通道档案与调度。参考价为各通道盘中快照/开盘价，非实际成交价，不构成投资建议。",
        "",
        f"- 统计时点：{day} 14:32｜价格硬门槛：{PRICE_MIN:.2f}—{PRICE_MAX:.2f} 元｜按时截止：早盘 {CUTOFF['morning']} / 尾盘 {CUTOFF['tail']}",
        "- 数据源：`AGENT-REVIEW/SUBMISSION_FORMAT.md` 约定的四路落盘档案",
        "",
        "## 一、四路提交状态",
        "",
        "| 通道 | 时段 | 档案时点 | 按时 | 出票数 | 价格违规 | 状态 |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for arc in archives:
        lines.append(
            f"| {arc['channel']} | {arc['mode']} | {arc['clock'] or '—'} | "
            f"{'是' if arc['on_time'] else '否'} | {len(arc['picks'])} | "
            f"{len(arc['price_violations'])} | {arc['status']} |"
        )
    lines += [
        "",
        "## 二、按时提交通道的同名票（主统计）",
        "",
    ]
    if not on_time:
        lines.append("- 无 ≥2 个按时通道选出同一只股票。")
    else:
        lines += [
            "| 时段 | 代码 | 名称 | 命中通道 | 各通道参考价 | 4—15元合规 |",
            "|---|---|---|---|---|---|",
        ]
        for item in on_time:
            prices = " / ".join(f"{ch}:{price}" for ch, price in item["prices"].items())
            lines.append(
                f"| {item['mode']} | {item['code']} | {item['name']} | "
                f"{'、'.join(item['channels'])} | {prices} | "
                f"{'是' if item['all_in_price_range'] else '否'} |"
            )
    lines += [
        "",
        "## 三、含迟到档案的全量同名票（留痕，不计入按时考核）",
        "",
    ]
    if not full:
        lines.append("- 无 ≥2 个通道选出同一只股票。")
    else:
        lines += [
            "| 时段 | 代码 | 名称 | 命中通道 | 各通道参考价 |",
            "|---|---|---|---|---|",
        ]
        for item in full:
            prices = " / ".join(f"{ch}:{price}" for ch, price in item["prices"].items())
            lines.append(
                f"| {item['mode']} | {item['code']} | {item['name']} | "
                f"{'、'.join(item['channels'])} | {prices} |"
            )
    lines += [
        "",
        "## 四、考核要点",
        "- 迟到或缺失档案纳入次日 10:15 移交考核单，由各通道在自有目录内自主进化，不得改主系统与他路。",
        "- 价格超限（<4 元或 >15 元）记 `price_violation`，须在本通道规则中加硬过滤。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    args = ap.parse_args()
    day = args.date
    archives = [parse_archive(ch, mode, day) for ch in CHANNELS for mode in ("morning", "tail")]
    on_time = find_overlaps(archives, on_time_only=True)
    full = find_overlaps(archives, on_time_only=False)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": day,
        "statistical_time": "14:32",
        "price_range": [PRICE_MIN, PRICE_MAX],
        "cutoff": CUTOFF,
        "archives": archives,
        "overlap_on_time": on_time,
        "overlap_all": full,
    }
    (OUT_DIR / f"{day}_1432.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT_DIR / f"{day}_1432.md").write_text(render_md(day, archives, on_time, full), encoding="utf-8")
    print("overlap_on_time=%d overlap_all=%d archives=%d" % (len(on_time), len(full), len(archives)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
