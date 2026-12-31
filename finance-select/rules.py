"""独立选股系统 · 规则与打分

两个时点：
- 09:27 竞价：昨日强势非涨停 + 今日温和高开 → 开盘价买入
- 14:30 尾盘：当日温和上涨 + 量能配合 + 收盘位置健康 → 收盘价买入

规则阈值与打分权重全部来自 research/ 下的全样本实证（config/rules_v1.json 有记录）。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from core import (compact_day, eod_breadth, fetch_quotes, is_trading_day,
                  live_breadth, load_basic, load_config, load_history, open_breadth,
                  prev_trading_day, regime_of, day_snapshot)


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _is_excluded_name(name: str) -> bool:
    up = str(name or "").upper().replace(" ", "")
    return ("ST" in up or "退" in up or up.startswith("S"))


def _main_board(cfg: Dict[str, Any], basic: pd.DataFrame) -> pd.DataFrame:
    """板块过滤：只留沪深主板（创业板/科创板/北交所一律剔除）。

    两道保险：① market 字段 == 主板 ② 代码前缀白名单 + 黑名单。
    """
    uni = cfg["universe"]
    out = basic[basic["ts_code"].str[:3].isin(uni["boards"])].copy()
    bad = set(uni.get("exclude_boards") or [])
    if bad:
        out = out[~out["ts_code"].str[:3].isin(bad)]
    if "market" in out.columns:
        out = out[out["market"] == "主板"]
    out = out[~out["is_st"] & ~out["name"].map(_is_excluded_name)]
    out = out[~out["industry"].isin(uni["exclude_sectors"])]
    return out


# --------------------------------------------------------------------------
# 09:27 竞价
# --------------------------------------------------------------------------
def pick_0927(day: Optional[str] = None, top_n: int = 3) -> Dict[str, Any]:
    day = compact_day(day)
    cfg = load_config()
    uni = cfg["universe"]
    rule = cfg["rules"]["0927"]
    gate = rule["gate"]

    basic = load_basic()
    mb = _main_board(cfg, basic)

    # 前一日特征：09:27 时当日面板还没生成，必须取 T-1 的固化数据
    prev_day = prev_trading_day(day)
    if prev_day is None:
        return {"ok": False, "reason": f"找不到 {day} 的前一交易日", "day": day,
                "mode": "0927", "picks": []}
    prev = day_snapshot(prev_day)
    if prev.empty:
        return {"ok": False, "reason": f"本地面板缺少 {prev_day} 数据，无法取前一日特征",
                "day": day, "mode": "0927", "picks": []}

    need = mb.merge(
        prev[["ts_code", "pct_chg", "vol_ratio", "amount", "turnover_rate",
              "close_pos", "limit_up", "yizi"]].rename(columns={
            "pct_chg": "prev_pct_chg", "vol_ratio": "prev_vol_ratio",
            "amount": "prev_amount", "turnover_rate": "prev_turnover_rate",
            "close_pos": "prev_close_pos", "limit_up": "prev_limit_up",
            "yizi": "prev_yizi"}),
        on="ts_code", how="inner")

    quotes = fetch_quotes(need["ts_code"].tolist())
    breadth = open_breadth(quotes)

    rows = []
    for _, r in need.iterrows():
        q = quotes.get(r["ts_code"])
        if not q:
            continue
        price, pre_close, open_p = q.get("price"), q.get("pre_close"), q.get("open")
        if not (pre_close and open_p and price):
            continue
        if price <= 0 or open_p <= 0:
            continue
        gap = open_p / pre_close - 1.0

        ok = True
        prev_pct = _num(r["prev_pct_chg"]) or -99
        if prev_pct < gate["prev_pct_chg_min"]:
            ok = False
        if gate.get("prev_not_limit_up") and bool(r["prev_limit_up"]):
            ok = False
        if gate.get("prev_limit_up") and not bool(r["prev_limit_up"]):
            ok = False
        if gate.get("exclude_prev_yizi") and bool(r["prev_yizi"]):
            ok = False
        if gate.get("prev_amount_min") is not None and not (
                (r["prev_amount"] or 0) >= gate["prev_amount_min"]):
            ok = False
        if not ((r["prev_amount"] or 0) < gate["prev_amount_max"]):
            ok = False
        gap_band = gate.get("gap")
        if gap_band is not None and not (gap_band[0] <= gap <= gap_band[1]):
            ok = False
        if not (uni["price_min"] <= open_p <= uni["price_max"]):
            ok = False
        float_mv = _num(q.get("float_mv_yi"))
        if float_mv is None or float_mv > uni["circ_mv_max_yi"]:
            ok = False
        if not ok:
            continue

        rows.append({
            "ts_code": r["ts_code"], "name": r["name"], "industry": r["industry"],
            "score": 0.0, "gap": round(gap * 100, 2), "gap_raw": gap,
            "open": open_p, "pre_close": pre_close, "price": price,
            "prev_pct_chg": _num(r["prev_pct_chg"]),
            "prev_amount_yi": round((r["prev_amount"] or 0) / 1e5, 2),
            "prev_vol_ratio": _num(r["prev_vol_ratio"]),
            "prev_close_pos": _num(r["prev_close_pos"]),
            "float_mv_yi": float_mv,
            "buy_price": open_p,
        })

    # z-score 打分：score = w1*z(-gap) + w2*z(prev_pct_chg)
    # 权重优先级：进化模块写入的 regime.weights.0927 > 配置里的 rules.0927.score
    if rows:
        sc = rule["score"]
        ev_w = (cfg["regime"].get("weights") or {}).get("0927") or {}
        w_gap = ev_w.get("gap_deep", sc["gap_deep"])
        w_pct = ev_w.get("prev_pct_chg", sc["prev_pct_chg"])
        gaps = pd.Series([r["gap_raw"] for r in rows], dtype=float)
        pcts = pd.Series([r["prev_pct_chg"] for r in rows], dtype=float)
        z_gap = ((gaps - gaps.mean()) / gaps.std(ddof=0)).fillna(0) if gaps.std(ddof=0) else gaps * 0
        z_pct = ((pcts - pcts.mean()) / pcts.std(ddof=0)).fillna(0) if pcts.std(ddof=0) else pcts * 0
        scores = w_gap * (-z_gap) + w_pct * z_pct
        for i, r in enumerate(rows):
            r["score"] = round(float(scores.iloc[i]) * 10, 2)
            if r["gap_raw"] < 0:
                why = [f"低开 {-r['gap_raw']*100:.2f}%"]
            else:
                why = [f"高开 {r['gap_raw']*100:.2f}%"]
            if gate.get("prev_limit_up"):
                why.append(f"昨日涨停 {r['prev_pct_chg']:.2f}%（次日高开区间是正期望）")
            else:
                why.append(f"昨日涨{r['prev_pct_chg']:.2f}%（非涨停）")
            why.append(f"昨日成交额{r['prev_amount_yi']}亿")
            if r["prev_vol_ratio"]:
                why.append(f"昨日量比{r['prev_vol_ratio']:.2f}")
            if r["prev_close_pos"]:
                why.append(f"昨日收盘位置{r['prev_close_pos']:.2f}")
            if r["float_mv_yi"]:
                why.append(f"流通市值{r['float_mv_yi']}亿")
            r["why"] = why

    rows.sort(key=lambda x: (-x["score"], x["float_mv_yi"] or 9e9))
    # 闸门优先级：进化模块写入的 pool_gate > 固定 no_breadth_gate > 宽度分档
    pool_gate = (cfg["regime"].get("pool_gate") or {})
    floor = pool_gate.get("0927")
    if floor:
        regime = {"level": f"池闸门≥{floor}",
                  "max_picks": 1 if len(rows) < floor else top_n,
                  "pool_size": len(rows), "pool_thin": len(rows) < floor,
                  "note": f"候选池 {len(rows)} 只，闸门 {floor}（进化模块写入）"}
        max_picks = regime["max_picks"]
    elif gate.get("no_breadth_gate"):
        # 低开池里宽度没有预测力（corr 0.048），各档位全为正 → 固定出 3 只
        regime = {"level": "不设闸门", "max_picks": top_n,
                  "note": gate.get("no_breadth_gate_note", "")}
        max_picks = top_n
    else:
        regime = regime_of(breadth, cfg, "0927", pool_size=len(rows))
        max_picks = min(top_n, regime["max_picks"])
    picks = rows[:max_picks]

    return {
        "ok": True, "day": day, "mode": "0927", "label": rule["label"],
        "breadth": None if breadth != breadth else round(breadth, 4),
        "breadth_note": "竞价广度=开盘价>昨收占比，弱代理",
        "regime": regime, "max_picks": max_picks,
        "candidate_count": len(rows), "picks": picks,
        "buy_price_field": "open", "verify_field": "ret_open2close",
    }


def _score_0927(q: Dict[str, Any], r: pd.Series, gap: float,
                float_mv: float, sc: Dict[str, Any]) -> Tuple[float, List[str]]:
    """盘前可见字段打分（禁止使用当日涨跌幅/收盘位置，那会构成数据泄漏）。"""
    s, why = 0.0, []
    p = _num(r["prev_pct_chg"]) or 0
    if p >= 8:
        s += sc["prev_pct_chg_ge_8"]; why.append(f"昨日涨{p:.2f}%（区间上沿，最强）")
    elif p >= 6:
        s += sc["prev_pct_chg_6_to_8"]; why.append(f"昨日涨{p:.2f}%")
    elif p >= 3:
        s += sc["prev_pct_chg_3_to_6"]; why.append(f"昨日涨{p:.2f}%")

    amt = (r["prev_amount"] or 0) / 1e5      # 亿元
    if amt < 3:
        s += sc["prev_amount_lt_3yi"]; why.append(f"昨日成交额{amt:.2f}亿（小盘活跃度适中）")
    elif amt < 6:
        s += sc["prev_amount_lt_6yi"]; why.append(f"昨日成交额{amt:.2f}亿")

    if float_mv is not None and float_mv < 60:
        s += sc["circ_mv_lt_60yi"]; why.append(f"流通市值{float_mv:.1f}亿（小市值弹性）")

    vr = _num(r["prev_vol_ratio"])
    if vr and 1.5 <= vr <= 3:
        s += sc["prev_vol_ratio_1_5_to_3"]; why.append(f"昨日量比{vr:.2f}（温和放量）")

    cp = _num(r["prev_close_pos"])
    if cp and 0.85 <= cp <= 0.98:
        s += sc["prev_close_pos_0_85_to_0_98"]; why.append(f"昨日收盘位置{cp:.2f}（高位但未封死）")

    if 0.01 <= gap < 0.03:
        s += sc["gap_1_to_3_pct"]; why.append(f"竞价高开{gap*100:.2f}%（温和，不追高）")

    return s, why


# --------------------------------------------------------------------------
# 14:30 尾盘
# --------------------------------------------------------------------------
def pick_1430(day: Optional[str] = None, top_n: int = 3) -> Dict[str, Any]:
    day = compact_day(day)
    cfg = load_config()
    uni = cfg["universe"]
    rule = cfg["rules"]["1430"]
    gate = rule["gate"]

    basic = load_basic()
    mb = _main_board(cfg, basic)

    hist = load_history(day)
    if hist.empty:
        return {"ok": False, "reason": f"本地面板缺少 {day} 前后数据", "day": day,
                "mode": "1430", "picks": []}
    # 用 T-1 的均线（T 日盘中尚未收盘，均线只能取到前一日）
    ma = hist.sort_values(["ts_code", "trade_date"]).groupby("ts_code").tail(1)
    ma = ma[["ts_code", "ma5", "ma20"]]

    quotes = fetch_quotes(mb["ts_code"].tolist())
    # 实时宽度（当前价>昨收占比）。不用 open_breadth：那是开盘瞬间快照，
    # 强势日高开后回踩会严重低估（2026-12-31：大盘 87% 上涨、open_breadth 0.236）
    breadth = live_breadth(quotes)

    rows = []
    for _, r in mb.iterrows():
        q = quotes.get(r["ts_code"])
        if not q:
            continue
        price, pre_close = q.get("price"), q.get("pre_close")
        high, low = q.get("high"), q.get("low")
        if not (price and pre_close and high and low) or price <= 0:
            continue
        if high == low:
            continue
        close_pos = (price - low) / (high - low)
        pct = q.get("pct_chg")
        vr = _num(q.get("vol_ratio"))
        to = _num(q.get("turnover_rate"))
        amt_wan = _num(q.get("amount_wan")) or 0.0
        amt_yi = amt_wan / 1e4
        float_mv = _num(q.get("float_mv_yi"))

        ok = True
        if not (gate["pct_chg"][0] <= (pct or -99) <= gate["pct_chg"][1]):
            ok = False
        if gate.get("vol_ratio_min") is not None:
            if not vr or not (gate["vol_ratio_min"] <= vr <= gate["vol_ratio_max"]):
                ok = False
        if not to or not (gate["turnover_rate"][0] <= to <= gate["turnover_rate"][1]):
            ok = False
        if not (close_pos > gate["close_pos_min"]):
            ok = False
        if gate.get("amount_max") is not None:
            if not (amt_yi * 1e5 < gate["amount_max"]):      # 亿 → 千元
                ok = False
        price_band = gate.get("price") or [uni["price_min"], uni["price_max"]]
        if not (price_band[0] <= price <= price_band[1]):
            ok = False
        mv_cap = gate.get("circ_mv_max_yi", uni["circ_mv_max_yi"])
        if float_mv is None or float_mv > mv_cap:
            ok = False
        if not ok:
            continue

        score, why = _score_1430(price, pct, vr, to, close_pos, float_mv, amt_yi, ma, r["ts_code"], rule["score"])
        rows.append({
            "ts_code": r["ts_code"], "name": r["name"], "industry": r["industry"],
            "score": round(score, 2), "price": price, "pct_chg": pct,
            "vol_ratio": vr, "turnover_rate": to, "close_pos": round(close_pos, 3),
            "amount_yi": round(amt_yi, 2), "float_mv_yi": float_mv,
            "why": why, "buy_price": price,
        })

    rows.sort(key=lambda x: (-x["score"], x["float_mv_yi"] or 9e9))
    pool_gate = (cfg["regime"].get("pool_gate") or {})
    floor = pool_gate.get("1430")
    # 池薄 ≠ 市场弱：强势日（实时宽度高）尾盘形态票本就少，
    # 不能因此缩手。2026-12-31 实测：大盘 87% 上涨、池 33 只 → 只出 1 只，明显错杀。
    strong_market = (breadth == breadth) and breadth >= cfg["regime"]["intraday_open_breadth_strong"]
    if floor and not strong_market:
        regime = {"level": f"池闸门≥{floor}",
                  "max_picks": 1 if len(rows) < floor else top_n,
                  "pool_size": len(rows), "pool_thin": len(rows) < floor,
                  "note": f"候选池 {len(rows)} 只，闸门 {floor}（进化模块写入）"}
        max_picks = regime["max_picks"]
    else:
        regime = regime_of(breadth, cfg, "1430", pool_size=len(rows))
        max_picks = min(top_n, regime["max_picks"])
        if strong_market:
            regime["note"] = (regime.get("note", "")
                              + f"｜实时宽度 {breadth:.2f} ≥ 强势线，池薄不缩手，出满 {max_picks} 只")
    picks = rows[:max_picks]

    return {
        "ok": True, "day": day, "mode": "1430", "label": rule["label"],
        "breadth": None if breadth != breadth else round(breadth, 4),
        "breadth_note": "盘中用竞价广度(开盘价>昨收占比)做弱代理，非全天真实宽度",
        "regime": regime, "max_picks": max_picks,
        "candidate_count": len(rows), "picks": picks,
        "buy_price_field": "price", "verify_field": "ret_close2n1close",
    }


def _score_1430(price, pct, vr, to, close_pos, float_mv, amt_yi,
                ma: pd.DataFrame, code: str, sc: Dict[str, Any]) -> Tuple[float, List[str]]:
    """v2.0 打分：低换手 + 小市值 + 涨幅适中 + 收盘位置高。

    权重来自 520 天网格实证：换手率方向是核心（<2% 为正、10~20% 为负），
    市值越小越好（<30 亿最优），涨幅 4~6% 最优，收盘位置越高越好。
    """
    mv_max = sc.get("circ_mv_max", 50.0)
    to_max = sc.get("turnover_max", 2.0)
    pct_center = sc.get("pct_center", 5.0)
    cp_min = sc.get("close_pos_min", 0.8)

    s, why = 0.0, []
    if float_mv is not None:
        w = max(0.0, (mv_max - float_mv) / mv_max)
        s += w * 30.0
        why.append(f"流通市值{float_mv:.1f}亿（<{mv_max:.0f}亿，弹性最优）")
    if to is not None:
        w = max(0.0, (to_max - to) / to_max)
        s += w * 25.0
        why.append(f"换手{to:.2f}%（低换手，筹码锁定是正期望核心变量）")
    if pct is not None:
        w = max(0.0, 1 - abs(pct - pct_center) / 3.0)
        s += w * 25.0
        why.append(f"当日涨{pct:.2f}%（4~6% 为实证最优档）")
    if close_pos is not None:
        w = max(0.0, (close_pos - cp_min) / (1 - cp_min))
        s += w * 20.0
        why.append(f"收盘位置{close_pos:.2f}（尾盘守住强势）")
    if amt_yi is not None and amt_yi < 3:
        why.append(f"成交额{amt_yi:.2f}亿（不过热）")

    return round(s, 2), why
