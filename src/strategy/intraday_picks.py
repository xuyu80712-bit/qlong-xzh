"""盘中双时点推票：09:27 一进二竞价 / 14:30 尾盘选股，均过妙想互查终审。

纪律（与 mx_final_gate.py 一致，只读推荐出口）：
- 推荐前必须通过东方财富妙想互查，板别仅沪深主板（600/601/603/605/000/001/002/003），
  排除创业板（300/301）、科创板（688/689）、北交所（4/8/920）；
- 行情身份、公告逐只查询、近 7 日新闻批量查询、本地利空库三层互查；
- 任一未覆盖、数据冲突或妙想异常一律 fail-closed，不推荐未核实标的；
- 09:27 一进二承接 one_into_two 的观察池，按高开 2%~6% 竞价确认；
  14:30 尾盘复用 endday_picker 的 7 条件；
- 不足指定支数时按实际放行数输出，不放宽阈值、不硬凑；
- 不改 gain4_pick.py 选股核心，不干预既有收盘后终审与一进二研究台账。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.data.mx_client import MXClient
from src.strategy.mx_final_gate import (
    DISCLAIMER,
    OUTPUT_DIR,
    STOCK_NEWS_PATH,
    _chunks,
    _format_date,
    check_board,
    check_local_negatives,
    parse_mx_quotes,
    parse_risk_items,
)
from src.strategy.one_into_two import BID_OPEN_MAX, BID_OPEN_MIN, INTEL_DIR

PICK_ARCHIVE_DIR = OUTPUT_DIR.parent / "var" / "intraday_gate"
BID_MODE = "bid"
ENDDAY_MODE = "endday"
MODE_LABELS = {BID_MODE: "09:27 一进二竞价推票", ENDDAY_MODE: "14:30 尾盘选股推票",
               "limitup_bid": "09:30 涨停股首板/2板热度三选"}
BID_QUOTE_CLAUSE = "开盘价、最新价、涨跌幅、换手率、流通市值、主力净流入资金"
INTRADAY_PRICE_TOL = 0.01       # 盘中实时价相对容差 1%
INTRADAY_PCT_TOL = 1.0          # 盘中涨跌幅容差 1 个百分点
INTRADAY_PRICE_ABS_TOL = 0.05
ENDDAY_CANDIDATE_POOL = 12      # 先取足量候选，终审后取前 top_n


def _safe_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        f = float(value)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def check_intraday_quote(row: Dict[str, Any], mx: Optional[Dict[str, Any]],
                         mode: str) -> Tuple[List[str], List[str]]:
    """盘中行情/身份互查：返回 (阻断理由, 提示说明)。"""
    blocks: List[str] = []
    notes: List[str] = []
    if not mx:
        return ["妙想行情未覆盖，无法互查（最后一道关口不推荐未核实标的）"], notes

    local_name = str(row.get("name") or "").strip()
    mx_name = str(mx.get("name") or "").strip()
    if local_name and mx_name and local_name.replace(" ", "") != mx_name.replace(" ", ""):
        blocks.append(f"股票名称不一致：本地{local_name}／妙想{mx_name}")

    local_price = _safe_float(row.get("price"))
    mx_price = _safe_float(mx.get("last") or mx.get("close"))
    if mx_price is None:
        blocks.append("妙想最新价缺失，无法完成价格互查")
    elif local_price is not None and local_price > 0:
        if abs(mx_price - local_price) > max(INTRADAY_PRICE_ABS_TOL, local_price * INTRADAY_PRICE_TOL):
            blocks.append(f"盘中价格冲突：本地{local_price:.2f}／妙想{mx_price:.2f}")

    local_pct = _safe_float(row.get("change"))
    mx_pct = _safe_float(mx.get("pct_chg"))
    if mx_pct is None:
        blocks.append("妙想涨跌幅缺失，无法完成互查")
    elif local_pct is not None and abs(mx_pct - local_pct) > INTRADAY_PCT_TOL:
        blocks.append(f"盘中涨跌幅冲突：本地{local_pct:+.2f}%／妙想{mx_pct:+.2f}%")

    if mode == BID_MODE:
        mx_open = _safe_float(mx.get("open"))
        local_open = _safe_float(row.get("open"))
        if mx_open is None or mx_open <= 0:
            blocks.append("妙想竞价开盘价未覆盖，无法核验高开区间（不臆测）")
        elif local_open is not None and abs(local_open - mx_open) > INTRADAY_PRICE_ABS_TOL:
            blocks.append(f"竞价开盘价冲突：本地{local_open:.2f}／妙想{mx_open:.2f}")

    local_turn = _safe_float(row.get("turnover"))
    mx_turn = _safe_float(mx.get("turnover"))
    if local_turn is not None and mx_turn is not None and abs(mx_turn - local_turn) > 1.0:
        blocks.append(f"换手率冲突：本地{local_turn:.2f}%／妙想{mx_turn:.2f}%")

    local_mv = _safe_float(row.get("float_mv_yi"))
    mx_mv = _safe_float(mx.get("float_mv_yi"))
    if local_mv and mx_mv and abs(mx_mv - local_mv) / local_mv > 0.10:
        blocks.append(f"流通市值冲突：本地{local_mv:.1f}亿／妙想{mx_mv:.1f}亿")

    main_net = _safe_float(mx.get("main_net_wan"))
    if main_net is not None:
        notes.append(f"妙想主力净流入 {main_net / 1e4:+.2f} 亿元")
    return blocks, notes


def run_intraday_gate(
    candidates: List[Dict[str, Any]],
    as_of: str,
    mode: str,
    client: Optional[MXClient] = None,
    save_cache: bool = True,
) -> Dict[str, Any]:
    """盘中妙想互查终审：板别白名单 + 行情身份 + 公告/新闻/本地利空，fail-closed。"""
    as_of = str(as_of or "")
    candidates = list(candidates or [])
    gate: Dict[str, Any] = {
        "gate_name": "妙想互查·盘中最后一道关口",
        "mode": mode,
        "mode_label": MODE_LABELS.get(mode, mode),
        "as_of": as_of,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "东方财富妙想（mx_comprehensive_finance_data / mx_finance_search_notice / mx_finance_search_news）",
        "board_policy": ("仅沪深主板（600/601/603/605/000/001/002/003），"
                         "排除创业板（300/301）、科创板（688/689）、北交所（4/8/920）"),
        "mx_calls": 0,
        "approved": [], "blocked": [],
        "status": "passed", "note": "", "disclaimer": DISCLAIMER,
    }
    if not candidates:
        gate["note"] = "无候选标的，无需互查"
        return gate

    mx_client = client or MXClient()
    if not mx_client.configured:
        gate.update({
            "status": "mx_unavailable",
            "note": "妙想 API Key 未配置，按最后一道关口纪律 fail-closed：暂不推荐任何标的",
            "blocked": [{"code": r["code"], "name": r.get("name", ""),
                         "reasons": ["妙想互查不可用，未核实不推荐"], "evidence": []}
                        for r in candidates],
        })
        return gate

    date_str = _format_date(as_of)
    quotes: Dict[str, Dict[str, Any]] = {}
    risk_evidence: List[Dict[str, Any]] = []
    try:
        for batch in _chunks(candidates, 16):
            codes = "、".join(r["code"] for r in batch)
            quotes.update(parse_mx_quotes(mx_client.call_tool(
                "mx_comprehensive_finance_data", f"{date_str} {codes} {BID_QUOTE_CLAUSE}")))
            gate["mx_calls"] += 1
        # 公告逐只查询：规避单次 50 条上限在合并查询时截断漏报异动公告
        for row in candidates:
            q_notice = f"{row['code']} {row.get('name', '')} 最新公告 风险提示"
            risk_evidence.extend(parse_risk_items(
                mx_client.call_tool("mx_finance_search_notice", q_notice, extra={"size": 50}),
                [row], as_of, "东方财富公告", "notice"))
            gate["mx_calls"] += 1
        for batch in _chunks(candidates, 4):
            names = " ".join(f"{r['code']} {r.get('name', '')}" for r in batch)
            risk_evidence.extend(parse_risk_items(
                mx_client.call_tool("mx_finance_search_news", f"{names} 最新新闻 风险提示 减持 立案",
                                    extra={"size": 50}),
                batch, as_of, "东方财富资讯", "news"))
            gate["mx_calls"] += 1
    except Exception as exc:  # 妙想异常一律 fail-closed
        gate.update({
            "status": "mx_unavailable",
            "note": f"妙想互查异常（{str(exc)[:160]}），按最后一道关口纪律 fail-closed：暂不推荐任何标的",
            "blocked": [{"code": r["code"], "name": r.get("name", ""),
                         "reasons": ["妙想互查调用失败，未核实不推荐"], "evidence": []}
                        for r in candidates],
        })
        return gate

    local_neg = check_local_negatives(candidates, as_of, STOCK_NEWS_PATH)
    risk_by_code: Dict[str, List[Dict[str, Any]]] = {}
    for ev in risk_evidence:
        risk_by_code.setdefault(ev["code"], []).append(ev)
    neg_by_code: Dict[str, List[Dict[str, Any]]] = {}
    for ev in local_neg:
        neg_by_code.setdefault(ev["code"], []).append(ev)

    approved: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    for row in candidates:
        code = row["code"]
        reasons, notes = check_intraday_quote(row, quotes.get(code), mode)
        board_reason = check_board(code)
        if board_reason:
            reasons.insert(0, board_reason)
        evidences: List[Dict[str, Any]] = []
        for ev in risk_by_code.get(code, []):
            if ev["level"] == "BLOCK":
                reasons.append(f"{ev['source']}《{ev['title'][:44]}》命中风险词："
                               f"{'、'.join(ev['hard_hits'][:3])}（{ev['published'][:10]}）")
                evidences.append(ev)
            elif ev["soft_hits"]:
                notes.append(f"{ev['source']}《{ev['title'][:36]}》提示：{'、'.join(ev['soft_hits'][:2])}")
        for ev in neg_by_code.get(code, []):
            reasons.append(f"stock_news {ev['date']} 利空：{ev['detail'][:80]}")
            evidences.append(ev)
        item = dict(row)
        item["gate_notes"] = notes
        mx_rec = quotes.get(code) or {}
        for key in ("open", "last", "pct_chg", "turnover", "float_mv_yi", "main_net_wan"):
            if key in mx_rec and item.get(key) is None:
                item[key] = mx_rec[key]
        if reasons:
            blocked.append({"code": code, "name": row.get("name", ""),
                            "reasons": reasons, "evidence": evidences})
        else:
            approved.append(item)

    block_ev_count = sum(1 for ev in risk_evidence if ev.get("level") == "BLOCK")
    gate.update({
        "status": "passed" if approved else "blocked_all",
        "approved": approved, "blocked": blocked,
        "quote_checked": len(quotes), "risk_evidence_count": len(risk_evidence),
        "blocking_evidence_count": block_ev_count,
        "board_rejected": sum(1 for b in blocked if b["reasons"] and b["reasons"][0].startswith("板别不符")),
        "note": (f"板别白名单仅沪深主板；妙想互查 {gate['mx_calls']} 次：行情核对 {len(quotes)}/{len(candidates)} 只，"
                 f"归属公告/资讯 {len(risk_evidence)} 条（阻断级 {block_ev_count} 条），"
                 f"放行 {len(approved)} 只、拦截 {len(blocked)} 只；保持原相对顺序，只做风险拦截"),
    })
    if save_cache:
        PICK_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        (PICK_ARCHIVE_DIR / f"gate_{mode}_{as_of}.json").write_text(
            json.dumps(gate, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return gate


def _parse_pool_codes(items: List[str]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for text in items or []:
        parts = str(text).strip().split()
        if not parts:
            continue
        code = parts[0]
        name = " ".join(parts[1:]) if len(parts) > 1 else ""
        if code.isdigit() and len(code) == 6:
            out.append({"code": code, "name": name})
    return out


def load_bid_pool(as_of: str, pool_date: Optional[str] = None
                  ) -> Tuple[List[Dict[str, str]], Dict[str, Any], str]:
    """读取一进二最近一期观察池（refined_codes）、对应大盘档位与观察池日期。"""
    from src.strategy.one_into_two import analyze, prev_trading_day

    target = str(pool_date or prev_trading_day(as_of) or "")
    path = INTEL_DIR / f"analysis_{target}.json"
    meta: Dict[str, Any] = {}
    if not path.exists():
        cands = sorted((INTEL_DIR.glob("analysis_*.json")), reverse=True)
        for p in cands:
            d = p.stem.replace("analysis_", "")
            if d < str(as_of):
                path = p
                target = d
                break
    if not path.exists():
        res = analyze(target)
        return _parse_pool_codes(res.get("refined_codes") or []), res.get("market_regime") or {}, target
    meta = json.loads(path.read_text(encoding="utf-8"))
    return _parse_pool_codes(meta.get("refined_codes") or []), meta.get("market_regime") or {}, target


def pick_one_into_two_bid(as_of: str, top_n: int = 3, pool_date: Optional[str] = None,
                          client: Optional[MXClient] = None, save_cache: bool = True) -> Dict[str, Any]:
    """09:27 一进二竞价推票：前一日首板观察池 + 高开 2%~6% + 妙想终审。"""
    as_of = str(as_of)
    pool, regime, target = load_bid_pool(as_of, pool_date)
    result: Dict[str, Any] = {
        "mode": BID_MODE,
        "mode_label": MODE_LABELS[BID_MODE],
        "as_of": as_of,
        "pool_date": target,
        "pool_size": len(pool),
        "market_regime": regime,
        "criteria": {"bid_open_min_pct": BID_OPEN_MIN, "bid_open_max_pct": BID_OPEN_MAX},
        "data_gaps": ["集合竞价成交量当前数据源未覆盖，竞价量占前日 5%~10% / >20% 爆量无法判定，不臆测"],
        "pre_gate_results": [], "results": [],
        "final_gate": None, "target_top_n": top_n,
    }
    if not pool:
        result["final_gate"] = run_intraday_gate([], as_of, BID_MODE, client, save_cache)
        result["note"] = "无前一日一进二观察池，不出票"
        return result

    mx_client = client or MXClient()
    date_str = _format_date(as_of)
    codes = "、".join(r["code"] for r in pool)
    if not mx_client.configured:
        result["final_gate"] = run_intraday_gate(pool, as_of, BID_MODE, mx_client, save_cache)
        result["note"] = "妙想不可用，fail-closed"
        return result

    try:
        quotes = parse_mx_quotes(mx_client.call_tool(
            "mx_comprehensive_finance_data", f"{date_str} {codes} {BID_QUOTE_CLAUSE}"))
    except Exception as exc:
        result["final_gate"] = {
            "status": "mx_unavailable",
            "note": f"妙想竞价行情异常（{str(exc)[:160]}），fail-closed：暂不推荐任何标的",
            "approved": [], "blocked": [{"code": r["code"], "name": r.get("name", ""),
                                         "reasons": ["妙想互查调用失败，未核实不推荐"], "evidence": []}
                                        for r in pool],
            "mx_calls": 1,
        }
        return result

    qualified: List[Dict[str, Any]] = []
    for row in pool:
        mx = quotes.get(row["code"])
        if not mx:
            continue
        open_px = _safe_float(mx.get("open"))
        last_px = _safe_float(mx.get("last") or mx.get("close"))
        pct_chg = _safe_float(mx.get("pct_chg"))
        if not open_px or not last_px or pct_chg is None or pct_chg <= -100:
            continue
        pre_close = last_px / (1.0 + pct_chg / 100.0)
        if pre_close <= 0:
            continue
        gap_pct = (open_px - pre_close) / pre_close * 100.0
        if not (BID_OPEN_MIN <= gap_pct <= BID_OPEN_MAX):
            continue
        qualified.append({
            "code": row["code"], "name": mx.get("name") or row.get("name", ""),
            "open": open_px, "last": last_px, "pre_close": round(pre_close, 4),
            "change": pct_chg, "bid_open_pct": round(gap_pct, 2),
            "turnover": _safe_float(mx.get("turnover")),
            "float_mv_yi": _safe_float(mx.get("float_mv_yi")),
            "main_net_wan": _safe_float(mx.get("main_net_wan")),
            "bid_vol_ratio_pct": None,
        })
    # 排序：高开幅度靠近区间中值 → 流通市值小 → 代码升序
    mid = (BID_OPEN_MIN + BID_OPEN_MAX) / 2.0
    qualified.sort(key=lambda x: (abs(x["bid_open_pct"] - mid), x["float_mv_yi"] or 1e9, x["code"]))

    gate = run_intraday_gate(qualified, as_of, BID_MODE, mx_client, save_cache)
    result["pre_gate_results"] = qualified
    result["final_gate"] = gate
    result["results"] = gate["approved"][:max(1, min(top_n, 20))]
    if len(result["results"]) < top_n:
        result["note"] = (f"按高开 {BID_OPEN_MIN}%~{BID_OPEN_MAX}% 与妙想终审，"
                          f"合格放行 {len(result['results'])} 只，不足 {top_n} 只，按纪律不硬凑、不放宽阈值")
    return result


def pick_endday(as_of: str, top_n: int = 3, client: Optional[MXClient] = None,
                save_cache: bool = True) -> Dict[str, Any]:
    """14:30 尾盘选股：委派资金主线 + N 字结构链路（endday_flow），再过妙想终审。"""
    from src.strategy.endday_flow import pick_endday_flow

    return pick_endday_flow(as_of, top_n=max(1, min(top_n, 3)), client=client, save_cache=save_cache)


def render_report(result: Dict[str, Any]) -> str:
    """生成固定格式盘中推票清单（含证据、数据缺口与免责声明）。"""
    gate = result.get("final_gate") or {}
    as_of = _format_date(result.get("as_of"))
    lines = [
        f"# {result.get('mode_label', '盘中推票')}（{as_of}）", "",
        f"- 推票时间：{gate.get('checked_at', '')}｜角色：最后一道关口（妙想互查终审）",
        f"- 板别白名单：{gate.get('board_policy', '')}",
        f"- 目标：{result.get('target_top_n', 3)} 支｜选出：{len(result.get('results') or [])} 支",
        f"- 终审来源：{gate.get('source', '')}",
    ]
    if result.get("mode") == BID_MODE:
        lines.append(f"- 一进二观察池：{result.get('pool_size', 0)} 只｜"
                     f"竞价高开区间 {BID_OPEN_MIN}%~{BID_OPEN_MAX}%")
        regime = result.get("market_regime") or {}
        if regime:
            lines.append(f"- 大盘档位：{regime.get('regime_label', regime.get('regime', ''))}｜"
                         f"{regime.get('position_note', '')}")
    else:
        sel = result.get("selector") or {}
        lines.append(f"- 尾盘选股器：{sel.get('provider', '')}｜硬门槛命中 {sel.get('hard_match_total', 0)} 只｜"
                     f"候选 {sel.get('candidate_total', 0)} 只")
        if sel.get("degraded"):
            lines.append("- 降级口径：通达信选股不可用，已降级妙想；均线多头标签不覆盖")

    lines += ["", "## 一、放行清单", ""]
    rows = result.get("results") or []
    if rows:
        header = "| 代码 | 名称 | 排序依据 | 关键行情 | 终审提示 |"
        lines += [header, "|---|---|---|---|---|"]
        for r in rows:
            if result.get("mode") == BID_MODE:
                basis = f"竞价高开 {r.get('bid_open_pct', 0):+.2f}%（接近 4% 中值）"
                quote = (f"开盘 {r.get('open', 0):.2f}／现价 {r.get('last', 0):.2f}／"
                         f"涨跌幅 {r.get('change', 0):+.2f}%／换手 {r.get('turnover') or '-'}%")
            else:
                basis = r.get("matched_summary") or "尾盘 7 条件"
                quote = (f"现价 {r.get('price', 0):.2f}／涨幅 {r.get('change', 0):+.2f}%／"
                         f"量比 {r.get('volume_ratio') or '-'}／换手 {r.get('turnover') or '-'}%")
            notes = "；".join((r.get("gate_notes") or [])[:2]) or "三层互查无阻断"
            lines.append(f"| {r['code']} | {r.get('name', '')} | {basis} | {quote} | {notes} |")
    else:
        lines.append("- 无放行标的（fail-closed 或全部被拦截，按纪律不硬凑）")

    blocked = gate.get("blocked") or []
    lines += ["", "## 二、拦截清单与证据", ""]
    if blocked:
        lines += ["| 代码 | 名称 | 拦截依据 |", "|---|---|---|"]
        for b in blocked:
            reason = "；".join(b.get("reasons") or [])
            lines.append(f"| {b['code']} | {b.get('name', '')} | {reason} |")
    else:
        lines.append("- 无拦截项")

    lines += ["", "## 三、数据缺口与纪律", ""]
    for gap in result.get("data_gaps") or []:
        lines.append(f"- {gap}")
    if result.get("note"):
        lines.append(f"- {result['note']}")
    lines.append(f"- 互查统计：{gate.get('note', '')}")
    lines.append("- 只做风险拦截与证据留痕，不给买卖指令，不做隔日正向收益预测；所有结论附证据来源与时点。")
    lines += ["", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="盘中双时点推票（09:27 一进二 / 14:30 尾盘，均过妙想终审）")
    ap.add_argument("--mode", choices=[BID_MODE, ENDDAY_MODE], required=True)
    ap.add_argument("--as-of", required=True, help="交易日 YYYYMMDD")
    ap.add_argument("--top-n", type=int, default=3)
    ap.add_argument("--pool-date", default=None, help="一进二观察池日期 YYYYMMDD（仅 bid 模式）")
    ap.add_argument("--no-cache", action="store_true")
    args = ap.parse_args()

    if args.mode == BID_MODE:
        res = pick_one_into_two_bid(args.as_of, args.top_n, args.pool_date, save_cache=not args.no_cache)
        fname = f"一进二竞价推票_{args.as_of}.md"
        report = render_report(res)
    else:
        from src.strategy.endday_flow import pick_endday_flow, render_report as render_endday_report
        res = pick_endday_flow(args.as_of, args.top_n, save_cache=not args.no_cache)
        fname = f"尾盘选股推票_{args.as_of}.md"
        report = render_endday_report(res)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / fname).write_text(report, encoding="utf-8")
    gate = res.get("final_gate") or {}
    print(f"{MODE_LABELS[args.mode]}｜{args.as_of}｜候选 {len(res.get('pre_gate_results') or [])}｜"
          f"放行 {len(res.get('results') or [])}｜拦截 {len(gate.get('blocked') or [])}｜"
          f"妙想调用 {gate.get('mx_calls', 0)} 次｜报告 output/{fname}")


if __name__ == "__main__":
    main()
