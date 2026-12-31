"""次日移交考核单：把上一交易日四路提交合规、14:32 重合票与次日结算情况移交各通道自主进化。

用法：
    python AGENT-REVIEW/handover.py [--date YYYYMMDD] [--next YYYYMMDD]
输出：
    AGENT-REVIEW/handover/<YYYYMMDD>_handover.md / .json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from overlap_1432 import CHANNELS, PRICE_MAX, PRICE_MIN, find_overlaps, load_json, parse_archive

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "AGENT-REVIEW" / "handover"

# GOV-006 §七 E2（已批准）：四路正式成绩/排名/优秀门槛判定的唯一出口 =
# 主系统复盘智能体（src/experiment）。本移交单的「成绩判定/优秀门槛」段落停用，
# 只保留提交合规、重合票、结算档案状态等数据交接。改 True 即恢复，须重新报批。
SCORING_OUTPUT_ENABLED = False
SCORING_DISABLED_NOTE = (
    "成绩判定与优秀门槛输出已按 GOV-006 §七 E2 停用：正式成绩与排名唯一出口为"
    "主系统复盘智能体（`src/experiment`）。本单只做数据交接与合规留痕。"
)


def last_trading_day(day: str) -> str:
    cal = load_json(ROOT / "var" / "trading_calendar.json")
    if isinstance(cal, dict):
        days = cal.get("trading_days") or cal.get("days") or []
        valid = sorted({str(d).replace("-", "") for d in days if str(d).replace("-", "") < day})
        if valid:
            return valid[-1]
    # 兜底：找最近有任一通道档案的日期
    found = []
    for folder in ("LocModel/tail_picks", "RaccoonStocks/runs", "finance-select/data/picks"):
        base = ROOT / folder
        if base.exists():
            found.extend(p.name[:8] for p in base.glob("*.json") if p.name[:8] < day)
    return max(found) if found else day


def review_excerpt(day: str) -> list[str]:
    path = ROOT / "AGENT-REVIEW" / "daily" / f"{day}.md"
    if not path.exists():
        return ["- 15:55 四路对照复盘档案缺失，成绩对比待补。"]
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    picked = []
    for line in text:
        if line.startswith("| LocModel |") or line.startswith("| QwenGoStocks |") or line.startswith("| RaccoonStocks |") or line.startswith("| finance-select |"):
            if len([p for p in line.split("|") if p.strip()]) == 4:
                picked.append(line)
        if line.startswith("- 当日四路出票记录") or line.startswith("- 运行时点"):
            picked.append(line)
        if len(picked) >= 8:
            break
    return picked or ["- 15:55 复盘已生成，详见 AGENT-REVIEW/daily/<日>.md。"]


def settlement_status(next_day: str) -> list[str]:
    items = []
    fs_price = ROOT / "finance-select" / "data" / "intraday" / f"price_{next_day}.json"
    items.append(f"- finance-select 10:00 价档案：`{'已落盘 ' + fs_price.name if fs_price.exists() else '未落盘'}`")
    rac_sales = ROOT / "RaccoonStocks" / "sales" / f"{next_day}_1000.json"
    items.append(f"- RaccoonStocks 10:00 卖出档案：`{'已落盘 ' + rac_sales.name if rac_sales.exists() else '未落盘'}`")
    loc_verify = ROOT / "LocModel" / "verify"
    loc_latest = sorted(loc_verify.glob(f"*{next_day}*")) if loc_verify.exists() else []
    items.append(f"- LocModel 验证档案：`{'已落盘 ' + loc_latest[0].name if loc_latest else '未落盘'}`")
    return items


def render(day: str, next_day: str, archives: list[dict], overlaps: list[dict], settle: list[str]) -> str:
    lines = [
        f"# 次日移交考核单 · 被考核交易日 {day}（移交日 {next_day}）",
        "",
        "> 只读考核移交；各通道只在本目录内自主进化，严禁修改主系统（src/、config/、var/、output/）与他路目录。参考价非实际成交价，不构成投资建议。",
        "",
    ]
    if not SCORING_OUTPUT_ENABLED:
        lines += ["> " + SCORING_DISABLED_NOTE, ""]
    lines += [
        "## 一、提交合规总览",
        "",
        "统一口径：早盘 09:32 前、尾盘 14:32 前落盘；4.00—15.00 元硬门槛；不硬凑、不补算冒充。",
        "",
        "| 通道 | 时段 | 时点 | 按时 | 出票 | 价格违规 | 状态 |",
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
        "## 二、14:32 同名票（按时提交通道）",
        "",
    ]
    if not overlaps:
        lines.append("- 无 ≥2 个按时通道选出同一只股票。")
    else:
        lines += ["| 时段 | 代码 | 名称 | 命中通道 | 参考价 |", "|---|---|---|---|---|"]
        for item in overlaps:
            prices = " / ".join(f"{ch}:{price}" for ch, price in item["prices"].items())
            lines.append(f"| {item['mode']} | {item['code']} | {item['name']} | {'、'.join(item['channels'])} | {prices} |")
    lines += ["", "## 三、次日 10:00 结算档案状态", ""] + settle + [
        "",
        "## 四、复盘摘要引用",
        "",
    ]
    if SCORING_OUTPUT_ENABLED:
        lines += review_excerpt(day) + [
            "",
            "## 五、逐通道自主进化要求",
            "",
        ]
    else:
        lines += ["- 已停用；正式成绩与排名见主系统复盘智能体（`src/experiment`）发布的复盘日报。", ""]
    for ch in CHANNELS if SCORING_OUTPUT_ENABLED else ():
        arcs = [a for a in archives if a["channel"] == ch]
        issues = []
        for a in arcs:
            if a["status"] == "missing":
                issues.append(f"{a['mode']} 缺交")
            elif not a["on_time"]:
                issues.append(f"{a['mode']} 迟到（{a['clock'] or '未知'}）")
            if a["price_violations"]:
                issues.append(f"{a['mode']} 价格违规：{','.join(a['price_violations'])}")
        action = (
            "本通道提交合规；按样本门槛继续积累，未达标不调参。"
            if not issues
            else "在本通道自有规则/调度内修正：" + "；".join(issues) + "。仅改本通道目录，不改主系统与他路。"
        )
        lines += [f"### {ch}", f"- 考核问题：{'无' if not issues else '；'.join(issues)}", f"- 进化动作：{action}", "- 达标后仅可产出《系统修正提案》草案，须人工复核与 R5 独立审批。", ""]
    lines += [
        f"## {'六' if SCORING_OUTPUT_ENABLED else '五'}、免责声明",
        "",
        "以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="被考核交易日 YYYYMMDD，默认最近交易日")
    ap.add_argument("--next", help="移交日 YYYYMMDD，默认今日")
    args = ap.parse_args()
    next_day = args.next or datetime.now().strftime("%Y%m%d")
    day = args.date or last_trading_day(next_day)
    archives = [parse_archive(ch, mode, day) for ch in CHANNELS for mode in ("morning", "tail")]
    overlaps = find_overlaps(archives, on_time_only=True)
    settle = settlement_status(next_day)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "assessed_day": day,
        "handover_day": next_day,
        "price_range": [PRICE_MIN, PRICE_MAX],
        "archives": archives,
        "overlap_on_time": overlaps,
        "settlement": settle,
        "scoring_output_enabled": SCORING_OUTPUT_ENABLED,
    }
    (OUT_DIR / f"{day}_handover.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT_DIR / f"{day}_handover.md").write_text(render(day, next_day, archives, overlaps, settle), encoding="utf-8")
    violations = sum(len(a["price_violations"]) for a in archives)
    late = sum(1 for a in archives if not a["on_time"] and a["status"] != "missing")
    print("handover=%s next=%s overlaps=%d late=%d price_violations=%d" % (day, next_day, len(overlaps), late, violations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
