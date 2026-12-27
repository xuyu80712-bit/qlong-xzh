"""集合竞价双方案选股 + 全天跟踪评估。

数据源：通达信实时行情通道（src.data.tdx_client），竞价时段返回 HQInfo.Now
（虚拟匹配价 / 开盘价）、HQInfo.LB（量比）、BspInfo 竞价匹配量与未匹配量、
ExtInfo 涨跌停价与流通股本；上一交易日收盘涨跌幅来自 var/watchlist_snapshots/。

两套方案（同一候选池各自独立打分，便于 A/B 对比）：
  A 竞价强势动量：追竞价高开 + 放量 + 资金抢筹 + 板块共振，容忍追高。
  B 温和高开性价比：只要温和高开 + 温和放量 + 昨日未过热 / 超跌回补 +
    利好 / 板块共振，主动规避高开过多与一字板，防高开低走。

产物：
  var/auction_picks/<date>.json          竞价快照 + 双方案名单（含因子与打分明细）
  var/auction_picks/<date>_track.jsonl   全天逐时点采样（append-only）
  var/auction_picks/<date>_track.json    跟踪摘要（每方案等权收益 / 胜率 / 回撤）
  output/竞价选股_<YYYYMMDD>_移交.md      9:27 移交快报

CLI： python -m src.data.auction_picks --mode auction|track|evaluate [--top 5]
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, date as _date
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.data.tdx_client import get_client
from src.data.stock_profile import setcode_of
from src.data import watchlist

ROOT = Path(__file__).resolve().parents[2]
PICK_DIR = ROOT / "var" / "auction_picks"
SNAP_DIR = ROOT / "var" / "watchlist_snapshots"
OUTPUT_DIR = ROOT / "output"
WATCHLIST = ROOT / "var" / "watchlist.json"
PROVIDER = "通达信实时行情通道 (tdx_client.quotes)"

PLANS: Dict[str, Dict[str, Any]] = {
    "A": {
        "name": "竞价强势动量（追强）",
        "logic": "竞价高开幅度 + 量比 + 竞价金额占流通市值 + 净委买 + 板块共振，追当日最强资金",
        "weights": {"gap": 30, "volume_ratio": 25, "amount_ratio": 20, "unmatched": 10, "board": 10, "limit": 5},
    },
    "B": {
        "name": "温和高开性价比（防高开低走）",
        "logic": "温和高开(0.5~4%) + 温和量比(1.5~6) + 竞价换手适中 + 昨日未过热/超跌回补 + 利好 + 板块共振 + 净委买",
        "weights": {"gap": 25, "volume_ratio": 15, "amount_ratio": 10, "prev": 15, "news": 10,
                    "board": 10, "unmatched": 10, "tradable": 5},
    },
}

TRACK_HOURS = [(9, 35), (10, 35), (11, 35), (13, 35), (14, 35), (15, 35)]


# ---------------------------------------------------------------- 工具函数
def _f(v: Any) -> Optional[float]:
    try:
        if v is None or v == "" or v == "-":
            return None
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _clip(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _ramp(v: Optional[float], lo: float, hi: float) -> float:
    """[lo, hi] 线性映射到 0~1，两端截断。"""
    if v is None:
        return 0.0
    if hi == lo:
        return 1.0 if v >= hi else 0.0
    return _clip((v - lo) / (hi - lo))


def _band(v: Optional[float], best_lo: float, best_hi: float, lo: float, hi: float) -> float:
    """钟形打分：最优区间得 1，向两端线性衰减至 0。"""
    if v is None:
        return 0.0
    if best_lo <= v <= best_hi:
        return 1.0
    if v < best_lo:
        return _clip((v - lo) / (best_lo - lo)) if best_lo > lo else 0.0
    return _clip((hi - v) / (hi - best_hi)) if hi > best_hi else 0.0


def market_phase(now: Optional[datetime] = None) -> str:
    n = now or datetime.now()
    hm = n.hour * 60 + n.minute
    if n.weekday() >= 5:
        return "休市"
    if hm < 9 * 60 + 15:
        return "盘前"
    if hm < 9 * 60 + 25:
        return "集合竞价（可撤单）"
    if hm < 9 * 60 + 30:
        return "竞价结束 / 待开盘"
    if hm < 11 * 60 + 30 or (13 * 60 <= hm < 15 * 60):
        return "盘中连续竞价"
    if hm < 13 * 60:
        return "午间休市"
    return "盘后"


def _parse_quote(code: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """把通达信原始报价解析成竞价 / 盘中统一因子字典。"""
    hq = raw.get("HQInfo") or {}
    ext = raw.get("ExtInfo") or {}
    base = raw.get("BaseInfo") or {}
    bsp = raw.get("BspInfo") or []
    b0 = bsp[0] if bsp and isinstance(bsp[0], dict) else {}
    b1 = bsp[1] if len(bsp) > 1 and isinstance(bsp[1], dict) else {}

    price = _f(hq.get("Now")) or _f(hq.get("Close"))
    prev_close = _f(hq.get("Close"))
    zt = _f(ext.get("ZTPrice"))
    dt = _f(ext.get("DTPrice"))
    ltgb = _f(ext.get("LTGB"))  # 万股
    buy0 = _f(b0.get("BuyV")) or 0.0     # 竞价匹配量（手）
    sell0 = _f(b0.get("SellV")) or 0.0
    buy1 = _f(b1.get("BuyV")) or 0.0    # 未匹配委买（手）
    sell1 = _f(b1.get("SellV")) or 0.0
    unit = _f(base.get("Unit")) or 100.0

    gap = (price - prev_close) / prev_close * 100 if price and prev_close else None
    lots = buy0 if buy0 > 0 else sell0
    amount = lots * unit * price if lots and price else None
    float_shares = ltgb * 10000 if ltgb else None
    amount_ratio = (amount / (float_shares * prev_close) * 100) if (amount and float_shares and prev_close) else None
    turnover = (lots * unit / float_shares * 100) if (lots and float_shares) else None
    unmatched = (buy1 - sell1) / lots if lots else None
    distance_zt = (zt - price) / price * 100 if (zt and price) else None
    # 真一字涨停：竞价价 = 涨停价 且 未匹配委买远大于匹配量（买不到）；
    # 仅涨停开盘但匹配量正常的不算一字，A 方案可入选并单独标注风险。
    at_limit = bool(zt and price and abs(zt - price) < 0.005)
    one_word = bool(at_limit and lots and (buy1 - sell1) > lots * 0.5)
    phase = market_phase()
    quote_stage = "竞价过程（BspInfo 为虚拟匹配量）" if phase in ("集合竞价（可撤单）", "竞价结束 / 待开盘") else "连续竞价（BspInfo 为五档盘口量）"

    t = str(hq.get("HQTime") or "").zfill(6)
    return {
        "code": code,
        "name": (base.get("Name") or "").strip(),
        "as_of": str(hq.get("HQDate") or ""),
        "time": f"{t[:2]}:{t[2:4]}:{t[4:6]}" if len(t) == 6 else t,
        "price": price,
        "prev_close": prev_close,
        "gap_pct": gap,
        "volume_ratio": _f(hq.get("LB")),
        "avg_price": _f(hq.get("Average")),
        "auction_lots": lots,
        "auction_amount_yuan": amount,
        "auction_amount_ratio_pct": amount_ratio,
        "auction_turnover_pct": turnover,
        "unmatched_buy_ratio": unmatched,
        "limit_up": zt,
        "limit_down": dt,
        "distance_to_limit_up_pct": distance_zt,
        "market_cap_yuan": _f(ext.get("ZSZ")),
        "float_shares": float_shares,
        "quote_stage": quote_stage,
        "at_limit_up": at_limit,
        "is_one_word_limit": one_word,
    }


def fetch_quotes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    c = get_client()
    out: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, str] = {}
    for code in codes:
        try:
            raw = c.quotes(code, setcode_of(code))
            if not raw:
                raise ValueError("空报价")
            out[code] = _parse_quote(code, raw)
        except Exception as exc:  # 单只失败不影响整体，留痕
            errors[code] = f"{type(exc).__name__}: {str(exc)[:120]}"
    if errors:
        out["_errors"] = errors  # type: ignore[assignment]
    return out


def _candidates(universe: str = "watchlist") -> Dict[str, Dict[str, str]]:
    """候选池：正式口径为「昨日首板」（first_board），watchlist 为原 27 只对照口径。"""
    if universe == "first_board":
        from src.strategy import first_board
        pool = first_board.load_pool()
        if pool and pool.get("first_board"):
            return first_board.candidates_from_pool(pool)
    wl = json.loads(WATCHLIST.read_text(encoding="utf-8"))
    out: Dict[str, Dict[str, str]] = {}
    for b in wl.get("boards", []):
        for s in b.get("stocks", []):
            out[s["code"]] = {"name": s["name"], "board": b["board"]}
    return out


def _prev_snapshot() -> Dict[str, Any]:
    files = sorted(SNAP_DIR.glob("*.json"))
    if not files:
        return {"date": None, "items": {}}
    p = files[-1]
    data = json.loads(p.read_text(encoding="utf-8"))
    return {"date": data.get("date"), "items": {i["code"]: i for i in data.get("items", [])}}


# ---------------------------------------------------------------- 双方案打分（纯函数）
def score_plan_a(q: Dict[str, Any], board_avg: Optional[float]) -> Dict[str, Any]:
    w = PLANS["A"]["weights"]
    f = {
        "gap": _ramp(q.get("gap_pct"), 0.0, 9.0),
        "volume_ratio": _ramp(q.get("volume_ratio"), 1.0, 8.0),
        "amount_ratio": _ramp(q.get("auction_amount_ratio_pct"), 0.05, 1.2),
        "unmatched": _ramp(q.get("unmatched_buy_ratio"), 0.0, 1.5),
        "board": _ramp(board_avg, 0.0, 5.0),
        "limit": _clip((6.0 - (q.get("distance_to_limit_up_pct") or 99)) / 6.0),
    }
    parts = {k: round(w[k] * v, 2) for k, v in f.items()}
    score = round(sum(parts.values()), 2)
    reasons = []
    if q.get("gap_pct") is not None and q["gap_pct"] > 0:
        reasons.append(f"竞价高开 {q['gap_pct']:+.2f}%")
    if q.get("volume_ratio"):
        reasons.append(f"量比 {q['volume_ratio']:.2f}")
    if q.get("auction_amount_ratio_pct") is not None:
        reasons.append(f"竞价额/流通市值 {q['auction_amount_ratio_pct']:.3f}%")
    if q.get("unmatched_buy_ratio") is not None and q["unmatched_buy_ratio"] > 0:
        reasons.append(f"净委买/匹配量 {q['unmatched_buy_ratio']:.2f}")
    return {"score": score, "parts": parts, "factors": f, "reasons": reasons}


def score_plan_b(q: Dict[str, Any], board_avg: Optional[float], prev: Optional[Dict[str, Any]],
                 news_hit: bool) -> Dict[str, Any]:
    w = PLANS["B"]["weights"]
    prev_chg = (prev or {}).get("change_pct")
    f = {
        "gap": _band(q.get("gap_pct"), 0.5, 4.0, -3.0, 7.0),
        "volume_ratio": _band(q.get("volume_ratio"), 1.5, 6.0, 0.5, 12.0),
        "amount_ratio": _band(q.get("auction_amount_ratio_pct"), 0.05, 0.6, 0.0, 1.5),
        "prev": _clip((3.0 - (prev_chg if prev_chg is not None else 0.0)) / 9.0),
        "news": 1.0 if news_hit else 0.0,
        "board": _ramp(board_avg, 0.0, 5.0),
        "unmatched": _ramp(q.get("unmatched_buy_ratio"), 0.0, 1.5),
        "tradable": 0.0 if q.get("is_one_word_limit") else 1.0,
    }
    parts = {k: round(w[k] * v, 2) for k, v in f.items()}
    score = round(sum(parts.values()), 2)
    reasons = []
    if q.get("gap_pct") is not None:
        reasons.append(f"竞价涨幅 {q['gap_pct']:+.2f}%（{'温和区间' if 0.5 <= q['gap_pct'] <= 4 else '边缘区间'}）")
    if q.get("volume_ratio"):
        reasons.append(f"量比 {q['volume_ratio']:.2f}")
    if prev_chg is not None:
        reasons.append(f"昨日 {prev_chg:+.2f}%" + ("（涨停，不计超跌回补分）" if prev_chg >= 5 else "（未过热/超跌回补加分）"))
    if news_hit:
        reasons.append("本地利好报告命中")
    return {"score": score, "parts": parts, "factors": f, "reasons": reasons}


def hard_filter(plan: str, q: Dict[str, Any]) -> List[str]:
    """返回被排除的原因列表（空 = 通过）。"""
    out: List[str] = []
    gap, lb = q.get("gap_pct"), q.get("volume_ratio")
    if q.get("price") is None or q.get("prev_close") is None:
        out.append("无有效竞价价")
    if plan == "A":
        if gap is None or gap <= 0:
            out.append("竞价未高开")
        if lb is None or lb < 1.0:
            out.append("量比不足 1")
        if q.get("is_one_word_limit"):
            out.append("一字涨停不可买入")
    else:
        if gap is None or gap > 7.0 or gap < -3.0:
            out.append("高开过多或明显低开")
        if lb is None or lb < 1.0:
            out.append("量比不足 1")
        if lb is not None and lb > 12.0:
            out.append("量比过热 >12")
        if q.get("is_one_word_limit"):
            out.append("一字涨停不可买入")
    return out


def build_picks(payload: Dict[str, Any], top: int = 5) -> Dict[str, Any]:
    """payload: {quotes, candidates, prev_snapshot, generated_at, market_phase} → 完整竞价结果。"""
    quotes: Dict[str, Any] = {k: v for k, v in payload["quotes"].items() if not k.startswith("_")}
    cands: Dict[str, Dict[str, str]] = payload["candidates"]
    prev_map: Dict[str, Any] = payload["prev_snapshot"]["items"]

    # 板块竞价共振（用全体候选的竞价涨幅均值）
    board_gaps: Dict[str, List[float]] = {}
    for code, meta in cands.items():
        q = quotes.get(code)
        if q and q.get("gap_pct") is not None:
            board_gaps.setdefault(meta["board"], []).append(q["gap_pct"])
    board_avg = {b: round(sum(v) / len(v), 4) for b, v in board_gaps.items() if v}

    rows: List[Dict[str, Any]] = []
    for code, meta in cands.items():
        q = quotes.get(code) or {"code": code, "name": meta["name"]}
        prev = prev_map.get(code) or {}
        news_hit = "有利好" in (prev.get("flags") or [])
        sa = score_plan_a(q, board_avg.get(meta["board"]))
        sb = score_plan_b(q, board_avg.get(meta["board"]), prev, news_hit)
        rows.append({
            **q, "board": meta["board"], "list_name": meta["name"],
            "prev_change_pct": prev.get("change_pct"), "news_hit": news_hit,
            "board_avg_gap_pct": board_avg.get(meta["board"]),
            "excluded": {"A": hard_filter("A", q), "B": hard_filter("B", q)},
            "scores": {"A": sa, "B": sb},
        })

    plans: Dict[str, Any] = {}
    for key, cfg in PLANS.items():
        eligible = [r for r in rows if not r["excluded"][key]]
        ranked = sorted(eligible, key=lambda r: (-r["scores"][key]["score"], r["code"]))
        plans[key] = {
            **cfg,
            "eligible_count": len(eligible),
            "excluded_count": len(rows) - len(eligible),
            "picks": [{
                "code": r["code"], "name": r["name"] or r["list_name"], "board": r["board"],
                "auction_price": r.get("price"), "prev_close": r.get("prev_close"),
                "gap_pct": r.get("gap_pct"), "volume_ratio": r.get("volume_ratio"),
                "auction_amount_yuan": r.get("auction_amount_yuan"),
                "auction_amount_ratio_pct": r.get("auction_amount_ratio_pct"),
                "score": r["scores"][key]["score"], "parts": r["scores"][key]["parts"],
                "reasons": r["scores"][key]["reasons"],
                "is_one_word_limit": r.get("is_one_word_limit"),
            } for r in ranked[:top]],
        }

    times = sorted({r.get("time") for r in rows if r.get("time")})
    return {
        "date": payload["date"],
        "generated_at": payload["generated_at"],
        "market_phase": payload["market_phase"],
        "quote_time": times[-1] if times else None,
        "as_of": (rows[0].get("as_of") if rows else payload["date"]),
        "provider": PROVIDER,
        "candidate_source": "var/watchlist.json（G:/表格_20261225.csv 导入的 6 板块 / 27 只）",
        "prev_snapshot_date": payload["prev_snapshot"]["date"],
        "top_n": top,
        "candidate_count": len(cands),
        "quoted_count": sum(1 for code in cands if (quotes.get(code) or {}).get("price") is not None),
        "quote_errors": payload["quotes"].get("_errors") or {},
        "board_avg_gap_pct": board_avg,
        "plans": plans,
        "universe": rows,
        "notes": [
            "竞价价为通达信 HQInfo.Now（9:15-9:25 虚拟匹配价，9:25 后为最终开盘价），非收盘价",
            "竞价量取 BspInfo[0].BuyV/SellV（手），竞价额 = 手数 × Unit × 竞价价",
            "一字涨停标为不可买入，A/B 两方案均排除；来源名称与清单名称不一致时以 6 位代码为准",
        ],
    }


def _parse_mx_intraday(data: Dict[str, Any], cands: Dict[str, Dict[str, str]]) -> Dict[str, Dict[str, Any]]:
    """解析妙想盘中实时行情 sheet（columns 含时间戳与代码列，items 为指标行）。"""
    import re
    time_re = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s*$")
    code_re = re.compile(r"\(?(\d{6})\.(?:SZ|SH|BJ)\)?")
    out: Dict[str, Dict[str, Any]] = {}
    label_map = {"最新价": "price", "涨跌幅": "change_pct", "成交额": "amount_yuan"}
    for sheet in (data.get("data") or []):
        if not isinstance(sheet, dict):
            continue
        cols = [str(c) for c in (sheet.get("columns") or [])]
        stamp = None
        pairs: List[Tuple[int, str]] = []  # (items 中的值下标, code)
        for idx, col in enumerate(cols):
            m = time_re.match(col)
            if m:
                stamp = f"{m.group(1)} {m.group(2)}"
                continue
            cm = code_re.search(col)
            if cm:
                pairs.append((idx, cm.group(1)))
        if not pairs:
            continue
        for row in (sheet.get("items") or []):
            if not isinstance(row, list) or not row:
                continue
            key = label_map.get(str(row[0]).strip())
            if not key:
                continue
            for idx, code in pairs:
                if idx >= len(row):
                    continue
                v = watchlist.parse_number(row[idx])
                if v is None and len(pairs) == 1 and len(row) == 2:
                    # 单只股票 sheet：columns=[代码, 时间]，items=[指标, 值]
                    v = watchlist.parse_number(row[1])
                if v is None:
                    continue
                d = out.setdefault(code, {"code": code, "name": cands.get(code, {}).get("name", ""),
                                         "board": cands.get(code, {}).get("board"),
                                         "as_of": stamp, "time": (stamp or "")[-5:] + ":00",
                                         "provider": "东方财富妙想 mx_ashare_finance_data（盘中实时）"})
                d[key] = v
    return out


def fetch_intraday_mx(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """通达信配额耗尽时的盘中行情备用通道（一次批量，最多 500 只）。"""
    from src.data.mx_client import MXClient
    cands = _candidates()
    query = "、".join(f"{cands.get(c, {}).get('name', '')}({c})" for c in codes) + " 最新价、涨跌幅、成交额"
    data = MXClient().call(query)
    out = _parse_mx_intraday(data, cands)
    for code, q in out.items():
        q.setdefault("gap_pct", q.get("change_pct"))
    return out


# ---------------------------------------------------------------- 落盘 / 报告
def _save(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run_auction(top: int = 5, use_pre0925_volume: bool = True,
                universe: str = "first_board", quotes_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """正式口径 universe='first_board'（昨日首板池）；'watchlist' 为原 27 只对照口径。
    quotes_override 可复用已有竞价采样，避免重复取数（通道配额紧张时使用）。"""
    cands = _candidates(universe)
    quotes = dict(quotes_override) if quotes_override is not None else fetch_quotes(list(cands))
    live_ok = sum(1 for k, v in quotes.items() if not k.startswith("_") and v.get("price") is not None)
    pre_path = PICK_DIR / f"{datetime.now().strftime('%Y-%m-%d')}_pre0925.json"
    fallback: Dict[str, Any] = {}
    # 上游取数失败（配额耗尽 / 通道异常）时，回退到 09:24 竞价末段真实采样，
    # 明确标注为竞价虚拟匹配价而非最终开盘价，绝不编造 9:25 之后的数据。
    if live_ok < len(cands) / 2 and pre_path.exists():
        pre = json.loads(pre_path.read_text(encoding="utf-8"))
        pre_quotes = pre.get("quotes") or {}
        pre_ok = sum(1 for k, v in pre_quotes.items() if not k.startswith("_") and v.get("price") is not None)
        if pre_ok > live_ok:
            fallback = {
                "used": True, "reason": f"实时通道仅 {live_ok}/{len(cands)} 只有效（{list((quotes.get('_errors') or {}).values())[:1]}）",
                "source": pre_path.name, "sampled_at": pre.get("sampled_at"),
                "coverage": f"{pre_ok}/{len(cands)}",
                "caveat": "竞价价为 09:24 竞价末段虚拟匹配价，非 09:25 最终开盘价；开盘后实际价格可能有偏差",
            }
            quotes = dict(pre_quotes)
    # 9:25 之后 BspInfo[0] 变成五档买一挂单量，不再是集合竞价成交量；
    # 若已保存竞价末段（09:24）采样，则用其竞价量因子回填，保证口径正确。
    merged_pre: List[str] = []
    if use_pre0925_volume and market_phase() not in ("盘前", "集合竞价（可撤单）") and pre_path.exists():
        pre = json.loads(pre_path.read_text(encoding="utf-8")).get("quotes") or {}
        for code, q in quotes.items():
            if code.startswith("_") or code not in pre:
                continue
            p = pre[code]
            if p.get("auction_lots"):
                q["post_open_bid_lots"] = q.get("auction_lots")
                for k in ("auction_lots", "auction_amount_yuan", "auction_amount_ratio_pct",
                          "auction_turnover_pct", "unmatched_buy_ratio"):
                    q[k] = p.get(k)
                merged_pre.append(code)
    now = datetime.now()
    payload = {
        "date": now.strftime("%Y-%m-%d"),
        "generated_at": now.isoformat(timespec="seconds"),
        "market_phase": market_phase(now),
        "quotes": quotes,
        "candidates": cands,
        "prev_snapshot": _prev_snapshot(),
    }
    result = build_picks(payload, top=top)
    result["universe_mode"] = universe
    if universe == "first_board":
        from src.strategy import first_board
        pool = first_board.load_pool() or {}
        base = pool.get("base_date") or "上一交易日"
        if pool.get("first_board_count"):
            result["candidate_source"] = (f"昨日（{base}）首板池 "
                                         f"var/auction_picks/prev_day_first_board.json，"
                                         f"{pool.get('first_board_count')} 只；"
                                         f"剔除连板 {pool.get('excluded_count') or 0} 只")
            result["notes"].append("候选池口径：早盘选股在昨日首板基础上进行；连续涨停天数≥2 的连板股已剔除")
        else:
            result["candidate_source"] = (f"昨日（{base}）首板池为空（涨停股均为连板或无涨停），"
                                          f"回退关注池 {len(cands)} 只")
            result["notes"].append("候选池口径：昨日首板池为空，本次按关注池全量选股")
        result["pool_source"] = {"provider": pool.get("provider"), "base_date": pool.get("base_date"),
                                 "definition": pool.get("definition"),
                                 "excluded": [{"code": x["code"], "name": x["name"], "streak_days": x["streak_days"]}
                                              for x in (pool.get("excluded_limit_up") or [])]}
    if quotes_override is not None and not fallback:
        fallback = {"used": True, "reason": "复用 09:24 竞价末段采样（未重复调用行情通道）",
                    "source": pre_path.name, "sampled_at": None, "coverage": f"{live_ok}/{len(cands)}",
                    "caveat": "竞价价为 09:24 竞价末段虚拟匹配价，非 09:25 最终开盘价；开盘后实际价格可能有偏差"}
    result["data_fallback"] = fallback
    if fallback:
        result["notes"].append(f"⚠ 数据回退：{fallback['reason']}；改用 {fallback['source']}（{fallback['coverage']}）")
        result["notes"].append(fallback["caveat"])
    result["merged_pre0925_volume_codes"] = merged_pre
    if merged_pre:
        result["notes"].append(f"竞价量因子回填自 09:24 竞价末段采样（{len(merged_pre)} 只），9:25 后盘口量另记为 post_open_bid_lots")
    suffix = "" if universe == "watchlist" else "_first_board"
    _save(PICK_DIR / f"{result['date']}{suffix}.json", result)
    _write_handover(result, output_name=(f"竞价选股_{result['date'].replace('-', '')}_首板口径.md"
                                         if universe == "first_board" else None))
    return result


def _pct(v: Optional[float]) -> str:
    return "—" if v is None else f"{v:+.2f}%"


def _money(v: Optional[float]) -> str:
    if v is None:
        return "—"
    return f"{v / 1e8:.2f}亿" if abs(v) >= 1e8 else f"{v / 1e4:.0f}万"


def _write_handover(r: Dict[str, Any], output_name: Optional[str] = None) -> Path:
    L: List[str] = []
    fb = r.get("universe_mode") == "first_board"
    L.append(f"# 集合竞价双方案选股 · {r['date']}" + ("（昨日首板口径）" if fb else "（关注池 27 只对照口径）"))
    L.append("")
    L.append(f"> 生成时间 {r['generated_at']}｜行情时点 {r['as_of']} {r['quote_time'] or ''}｜市场状态 {r['market_phase']}")
    L.append(f"> 数据来源：{r['provider']}；候选池：{r['candidate_source']}；上一交易日快照 {r['prev_snapshot_date'] or '无'}")
    L.append(f"> 取数覆盖 {r['quoted_count']}/{r['candidate_count']} 只；竞价价为虚拟匹配价 / 开盘价，非收盘价")
    if r.get("data_fallback", {}).get("used"):
        f = r["data_fallback"]
        L.append(f"> ⚠ **数据回退**：{f['reason']}；改用 {f['source']}（{f['coverage']}，采样于 {f.get('sampled_at') or '09:24'}）。{f['caveat']}")
    if fb and r.get("pool_source"):
        ps = r["pool_source"]
        def _fmt_excl(x):
            return (f"{x['name']}({x['code']}，连板 {x['streak_days']:.0f} 天)"
                    if x.get("streak_days") is not None else f"{x['name']}({x['code']})")
        ex = "、".join(_fmt_excl(x) for x in ps["excluded"]) or "无"
        L.append(f"> 首板判定：{ps['definition']}；依据 {ps['provider']}（{ps['base_date']} 收盘）；剔除连板股：{ex}")
    L.append("")
    L.append("## 一、两套方案定义")
    L.append("")
    L.append("| 方案 | 名称 | 打分逻辑 | 权重 | 硬过滤 |")
    L.append("|---|---|---|---|---|")
    L.append(f"| A | {r['plans']['A']['name']} | {r['plans']['A']['logic']} | {r['plans']['A']['weights']} | 竞价必须高开、量比≥1、排除一字涨停 |")
    L.append(f"| B | {r['plans']['B']['name']} | {r['plans']['B']['logic']} | {r['plans']['B']['weights']} | 高开≤7%且低开≥-3%、量比 1~12、排除一字涨停 |")
    L.append("")
    L.append("## 二、双方案移交名单")
    L.append("")
    for key in ("A", "B"):
        p = r["plans"][key]
        L.append(f"### 方案 {key}：{p['name']}（合格 {p['eligible_count']} 只，取前 {len(p['picks'])}）")
        L.append("")
        L.append("| 排名 | 代码 | 名称 | 板块 | 竞价价 | 竞价涨幅 | 量比 | 竞价额 | 得分 | 入选依据 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|")
        for n, x in enumerate(p["picks"], 1):
            L.append(f"| {n} | {x['code']} | {x['name']} | {x['board']} | {x['auction_price'] if x['auction_price'] is not None else '—'} | "
                     f"{_pct(x['gap_pct'])} | {x['volume_ratio']:.2f} | {_money(x['auction_amount_yuan'])} | "
                     f"{x['score']:.2f} | {'；'.join(x['reasons']) or '—'} |")
        L.append("")
    overlap = sorted(set(x["code"] for x in r["plans"]["A"]["picks"]) & set(x["code"] for x in r["plans"]["B"]["picks"]))
    L.append(f"两方案重合标的：{'、'.join(overlap) if overlap else '无'}（重合越少，A/B 对比越有辨识度）")
    L.append("")
    L.append("## 三、板块竞价共振")
    L.append("")
    L.append("| 板块 | 竞价平均涨幅 |")
    L.append("|---|---|")
    for b, v in sorted(r["board_avg_gap_pct"].items(), key=lambda kv: -kv[1]):
        L.append(f"| {b} | {_pct(v)} |")
    L.append("")
    L.append("## 四、全候选池竞价明细（27 只）")
    L.append("")
    L.append("| 代码 | 名称 | 板块 | 昨收 | 竞价价 | 竞价涨幅 | 量比 | 竞价额/流通市值 | 距涨停 | A分 | B分 | 过滤原因 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for x in sorted(r["universe"], key=lambda y: -(y["scores"]["A"]["score"])):
        ex = "；".join(f"{k}:{','.join(v)}" for k, v in x["excluded"].items() if v) or "—"
        L.append(
            f"| {x['code']} | {x['name'] or x['list_name']} | {x['board']} | "
            f"{x.get('prev_close') if x.get('prev_close') is not None else '—'} | "
            f"{x.get('price') if x.get('price') is not None else '—'} | {_pct(x.get('gap_pct'))} | "
            f"{(f'{x['volume_ratio']:.2f}' if x.get('volume_ratio') is not None else '—')} | "
            f"{(f'{x['auction_amount_ratio_pct']:.3f}%' if x.get('auction_amount_ratio_pct') is not None else '—')} | "
            f"{(f'{x['distance_to_limit_up_pct']:.2f}%' if x.get('distance_to_limit_up_pct') is not None else '—')} | "
            f"{x['scores']['A']['score']:.2f} | {x['scores']['B']['score']:.2f} | {ex} |"
        )
    L.append("")
    L.append("## 五、执行与跟踪口径")
    L.append("")
    L.append("- 移交后按竞价价（开盘价）作为两套方案的等权买入基准，全天按 9:35 / 10:35 / 11:35 / 13:35 / 14:35 / 15:35 采样。")
    L.append(f"- 收盘评估口径：等权组合收益、胜率、相对 27 只关注池等权基准的超额、盘中最大回撤，判定哪套方案更合适。")
    L.append("- 全天跟踪与收盘评估由自动化执行，结果落 `var/auction_picks/<date>_track.json` 与快报。")
    for note in r["notes"]:
        L.append(f"- {note}")
    if r["quote_errors"]:
        L.append(f"- 取数失败：{r['quote_errors']}（失败标的不参与打分，不编造）")
    L.append("")
    L.append("> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。")
    L.append("")
    path = OUTPUT_DIR / (output_name or f"竞价选股_{r['date'].replace('-', '')}_移交.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 全天跟踪
def run_track() -> Dict[str, Any]:
    now = datetime.now()
    d = now.strftime("%Y-%m-%d")
    # 主采样池取 27 只对照口径结果（覆盖首板池全部标的）；无对照结果时才用正式口径结果。
    p = PICK_DIR / f"{d}.json"
    if not p.exists():
        p = PICK_DIR / f"{d}_first_board.json"
    if not p.exists():
        raise SystemExit(f"缺少当日竞价结果：{p}，请先运行 --mode auction")
    r = json.loads(p.read_text(encoding="utf-8"))
    codes = sorted({x["code"] for k in ("A", "B") for x in r["plans"][k]["picks"]} |
                   {x["code"] for x in r["universe"]})
    quotes = fetch_quotes(sorted(codes))
    qmap = {k: v for k, v in quotes.items() if not k.startswith("_")}
    base = {x["code"]: x.get("price") for x in r["universe"]}
    provider = PROVIDER
    fallback_note: Optional[str] = None
    if len(qmap) < len(codes) / 2:
        # 通达信配额耗尽 / 通道异常 → 东方财富妙想直连盘中实时行情备用通道
        try:
            mx = fetch_intraday_mx(sorted(codes))
        except Exception as exc:
            mx = {}
        if len(mx) >= len(codes) / 2:
            qmap = mx
            provider = "东方财富妙想 mx_ashare_finance_data（盘中实时，经 MXClient 直连）"
            fallback_note = f"通达信通道配额耗尽，盘中价改由妙想直连取数（{len(mx)}/{len(codes)} 只），基准仍为 09:24 竞价价"
        else:
            # 两条通道都不可用：不写空样本、不编造价格，保留上一份摘要
            err = (quotes.get("_errors") or {})
            reason = next(iter(err.values()), "行情通道无有效报价")
            with (PICK_DIR / f"{d}_track_errors.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{datetime.now().isoformat(timespec='seconds')}] 采样跳过，有效 {len(qmap)}/{len(codes)}：{reason}\n")
            tp = PICK_DIR / f"{d}_track.json"
            return json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {
                "date": d, "sample_count": 0, "error": reason,
                "conclusion": {"verdict": "数据不足", "reason": reason,
                               "A": {"avg_ret_pct": None}, "B": {"avg_ret_pct": None}, "universe_avg_ret_pct": None},
            }

    sample: Dict[str, Any] = {
        "sampled_at": now.isoformat(timespec="seconds"),
        "date": d,
        "market_phase": market_phase(now),
        "quote_time": sorted({v.get("time") for v in qmap.values() if v.get("time")})[-1] if qmap else None,
        "provider": provider,
        "fallback_note": fallback_note,
        "returns": {},
    }
    for code, q in qmap.items():
        b, p = base.get(code), q.get("price")
        sample["returns"][code] = {
            "name": q.get("name"), "board": next((x["board"] for x in r["universe"] if x["code"] == code), None),
            "auction_price": b, "price": p,
            "ret_from_auction_pct": round((p - b) / b * 100, 4) if (b and p) else None,
            "intraday_change_pct": q.get("gap_pct"),
        }
    with (PICK_DIR / f"{d}_track.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(sample, ensure_ascii=False) + "\n")

    history = [json.loads(l) for l in (PICK_DIR / f"{d}_track.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    summary = _summarize(r, history)
    _save(PICK_DIR / f"{d}_track.json", summary)
    # 正式口径「昨日首板」：复用同一次采样的收益数据，额外生成首板池口径摘要，不重复取数
    fbp = PICK_DIR / f"{d}_first_board.json"
    if fbp.exists():
        fbr = json.loads(fbp.read_text(encoding="utf-8"))
        fb_summary = _summarize(fbr, history)
        fb_summary["universe_mode"] = "first_board"
        fb_summary["candidate_source"] = fbr.get("candidate_source")
        _save(PICK_DIR / f"{d}_first_board_track.json", fb_summary)
    return summary


def _max_drawdown(seq: List[float]) -> Optional[float]:
    """收益/净值曲线的最大回撤（遍历每个时点的峰值→谷值，返回 ≤0；空序列返回 None）。"""
    if not seq:
        return None
    peak = seq[0]
    mdd = 0.0
    for v in seq:
        peak = max(peak, v)
        mdd = min(mdd, v - peak)
    return round(mdd, 4)


def _summarize(r: Dict[str, Any], history: List[Dict[str, Any]]) -> Dict[str, Any]:
    last = history[-1]["returns"] if history else {}

    def stats(codes: List[str]) -> Dict[str, Any]:
        rets = [last[c]["ret_from_auction_pct"] for c in codes if c in last and last[c]["ret_from_auction_pct"] is not None]
        seq = []
        for h in history:
            xs = [h["returns"][c]["ret_from_auction_pct"] for c in codes
                  if c in h["returns"] and h["returns"][c]["ret_from_auction_pct"] is not None]
            if xs:
                seq.append(round(sum(xs) / len(xs), 4))
        return {
            "codes": codes,
            "avg_ret_pct": round(sum(rets) / len(rets), 4) if rets else None,
            "win_rate_pct": round(sum(1 for x in rets if x > 0) / len(rets) * 100, 2) if rets else None,
            "best": (max(rets) if rets else None), "worst": (min(rets) if rets else None),
            "equity_curve_pct": seq,
            "max_drawdown_pct": _max_drawdown(seq),
        }

    plans = {k: stats([x["code"] for x in r["plans"][k]["picks"]]) for k in ("A", "B")}
    universe = stats([x["code"] for x in r["universe"]])
    for k in plans:
        plans[k]["excess_vs_universe_pct"] = (round(plans[k]["avg_ret_pct"] - universe["avg_ret_pct"], 4)
                                              if plans[k]["avg_ret_pct"] is not None and universe["avg_ret_pct"] is not None else None)
    return {
        "date": r["date"], "updated_at": datetime.now().isoformat(timespec="seconds"),
        "market_phase": market_phase(),
        "as_of_auction": f"{r['as_of']} {r['quote_time'] or ''}",
        "provider": (history[-1].get("provider") if history else PROVIDER),
        "last_fallback_note": (history[-1].get("fallback_note") if history else None),
        "sample_count": len(history),
        "samples": [{"sampled_at": h["sampled_at"], "quote_time": h.get("quote_time"),
                     "market_phase": h.get("market_phase"),
                     "A_avg_ret_pct": _avg(h, [x["code"] for x in r["plans"]["A"]["picks"]]),
                     "B_avg_ret_pct": _avg(h, [x["code"] for x in r["plans"]["B"]["picks"]]),
                     "universe_avg_ret_pct": _avg(h, [x["code"] for x in r["universe"]])} for h in history],
        "plans": plans, "universe": universe,
        "conclusion": _conclusion(plans, universe),
    }


def _avg(h: Dict[str, Any], codes: List[str]) -> Optional[float]:
    xs = [h["returns"][c]["ret_from_auction_pct"] for c in codes
          if c in h["returns"] and h["returns"][c]["ret_from_auction_pct"] is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def _conclusion(plans: Dict[str, Any], universe: Dict[str, Any]) -> Dict[str, Any]:
    a, b = plans["A"]["avg_ret_pct"], plans["B"]["avg_ret_pct"]
    if a is None or b is None:
        return {"verdict": "数据不足", "reason": "尚无有效采样"}
    if abs(a - b) < 0.5:
        wa, wb = plans["A"]["win_rate_pct"], plans["B"]["win_rate_pct"]
        da, db = plans["A"]["max_drawdown_pct"], plans["B"]["max_drawdown_pct"]
        winner = "A" if (wa or 0, -(da or 0)) >= (wb or 0, -(db or 0)) else "B"
        reason = f"收益差 {abs(a-b):.2f}pct <0.5pct 视为接近，按胜率与盘中回撤择优：{winner}"
    else:
        winner = "A" if a > b else "B"
        reason = f"等权组合自竞价价收益 A {a:+.2f}% vs B {b:+.2f}%，差 {abs(a-b):.2f}pct，{winner} 更优"
    tag = "（收盘最终结论）" if market_phase() == "盘后" else "（盘中当前时点口径，收盘后为最终结论）"
    return {
        "verdict": f"方案 {winner} 更合适{tag}",
        "winner": winner, "reason": reason,
        "A": {"avg_ret_pct": a, "win_rate_pct": plans["A"]["win_rate_pct"],
              "excess_pct": plans["A"]["excess_vs_universe_pct"], "max_drawdown_pct": plans["A"]["max_drawdown_pct"]},
        "B": {"avg_ret_pct": b, "win_rate_pct": plans["B"]["win_rate_pct"],
              "excess_pct": plans["B"]["excess_vs_universe_pct"], "max_drawdown_pct": plans["B"]["max_drawdown_pct"]},
        "universe_avg_ret_pct": universe["avg_ret_pct"],
    }


def _cached_summary(d: str) -> Dict[str, Any]:
    """从既有采样与竞价结果重算摘要（不取数、不新增样本），用于收盘后重出报告。"""
    history = [json.loads(l) for l in (PICK_DIR / f"{d}_track.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    p = PICK_DIR / f"{d}.json"
    if not p.exists():
        p = PICK_DIR / f"{d}_first_board.json"
    r = json.loads(p.read_text(encoding="utf-8"))
    _save(PICK_DIR / f"{d}_track.json", _summarize(r, history))
    fbp = PICK_DIR / f"{d}_first_board.json"
    if fbp.exists():
        fbr = json.loads(fbp.read_text(encoding="utf-8"))
        fb = _summarize(fbr, history)
        fb["candidate_source"] = fbr.get("candidate_source")
        _save(PICK_DIR / f"{d}_first_board_track.json", fb)
    return json.loads((PICK_DIR / f"{d}_track.json").read_text(encoding="utf-8"))


def run_evaluate(skip_track: bool = False) -> Dict[str, Any]:
    base = _cached_summary(datetime.now().strftime("%Y-%m-%d")) if skip_track else run_track()
    d = base["date"]
    fp = PICK_DIR / f"{d}_first_board_track.json"
    formal = fp.exists()
    s = json.loads(fp.read_text(encoding="utf-8")) if formal else base
    c = s["conclusion"]
    label = "昨日首板池（正式口径）" if formal else "关注池 27 只（对照口径）"
    jp = PICK_DIR / f"{d}_track.jsonl"
    samples = [json.loads(l) for l in jp.read_text(encoding="utf-8").splitlines() if l.strip()]
    sources = sorted({x.get("provider") or "未标注" for x in samples})
    mix = "；盘中采样来源混合：" + "、".join(sources) if len(sources) > 1 else ""
    ap_path = PICK_DIR / (f"{d}_first_board.json" if formal else f"{d}.json")
    caveat = ""
    if ap_path.exists():
        fb = (json.loads(ap_path.read_text(encoding="utf-8")).get("data_fallback") or {})
        if fb.get("caveat"):
            caveat = f"；竞价基准口径：{fb['caveat']}"
    L = [f"# 竞价双方案全天跟踪评估 · {d}", "",
         f"> 更新 {s.get('updated_at')}｜状态 {s.get('market_phase')}｜采样 {s.get('sample_count')} 次｜竞价基准 {s.get('as_of_auction')}",
         f"> 收盘价来源：{s.get('provider')}；口径：{label}，以竞价价为等权买入基准，收盘价为估值价{mix}{caveat}", "",
         "## 一、结论", "",
         f"**{c['verdict']}**（{label}）", "",
         f"- 判据：{c['reason']}", ""]
    if formal and base.get("conclusion", {}).get("winner"):
        bc = base["conclusion"]
        L.append(f"- 对照口径（关注池 27 只）：{bc['verdict']}，A {bc['A']['avg_ret_pct']:+.2f}% / B {bc['B']['avg_ret_pct']:+.2f}%")
    if not c.get("winner"):
        L += [f"- 说明：{s.get('error') or '全天行情采样不足，无法量化判定哪套方案更合适'}；保留已有采样与竞价名单，不以记忆补数。", "",
              "> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。", ""]
        path = OUTPUT_DIR / f"竞价选股_{d.replace('-', '')}_全天评估.md"
        path.write_text("\n".join(L), encoding="utf-8")
        return {"conclusion": c, "report": str(path), "samples": s.get("sample_count", 0)}
    if c.get("universe_avg_ret_pct") is not None:
        L.append(f"- 候选池等权基准 {c['universe_avg_ret_pct']:+.2f}%；A 超额 {c['A']['excess_pct']:+.2f}pct，B 超额 {c['B']['excess_pct']:+.2f}pct")
    L += ["", "## 二、双方案指标", "",
          "| 方案 | 等权收益(自竞价) | 胜率 | 超额(vs 候选池等权) | 最好/最差 | 盘中最大回撤 |",
          "|---|---|---|---|---|---|"]
    for k in ("A", "B"):
        p = s["plans"][k]
        L.append(f"| {k} | {p['avg_ret_pct']:+.2f}% | {p['win_rate_pct']:.1f}% | "
                 f"{(f'{p['excess_vs_universe_pct']:+.2f}pct' if p['excess_vs_universe_pct'] is not None else '—')} | "
                 f"{p['best']:+.2f}% / {p['worst']:+.2f}% | {p['max_drawdown_pct']:.2f}% |")
    L += ["", "## 三、逐时点等权收益曲线（自竞价价，%）", "",
          "| 采样时刻 | 行情时点 | A | B | 候选池等权 |", "|---|---|---|---|---|"]
    for x in s["samples"]:
        L.append(f"| {x['sampled_at'][11:19]} | {x.get('quote_time') or '—'} | "
                 f"{x['A_avg_ret_pct'] if x['A_avg_ret_pct'] is not None else '—'} | "
                 f"{x['B_avg_ret_pct'] if x['B_avg_ret_pct'] is not None else '—'} | "
                 f"{x['universe_avg_ret_pct'] if x['universe_avg_ret_pct'] is not None else '—'} |")
    L += ["", "## 四、逐只表现（双方案名单）", "",
          "| 代码 | 名称 | 方案 | 竞价价 | 现价 | 自竞价收益 | 当日涨跌 |", "|---|---|---|---|---|---|---|"]
    last = [json.loads(l) for l in (PICK_DIR / f"{d}_track.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()][-1]["returns"]
    for k in ("A", "B"):
        for code in s["plans"][k]["codes"]:
            x = last.get(code, {})
            L.append(f"| {code} | {x.get('name') or '—'} | {k} | {x.get('auction_price') or '—'} | {x.get('price') or '—'} | "
                     f"{(f'{x['ret_from_auction_pct']:+.2f}%' if x.get('ret_from_auction_pct') is not None else '—')} | "
                     f"{(f'{x['intraday_change_pct']:+.2f}%' if x.get('intraday_change_pct') is not None else '—')} |")
    L += ["", "> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。", ""]
    path = OUTPUT_DIR / f"竞价选股_{d.replace('-', '')}_全天评估.md"
    path.write_text("\n".join(L), encoding="utf-8")
    return {"conclusion": c, "report": str(path), "samples": s["sample_count"]}


def main() -> None:
    ap = argparse.ArgumentParser(description="集合竞价双方案选股 / 全天跟踪 / 收盘评估")
    ap.add_argument("--mode", choices=["auction", "track", "evaluate"], default="auction")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--universe", choices=["first_board", "watchlist"], default="first_board")
    a = ap.parse_args()
    if a.mode == "auction":
        r = run_auction(a.top, universe=a.universe)
        print(json.dumps({"date": r["date"], "generated_at": r["generated_at"], "phase": r["market_phase"],
                          "quote_time": r["quote_time"], "quoted": r["quoted_count"],
                          "universe": r["universe_mode"], "candidate_source": r["candidate_source"],
                          "A": [(x["code"], x["name"], x["score"]) for x in r["plans"]["A"]["picks"]],
                          "B": [(x["code"], x["name"], x["score"]) for x in r["plans"]["B"]["picks"]],
                          "report": (f"output/竞价选股_{r['date'].replace('-', '')}_首板口径.md"
                                     if a.universe == "first_board" else f"output/竞价选股_{r['date'].replace('-', '')}_移交.md")},
                         ensure_ascii=False, indent=1))
    elif a.mode == "track":
        s = run_track()
        print(json.dumps({"samples": s["sample_count"], "A": s["conclusion"]["A"], "B": s["conclusion"]["B"],
                         "verdict": s["conclusion"]["verdict"]}, ensure_ascii=False, indent=1))
    else:
        print(json.dumps(run_evaluate(), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
