"""盘中 4–15 元资金流半小时扫描（观察池与盘面线索留痕，不替代 14:30 尾盘出票）。

口径与 src/strategy/endday_flow.py 前置总池一致：
- 价格 4–15 元、沪深主板、剔除 ST/*ST/S/退、剔除银行/证券/农业食品、流通市值 < 250 亿；
- 资金质量：主力净额 / 成交额 >= 2%（低于视为假流入）；
- 观察池另剔除已封涨停（涨跌幅 >= 9.9%）；涨幅红线与 N 字结构留待 14:30 判定。

数据：东方财富妙想 mx_stocks_screener；板块资金尝试 mx_index_block_finance_data，
盘中无返回时以池内个股主力资金聚合做代理，并如实标注数据缺口。

落盘：var/intraday_flow/watch_<YYYY-MM-DD>.json（追加每轮快照）、
output/盘中4-15元资金流扫描_<YYYY-MM-DD>.md（刷新汇总）。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.data.mx_client import MXClient, parse_number
from src.data.trading_calendar import is_trading_day
from src.strategy.endday_flow import (
    EXCLUDED_SECTOR_KEYWORDS,
    MAX_FLOAT_MV_YI,
    PRICE_MAX,
    PRICE_MIN,
    _industry_by_code,
    _is_st_or_s,
)

ROOT = Path(__file__).resolve().parents[2]
WATCH_DIR = ROOT / "var" / "intraday_flow"
OUTPUT_DIR = ROOT / "output"
DISCLAIMER = (
    "**免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，"
    "必要时咨询持牌专业机构。过往表现不预示未来收益。"
)
MAINBOARD_RE = re.compile(r"^(600|601|603|605|000|001|002|003)\d{3}$")
EXTRA_EXCLUDED_SECTORS = ("餐饮", "酒楼", "食品", "农业", "农牧", "证券", "券商", "银行")
_TIME_COL_RE = re.compile(r"-(\d{2}:\d{2})\s*$")


def _scan_windows(now: datetime) -> Tuple[bool, str]:
    hm = now.hour * 60 + now.minute
    if 9 * 60 + 30 <= hm <= 11 * 60 + 30:
        return True, "早盘交易时段"
    if 13 * 60 <= hm <= 15 * 60:
        return True, "午盘交易时段"
    if 11 * 60 + 30 < hm < 13 * 60:
        return False, "午休时段，不扫描"
    return False, "非交易时段（盘前/收盘后），不扫描"


def _col_idx(cols: List[str], *keys: str) -> Optional[int]:
    for key in keys:
        for i, c in enumerate(cols):
            if key in c:
                return i
    return None


def _parse_screener(raw: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[str], int]:
    """解析 mx_stocks_screener 表格；返回 (主板行, 行情时点 HH:MM, 筛选器原始返回条数)。"""
    rows: List[Dict[str, Any]] = []
    quote_hm: Optional[str] = None
    raw_count = sum(len(s.get("items") or []) for s in (raw or {}).get("data", []) or [])
    for sheet in (raw or {}).get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        idx = {
            "code": _col_idx(cols, "代码"),
            "name": _col_idx(cols, "股票简称", "名称"),
            "price": _col_idx(cols, "最新价"),
            "chg": _col_idx(cols, "涨跌幅"),
            "main": _col_idx(cols, "主力净额"),
            "amount": _col_idx(cols, "成交额"),
            "turnover": _col_idx(cols, "换手率"),
            "mv": _col_idx(cols, "流通市值"),
            "vol_ratio": _col_idx(cols, "量比"),
        }
        if idx["code"] is None or idx["price"] is None or idx["main"] is None:
            continue
        if idx["price"] is not None and idx["price"] < len(cols):
            m = _TIME_COL_RE.search(cols[idx["price"]])
            if m:
                quote_hm = m.group(1)
        for item in sheet.get("items") or []:
            if not item or len(item) <= max(i for i in idx.values() if i is not None):
                continue

            def cell(key: str) -> Any:
                i = idx.get(key)
                return item[i] if i is not None and i < len(item) else None

            code = str(cell("code") or "").strip().zfill(6)
            if not MAINBOARD_RE.match(code):
                continue
            price = parse_number(cell("price"))
            main_yuan = parse_number(cell("main"))
            amount_yuan = parse_number(cell("amount"))
            mv_yuan = parse_number(cell("mv"))
            if price is None or main_yuan is None or not amount_yuan:
                continue
            main_wan = main_yuan / 1e4
            amount_yi = amount_yuan / 1e8
            float_mv_yi = mv_yuan / 1e8 if mv_yuan is not None else None
            chg = parse_number(cell("chg"))
            rows.append({
                "code": code,
                "name": str(cell("name") or "").strip(),
                "price": round(price, 3),
                "chg_pct": round(chg, 2) if chg is not None else None,
                "main_net_wan": round(main_wan, 2),
                "amount_yi": round(amount_yi, 4),
                "float_mv_yi": round(float_mv_yi, 2) if float_mv_yi is not None else None,
                "net_ratio_pct": round(main_wan / (amount_yi * 1e4) * 100.0, 2),
                "turnover_pct": parse_number(cell("turnover")),
                "vol_ratio": parse_number(cell("vol_ratio")),
            })
    return rows, quote_hm, raw_count


def _excluded_reason(row: Dict[str, Any], industry: Dict[str, str]) -> Optional[str]:
    code, name = row["code"], row["name"]
    if _is_st_or_s(code, name):
        return "ST/*ST/S/退"
    if not (PRICE_MIN <= row["price"] <= PRICE_MAX):
        return f"价格 {row['price']:.2f} 不在 4-15 元"
    mv = row.get("float_mv_yi")
    if mv is not None and mv >= MAX_FLOAT_MV_YI:
        return f"流通市值 {mv:.2f} 亿 >= 250 亿"
    sector = industry.get(code, "")
    text = f"{name} {sector}"
    for kw in EXCLUDED_SECTOR_KEYWORDS + EXTRA_EXCLUDED_SECTORS:
        if kw in text:
            return f"禁选板块/行业：{kw}（{sector or '名称'}）"
    return None


def _fmt_net(wan: float) -> str:
    if abs(wan) >= 1e4:
        return f"{wan / 1e4:+.2f} 亿元"
    return f"{wan:+,.0f} 万元"


def _fmt_mv(mv: Optional[float]) -> str:
    return f"{mv:.2f} 亿元" if mv is not None else "未覆盖"


def _chg_html(chg: Optional[float]) -> str:
    """红涨绿跌（A 股习惯）。"""
    if chg is None:
        return "未覆盖"
    color = "#d9001b" if chg > 0 else ("#0a8f3c" if chg < 0 else "#555555")
    arrow = "▲" if chg > 0 else ("▼" if chg < 0 else "—")
    return f'<span style="color:{color}">{chg:+.2f}% {arrow}</span>'


def _load_history(path: Path) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """读取历史 rounds；兼容首轮顶层单轮快照格式。"""
    if not path.exists():
        return [], {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], {}
    if not isinstance(data, dict):
        return [], {}
    rounds = data.get("snapshots")
    if isinstance(rounds, list) and rounds:
        return rounds, data
    return [data], data


def _diff_vs_prev(curr: Dict[str, Any], prev: Dict[str, Any], rounds: List[Dict[str, Any]]) -> Dict[str, Any]:
    """对比上一轮：新进/退出/连续净流入轮次/净额变化。"""
    def by_code(items: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        return {r["code"]: r for r in (items or [])}

    c_watch, p_watch = by_code(curr["watchlist"]), by_code(prev.get("watchlist") or [])
    c_all, p_all = by_code(curr["all_rows"]), by_code(prev.get("all_rows") or [])
    new_in = sorted(set(c_watch) - set(p_watch))
    exited = sorted(set(p_watch) - set(c_watch))
    # 连续净流入轮次：按历史各轮 all_rows 统计截至当前连续为正的轮数
    consec: Dict[str, int] = {}
    all_rounds = rounds + [curr]
    for code in c_watch:
        n = 0
        for rd in reversed(all_rounds):
            hit = by_code(rd.get("all_rows") or []).get(code)
            if hit and hit.get("main_net_wan", 0) > 0:
                n += 1
            else:
                break
        consec[code] = n
    changes: Dict[str, Any] = {}
    for code, row in c_watch.items():
        pr = p_watch.get(code) or p_all.get(code)
        changes[code] = {
            "prev_snap_time": prev.get("snap_time"),
            "prev_main_net_wan": pr["main_net_wan"] if pr else None,
            "main_net_delta_wan": round(row["main_net_wan"] - pr["main_net_wan"], 2) if pr else None,
            "prev_net_ratio_pct": pr.get("net_ratio_pct") if pr else None,
            "net_ratio_delta_pct": round(row["net_ratio_pct"] - pr["net_ratio_pct"], 2) if pr else None,
            "consecutive_inflow_rounds": consec.get(code, 0),
            "status": "新进" if code in new_in else ("连续在池" if code in p_watch else "重回"),
        }
    return {
        "prev_snap_time": prev.get("snap_time"),
        "watch_new_in": [{"code": c, "name": c_watch[c]["name"],
                          "main_net_wan": c_watch[c]["main_net_wan"],
                          "net_ratio_pct": c_watch[c]["net_ratio_pct"]} for c in new_in],
        "watch_exited": [{"code": c, "name": p_watch[c]["name"],
                          "prev_main_net_wan": p_watch[c]["main_net_wan"]} for c in exited],
        "consecutive_inflow_rounds": consec,
        "by_code": changes,
    }


def _sector_proxy(qualified: List[Dict[str, Any]], industry: Dict[str, str]) -> Dict[str, Any]:
    """池内个股主力资金按行业聚合代理（非板块真实资金口径）。"""
    agg: Dict[str, Dict[str, Any]] = {}
    for r in qualified:
        sec = industry.get(r["code"]) or "未分类"
        a = agg.setdefault(sec, {"industry": sec, "count": 0, "main_net_wan": 0.0, "amount_yi": 0.0})
        a["count"] += 1
        a["main_net_wan"] += r["main_net_wan"]
        a["amount_yi"] += r["amount_yi"]
    out = []
    for a in agg.values():
        out.append({
            "industry": a["industry"], "count": a["count"],
            "main_net_wan": round(a["main_net_wan"], 2),
            "amount_yi": round(a["amount_yi"], 4),
            "proxy_net_ratio_pct": round(a["main_net_wan"] / (a["amount_yi"] * 1e4) * 100.0, 2)
            if a["amount_yi"] > 0 else None,
        })
    out.sort(key=lambda x: -x["main_net_wan"])
    return {
        "basis": "4–15元合格池内个股主力净额按行业聚合（代理指标，非板块真实主力净额）",
        "top_industries": out[:8],
    }


def _round_display(rd: Dict[str, Any], idx: int) -> Dict[str, Any]:
    """首轮旧格式补齐展示字段（不改写原始快照）。"""
    out = dict(rd)
    out.setdefault("round_no", idx + 1)
    if "filtered_candidate_count" not in out:
        qual = [r for r in (rd.get("all_rows") or [])
                if r.get("ok_mainboard") and r.get("ok_mv_lt_250yi")
                and r.get("ok_price_4_15") and r.get("ok_net_ratio_ge_2pct")
                and not r.get("excluded_sector") and not _is_st_or_s(r.get("code", ""), r.get("name", ""))]
        out["filtered_candidate_count"] = len(qual)
        out["limit_up_list"] = [r for r in qual if r.get("limit_up")]
        out["divergence_list"] = [r for r in qual if r.get("divergence")]
    return out


def build_report(snapshot: Dict[str, Any], rounds: List[Dict[str, Any]]) -> str:
    date_dash = snapshot["date"]
    date_compact = date_dash.replace("-", "")
    watch = snapshot["watchlist"]
    limit_up = snapshot["limit_up_list"]
    divs = snapshot["divergence_list"]
    diff = snapshot.get("changes_vs_prev") or {}
    by_code = diff.get("by_code") or {}
    try:
        _qh, _qm = (int(x) for x in snapshot["quote_time"].split()[-1].split(":")[:2])
        is_final_pre_tail = 14 * 60 <= _qh * 60 + _qm < 14 * 60 + 30
    except (ValueError, IndexError, KeyError):
        is_final_pre_tail = False
    lines = [
        f"# 盘中 4–15 元资金流扫描（{date_dash}｜{snapshot['quote_time']} 行情，第 {snapshot['round_no']} 轮）",
        "",
    ]
    if is_final_pre_tail:
        lines += [
            "> **尾盘前最后观察池**：本轮为 14:30 尾盘选股前最后一轮完整资金快照，"
            f"行情时点 {snapshot['quote_time']}；此后不再追加盘中轮次，"
            "14:30 自动化运行 `src.strategy.endday_flow` 时可将本观察池作为盘面参照。",
            "",
        ]
    lines += [
        f"> **数据源与时点**：{snapshot['source']}；行情时点 {snapshot['quote_time']}（扫描落盘 {snapshot['scan_time']}，"
        f"本轮为第 {snapshot['round_no']}/{len(rounds)} 轮）。所有数字均来自该时点快照，红涨绿跌。",
        "> **用途**：为 14:30 尾盘选股自动化（`src.strategy.endday_flow`）提供盘中资金观察池与趋势线索，"
        "不替代其板块资金、N 字结构、动态权衡与妙想互查终审；**只做资金观察与候选留痕，不给买卖指令、不替 14:30 出票**。",
        "",
        "## 口径（与 14:30 尾盘前置总池一致）",
        "- 价格 4–15 元；沪深主板（600/601/603/605/000/001/002/003）；剔除 ST/*ST/S/退；"
        "剔除银行、证券、农业食品（含餐饮）板块；流通市值 < 250 亿元。",
        "- 资金质量：主力净额 / 成交额 ≥ 2%（低于视为假流入）；按净额占比与主力净额双维度排序（先占比、后净额）。",
        "- 观察池另剔除已封涨停（涨跌幅 ≥ 9.9%）；2%–5% 最优、>7% 谨慎、>8% 排除等涨幅红线留待 14:30 判定。",
        "- 主力净额为大单口径统计推断，单轮不代表趋势；须结合连续轮次与净额变化观察。",
        "",
        f"## 盘面线索（{snapshot['quote_time']}）",
        f"- 妙想筛选器返回 {snapshot['total_returned']} 只 4–15 元主力净额居前标的；"
        f"过滤后合格候选 {snapshot['filtered_candidate_count']} 只（净额占比 ≥ 2%），"
        f"其中未涨停观察池 {len(watch)} 只、已涨停资金股 {len(limit_up)} 只、资金价格背离 {len(divs)} 只。",
        f"- 观察池合计主力净额 {_fmt_net(sum(r['main_net_wan'] for r in watch))}；"
        f"净额占比最高：{watch[0]['code']} {watch[0]['name']}（{watch[0]['net_ratio_pct']:.2f}%，"
        f"{_fmt_net(watch[0]['main_net_wan'])}）" if watch else "- 观察池为空",
        f"- 较上一轮（{diff.get('prev_snap_time') or '无'}）：新进 {len(diff.get('watch_new_in') or [])} 只、"
        f"退出 {len(diff.get('watch_exited') or [])} 只；"
        f"连续净流入 ≥ 3 轮 {sum(1 for v in (diff.get('consecutive_inflow_rounds') or {}).values() if v >= 3)} 只。",
        "",
        "## 观察池（未涨停 + 净额占比 ≥ 2%，按净额占比降序）",
        "| 代码 | 名称 | 最新价 | 涨跌幅 | 主力净额 | 净额占比 | 流通市值 | 较上轮净额变化 | 连续净流入 | 备注 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in watch:
        ch = by_code.get(r["code"]) or {}
        delta = ch.get("main_net_delta_wan")
        delta_s = f"{delta:+,.0f} 万" if delta is not None else ("新进" if ch.get("status") == "新进" else "—")
        consec = ch.get("consecutive_inflow_rounds")
        notes = []
        if r.get("divergence"):
            notes.append("资金价格背离")
        if r.get("chg_pct") is not None and 2.0 <= r["chg_pct"] <= 5.0:
            notes.append("涨幅 2%–5% 区间")
        if r.get("chg_pct") is not None and r["chg_pct"] > 7.0:
            notes.append("涨幅 >7%，尾盘红线风险")
        if r.get("chg_pct") is not None and r["chg_pct"] < 0:
            notes.append("股价下跌")
        lines.append(
            f"| {r['code']} | {r['name']} | {r['price']:.2f} 元 | {_chg_html(r.get('chg_pct'))} | "
            f"{_fmt_net(r['main_net_wan'])} | {r['net_ratio_pct']:.2f}% | {_fmt_mv(r.get('float_mv_yi'))} | "
            f"{delta_s} | {consec if consec is not None else '—'} 轮 | {'；'.join(notes) or '—'} |"
        )
    lines += [
        "",
        f"> 来源：东方财富妙想 `mx_stocks_screener`，行情时点 {snapshot['quote_time']}；"
        "净额占比 = 主力净额 / 成交额。",
        "",
        f"## 已涨停资金股（{len(limit_up)} 只，不进入观察池，仅作主线热度参照）",
        "| 代码 | 名称 | 最新价 | 涨跌幅 | 主力净额 | 净额占比 | 流通市值 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in limit_up:
        lines.append(
            f"| {r['code']} | {r['name']} | {r['price']:.2f} 元 | {_chg_html(r.get('chg_pct'))} | "
            f"{_fmt_net(r['main_net_wan'])} | {r['net_ratio_pct']:.2f}% | {_fmt_mv(r.get('float_mv_yi'))} |"
        )
    lines += [
        "",
        "## 资金价格背离提示（主力净流入 + 股价下跌）",
    ]
    if divs:
        lines += ["| 代码 | 名称 | 最新价 | 涨跌幅 | 主力净额 | 净额占比 | 类型 |",
                  "|---|---|---|---|---|---|---|"]
        for r in divs:
            lines.append(
                f"| {r['code']} | {r['name']} | {r['price']:.2f} 元 | {_chg_html(r.get('chg_pct'))} | "
                f"{_fmt_net(r['main_net_wan'])} | {r['net_ratio_pct']:.2f}% | "
                f"{'已涨停池外' if r.get('limit_up') else '观察池内'} |"
            )
        lines.append("> 背离常为反向信号（大单承接 vs 抛压），需结合连续轮次与 14:30 盘面动态权衡，不可单轮定论。")
    else:
        lines.append("- 本轮合格池中无主力净流入且股价下跌的背离标的。")

    # 半小时趋势
    lines += ["", "## 半小时趋势与较上轮变化", "",
              "| 轮次 | 行情时点 | 筛选器返回 | 合格候选 | 观察池 | 涨停资金股 | 背离 | 观察池净额合计 |",
              "|---|---|---|---|---|---|---|---|"]
    for i, rd in enumerate(rounds):
        rd = _round_display(rd, i)
        w = rd.get("watchlist") or []
        lines.append(
            f"| {rd['round_no']} | {rd.get('quote_time') or rd.get('snap_time')} | "
            f"{rd.get('total_returned', '—')} | {rd.get('filtered_candidate_count', '—')} | "
            f"{len(w)} | {len(rd.get('limit_up_list') or [])} | {len(rd.get('divergence_list') or [])} | "
            f"{_fmt_net(sum(x['main_net_wan'] for x in w))} |"
        )
    lines += ["", f"**较上一轮（{diff.get('prev_snap_time') or '首轮无对比'}）**："]
    new_in = diff.get("watch_new_in") or []
    exited = diff.get("watch_exited") or []
    lines.append(f"- 新进观察池（{len(new_in)}）：" + (
        "、".join(f"{x['code']} {x['name']}（{_fmt_net(x['main_net_wan'])}，{x['net_ratio_pct']:.2f}%）" for x in new_in)
        if new_in else "无"))
    lines.append(f"- 退出观察池（{len(exited)}）：" + (
        "、".join(f"{x['code']} {x['name']}（上轮 {_fmt_net(x['prev_main_net_wan'])}）" for x in exited)
        if exited else "无"))
    consec_hi = sorted(((c, n) for c, n in (diff.get("consecutive_inflow_rounds") or {}).items() if n >= 2),
                       key=lambda x: -x[1])
    lines.append("- 连续净流入轮次 ≥ 2：" + (
        "、".join(f"{c}（{n} 轮）" for c, n in consec_hi) if consec_hi else "无（首轮或连续性不足）"))
    movers = sorted(((c, v) for c, v in by_code.items() if v.get("main_net_delta_wan") is not None),
                    key=lambda x: -abs(x[1]["main_net_delta_wan"]))[:6]
    lines.append("- 净额变化居前（万元，上轮 → 本轮）：" + (
        "、".join(f"{c} {v['main_net_delta_wan']:+,.0f}（{v['prev_main_net_wan']:+,.0f} → "
                  f"{next((r['main_net_wan'] for r in watch if r['code'] == c), 0):+,.0f}）"
                  for c, v in movers) if movers else "首轮无上轮对比"))

    # 板块资金代理与缺口
    proxy = snapshot.get("sector_proxy") or {}
    lines += ["", "## 板块资金代理与数据缺口", "",
              f"- **板块资金缺口**：{snapshot['sector_flow_note']}。",
              f"- **代理口径**：{proxy.get('basis', '池内个股主力资金聚合代理')}（仅反映本次筛选池，不代表全市场板块净额）："]
    for a in (proxy.get("top_industries") or [])[:6]:
        ratio = f"{a['proxy_net_ratio_pct']:.2f}%" if a.get("proxy_net_ratio_pct") is not None else "未覆盖"
        lines.append(f"  - {a['industry']}：{a['count']} 只，合计 {_fmt_net(a['main_net_wan'])}，"
                     f"池内合计成交额 {a['amount_yi']:.2f} 亿元，代理净额占比 {ratio}")
    lines += ["", "## 剔除与留痕"]
    for item in (snapshot.get("excluded_summary") or [])[:12]:
        lines.append(f"- {item['code']} {item['name']}：{item['reason']}")
    lines += [
        "",
        "## 与 14:30 尾盘选股衔接",
        f"快照按半小时节拍追加至 `var/intraday_flow/watch_{date_dash}.json`"
        f"（同步留存 `watch_{date_compact}.json` 别名，当前 {len(rounds)} 轮），"
        f"本文件同步刷新；{'本轮（14:00 节拍）为「尾盘前最后观察池」' if is_final_pre_tail else '14:00 为尾盘前最后一轮完整观察池'}。"
        "14:30 自动化运行 `src.strategy.endday_flow` 时"
        "可将本观察池作为盘面参照，最终以该流程的板块资金、N 字结构、动态权衡与妙想互查终审为准。",
        "",
        f"> {DISCLAIMER}",
        "",
    ]
    return "\n".join(lines)


def run(force: bool = False) -> Dict[str, Any]:
    now = datetime.now()
    today_compact = now.strftime("%Y%m%d")
    today_dash = now.strftime("%Y-%m-%d")
    trading = is_trading_day(today_compact)
    if trading is not True:
        return {"status": "not_trading_day", "date": today_dash, "calendar": trading}
    ok, window_note = _scan_windows(now)
    if not ok and not force:
        return {"status": "outside_session", "date": today_dash, "note": window_note}

    client = MXClient()
    if not client.configured:
        return {"status": "mx_unavailable", "date": today_dash}
    query = (f"{today_dash} A股最新价4-15元，今日主力净流入资金排名前50，"
             "包含股票代码、股票名称、最新价、涨跌幅、主力净额、成交额、换手率、流通市值、量比")
    raw = client.call_tool("mx_stocks_screener", query)
    raw_rows, quote_hm, raw_count = _parse_screener(raw)
    quote_time = f"{today_dash} {quote_hm}" if quote_hm else now.strftime("%Y-%m-%d %H:%M")

    # 板块资金尝试（盘中通常为空）
    sector_note = ("mx_index_block_finance_data 盘中返回空；Tushare 板块资金流仅盘后更新，"
                   "本轮无板块资金数据，以池内个股主力资金聚合做代理，不编造板块净额")
    try:
        sec_raw = client.call_tool("mx_index_block_finance_data", f"{today_dash} 今日行业板块主力净额排名前20")
        if (sec_raw or {}).get("data"):
            sector_note = f"mx_index_block_finance_data 返回 {len(sec_raw['data'])} 张板块表（需人工核口径）"
            # 盘中接口若真有数据，也如实标注为尝试结果，不用于替代 14:30 板块主线打分
    except Exception as exc:
        sector_note += f"（接口异常：{str(exc)[:80]}）"

    industry = _industry_by_code()
    qualified: List[Dict[str, Any]] = []
    excluded_summary: List[Dict[str, Any]] = []
    for r in raw_rows:
        reason = _excluded_reason(r, industry)
        if reason:
            excluded_summary.append({"code": r["code"], "name": r["name"], "reason": reason})
            continue
        if r["net_ratio_pct"] < 2.0:
            excluded_summary.append({"code": r["code"], "name": r["name"],
                                     "reason": f"净额占比 {r['net_ratio_pct']:.2f}% < 2%，疑似假流入"})
            continue
        r["limit_up"] = bool(r["chg_pct"] is not None and r["chg_pct"] >= 9.9)
        r["divergence"] = bool(r["main_net_wan"] > 0 and r["chg_pct"] is not None and r["chg_pct"] < 0)
        r["ok_price_4_15"] = True
        r["ok_mv_lt_250yi"] = True
        r["ok_mainboard"] = True
        r["ok_net_ratio_ge_2pct"] = True
        r["excluded_sector"] = None
        qualified.append(r)

    watch = sorted([r for r in qualified if not r["limit_up"]],
                   key=lambda x: (-x["net_ratio_pct"], -x["main_net_wan"]))
    limit_up_list = sorted([r for r in qualified if r["limit_up"]],
                           key=lambda x: -x["main_net_wan"])
    divs = [r for r in qualified if r["divergence"]]

    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    path = WATCH_DIR / f"watch_{today_dash}.json"
    rounds, _ = _load_history(path)
    prev = rounds[-1] if rounds else {}
    snap = {
        "round_no": len(rounds) + 1,
        "date": today_dash,
        "snap_time": now.strftime("%Y-%m-%d %H:%M"),
        "quote_time": quote_time,
        "scan_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "session": window_note,
        "source": "东方财富妙想 mx_stocks_screener（4-15元主力净额前50）",
        "criteria": {
            "price": "4-15元", "mainboard": True, "exclude_st": True,
            "exclude_sectors": ["银行", "证券", "农业食品", "餐饮"],
            "float_mv_max_yi": MAX_FLOAT_MV_YI, "min_net_ratio_pct": 2.0,
            "watch_exclude_limit_up": True,
        },
        "total_returned": raw_count,
        "mainboard_returned": len(raw_rows),
        "filtered_candidate_count": len(qualified),
        "watch_count": len(watch),
        "limit_up_count": len(limit_up_list),
        "divergence_count": len(divs),
        "sector_flow_note": sector_note,
        "sector_proxy": _sector_proxy(qualified, industry),
        "watchlist": watch,
        "limit_up_list": limit_up_list,
        "divergence_list": divs,
        "excluded_summary": excluded_summary,
        "all_rows": qualified,
    }
    snap["changes_vs_prev"] = _diff_vs_prev(snap, prev, rounds) if prev else {
        "prev_snap_time": None, "watch_new_in": [], "watch_exited": [],
        "consecutive_inflow_rounds": {}, "by_code": {}, "note": "首轮无上轮对比",
    }
    all_rounds = rounds + [snap]
    out_json = {"date": today_dash, **snap, "snapshots": all_rounds}
    payload = json.dumps(out_json, ensure_ascii=False, indent=2)
    path.write_text(payload, encoding="utf-8")
    (WATCH_DIR / f"watch_{today_compact}.json").write_text(payload, encoding="utf-8")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUTPUT_DIR / f"盘中4-15元资金流扫描_{today_dash}.md"
    report_path.write_text(build_report(snap, all_rounds), encoding="utf-8")
    return {
        "status": "ok", "round_no": snap["round_no"], "quote_time": quote_time,
        "total_returned": snap["total_returned"], "filtered_candidate_count": len(qualified),
        "watch_count": len(watch), "limit_up_count": len(limit_up_list),
        "divergence_count": len(divs), "new_in": len(snap["changes_vs_prev"]["watch_new_in"]),
        "exited": len(snap["changes_vs_prev"]["watch_exited"]),
        "json_path": str(path), "report_path": str(report_path),
    }


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
