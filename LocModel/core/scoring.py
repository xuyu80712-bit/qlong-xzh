# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 打分引擎（早盘 / 尾盘）。

评分 0~100 四维：
  早盘（9:27 竞价后）：竞价强度(gap) + 量能(volume) + 连板强度(streak) + 主线归属(mainline)
  尾盘（14:30）：趋势质量(trend) + 量价(volume_price) + 涨停基因(limit_strength) + 主线归属
每条理由由规则函数生成，可读、可审计，标注数据来源与时间。
"""
from __future__ import annotations

from typing import Any, Dict, List


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def mainline_feature(code: str, snap: Dict[str, Any]) -> Dict[str, Any]:
    """个股主线归属（来自主系统 15:12 快照 stock_mainline）。"""
    sm = (snap or {}).get("stock_mainline") or {}
    info = sm.get(code) or {}
    return {
        "boards": info.get("boards") or [],
        "strength": float(info.get("best_strength") or 0),
        "rating": info.get("best_rating") or "",
        "mainline": bool(info.get("mainline")),
        "generated_at": (snap or {}).get("generated_at") or "",
    }


def mainline_points(feat: Dict[str, Any], cap: float) -> float:
    if not feat:
        return 0.0
    s = float(feat.get("strength") or 0)
    if feat.get("mainline"):
        return _clip(cap * 1.0)
    if s >= 70:
        return _clip(cap * 1.0)
    if s >= 55:
        return _clip(cap * 0.7)
    if s >= 40:
        return _clip(cap * 0.4)
    return 0.0


# ---------------------------------------------------------------- 早盘
def score_morning(cand: Dict[str, Any], rules: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
    """候选需具备: code, name, streak, price(竞价现价), prev_close, open, 昨收, amount,
    turnover, gap_pct, float_mv, industry；可选 mainline 快照。
    返回 {score, reasons[], metrics{}}。
    """
    w = (rules.get("morning") or {}).get("score_weights") or {}
    parts: List[str] = []
    reasons: List[str] = []
    risks: List[str] = []
    m = cand.get("metrics") or {}

    # 1) 竞价强度（相对昨收的高开幅度）— 强开在合理区间最优
    gap = float(cand.get("gap_pct") or 0.0)
    lo, hi = (rules.get("morning") or {}).get("gap_pct_range", [-2.0, 8.5])
    s_gap = 0.0
    if gap >= 0:
        s_gap = _clip(gap / max(hi, 1.0) * 100.0) * float(w.get("gap", 30)) / 100.0
    else:
        s_gap = _clip(100.0 + gap * 10.0) * float(w.get("gap", 30)) / 100.0
    if lo <= gap <= hi:
        reasons.append(f"竞价高开 {gap:+.2f}%（候选区间 {lo:+.0f}%~{hi:+.0f}% 内），属强开不追高（+{s_gap:.1f}）")
    else:
        risks.append(f"竞价高开 {gap:+.2f}% 超出候选区间 {lo:+.0f}%~{hi:+.0f}%，易回落")
    parts.append(f"gap={s_gap:.1f}")

    # 2) 量能：竞价额（或成交额）相对流通盘 / 换手率
    amt = float(cand.get("amount") or 0.0)
    turnover = float(cand.get("turnover") or 0.0)
    fmv = float(cand.get("float_mv") or 0.0)
    amt_ratio = amt / fmv if fmv > 0 else 0.0
    s_vol = _clip(amt_ratio / 0.008 * 100.0) * float(w.get("volume", 25)) / 100.0
    if s_vol > 0:
        reasons.append(f"竞价成交额 {amt / 1e8:.2f}亿，量比(额/流通市值) {amt_ratio * 100:.2f}%，量能{'充足' if s_vol >= 15 else '一般'}（+{s_vol:.1f}）")
    else:
        risks.append("竞价量能不足")
    if turnover > 0:
        m["turnover"] = round(turnover, 2)
    parts.append(f"volume={s_vol:.1f}")

    # 3) 连板强度
    streak = int(cand.get("streak") or 1)
    s_streak = _clip(streak / 2.0 * 100.0) * float(w.get("streak", 15)) / 100.0
    reasons.append(f"昨日{'首板' if streak == 1 else str(streak) + '连板'}（连板强度 {streak}）（+{s_streak:.1f}）")
    if streak >= 3:
        risks.append(f"{streak}连板高位，隔日分化风险")
    parts.append(f"streak={s_streak:.1f}")

    # 4) 主线归属
    feat = mainline_feature(cand.get("code", ""), snap)
    s_ml = mainline_points(feat, float(w.get("mainline", 20)))
    if feat.get("boards"):
        tag = "金主线" if (feat.get("mainline") or feat.get("strength", 0) >= 70) else "题材归属"
        reasons.append(f"{tag}[{'/'.join(feat['boards'][:3])}] 主线强度 {feat.get('strength', 0):.0f}（+{s_ml:.1f}）")
    else:
        reasons.append(f"无主线归属（主线强度 0）（+{s_ml:.1f}）")
        risks.append("无主线归属，缺乏板块协同")
    parts.append(f"mainline={s_ml:.1f}")

    # 5) 龙虎榜 / 涨停判定可信度（若提供）
    if cand.get("lhb_net") is not None:
        n = float(cand["lhb_net"])
        if n > 0:
            reasons.append(f"昨日龙虎榜净买入 {n / 1e4:.0f} 万，游资/机构承接（+{min(5.0, n / 1e7 * 5):.1f}）")
        else:
            risks.append(f"昨日龙虎榜净卖出 {abs(n) / 1e4:.0f} 万")

    total = round(_clip(s_gap + s_vol + s_streak + s_ml), 1)
    return {
        "score": total,
        "parts": " | ".join(parts),
        "reasons": reasons,
        "risks": risks,
        "metrics": m,
    }


# ---------------------------------------------------------------- 尾盘
def score_tail(cand: Dict[str, Any], rules: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
    """尾盘候选：需 当日 OHLC、涨跌幅、成交额、换手、流通市值、板块、MA5/MA10/MA20、连板历史。
    规则偏“低吸不追高”：当日涨幅在区间内、量价健康、有涨停基因、主线归属。
    """
    w = (rules.get("tail") or {}).get("score_weights") or {}
    reasons: List[str] = []
    risks: List[str] = []
    m = cand.get("metrics") or {}

    chg = float(cand.get("pct") or 0.0)
    lo, hi = -6.0, 5.0
    tcfg = rules.get("tail") or {}
    lo, hi = float(tcfg.get("min_change_pct", lo)), float(tcfg.get("max_change_pct", hi))
    # 1) 趋势质量
    ma5 = float(cand.get("ma5") or 0.0)
    ma10 = float(cand.get("ma10") or 0.0)
    ma20 = float(cand.get("ma20") or 0.0)
    price = float(cand.get("price") or 0.0)
    trend_score = 0.0
    if ma5 and ma10 and ma20 and ma5 > ma10 > ma20 and price >= ma5:
        trend_score = 100.0
        reasons.append(f"均线多头排列（MA5 {ma5:.2f} > MA10 {ma10:.2f} > MA20 {ma20:.2f}），价站 MA5，趋势健康（+{float(w.get('trend', 30)):.1f}）")
    elif ma5 and ma10 and ma5 > ma10 and price >= ma10:
        trend_score = 70.0
        reasons.append(f"短均线上行（MA5 {ma5:.2f} > MA10 {ma10:.2f}），价在 MA10 上方，趋势偏强（+{float(w.get('trend', 30)) * 0.7:.1f}）")
    elif ma20 and price >= ma20:
        trend_score = 40.0
        reasons.append(f"价格站上 MA20（{ma20:.2f}），均线尚未完全多头（+{float(w.get('trend', 30)) * 0.4:.1f}）")
    else:
        risks.append("均线走弱，价格在中期均线下方")
    s_trend = trend_score * float(w.get("trend", 30)) / 100.0

    # 2) 量价：当日涨幅在区间且换手健康、不放巨量
    turnover = float(cand.get("turnover") or 0.0)
    tmax = float(tcfg.get("max_turnover", 22.0))
    s_turn = 0.0
    if 1.0 <= turnover <= tmax:
        s_turn = 100.0 - abs(turnover - 6.0) / 6.0 * 40.0
        s_turn = _clip(s_turn)
        reasons.append(f"换手率 {turnover:.1f}%（健康区间 1~{tmax:.0f}%），量价配合（+{s_turn * float(w.get('volume_price', 20)) / 100:.1f}）")
    else:
        risks.append(f"换手率 {turnover:.1f}% 偏离健康区间")
    if lo <= chg <= hi:
        s_chg = 100.0 - abs(chg - 1.5) / 4.0 * 50.0
        s_chg = _clip(s_chg)
        reasons.append(f"当日涨幅 {chg:+.2f}% 处于尾盘可参与区间 {lo:+.0f}%~{hi:+.0f}%（未追高）（+{s_chg * float(w.get('volume_price', 20)) / 100 * 0.5:.1f}）")
    else:
        s_chg = 0.0
        risks.append(f"当日涨幅 {chg:+.2f}% 超出尾盘区间 {lo:+.0f}%~{hi:+.0f}%")
    s_vp = (s_turn + s_chg) / 2.0 * float(w.get("volume_price", 20)) / 100.0

    # 3) 涨停基因/连板
    streak = int(cand.get("streak") or 0)
    zt_recent = int(cand.get("zt_recent_days") or 0)
    s_limit = 0.0
    if streak >= 1:
        s_limit = _clip(streak / 4.0 * 100.0)
        reasons.append(f"昨日 {streak} 连板，短线人气核心（+{s_limit * float(w.get('limit_strength', 25)) / 100:.1f}）")
    elif zt_recent >= 1:
        s_limit = _clip(zt_recent / 10.0 * 100.0)
        reasons.append(f"近 30 日 {zt_recent} 次涨停，有涨停基因/资金反复运作（+{s_limit * float(w.get('limit_strength', 25)) / 100:.1f}）")
    else:
        risks.append("近 30 日无涨停记录，缺涨停基因")
    s_lim = s_limit * float(w.get("limit_strength", 25)) / 100.0

    # 4) 主线
    feat = mainline_feature(cand.get("code", ""), snap)
    s_ml = mainline_points(feat, float(w.get("mainline", 15)))
    if feat.get("boards"):
        tag = "金主线" if (feat.get("mainline") or feat.get("strength", 0) >= 70) else "题材归属"
        reasons.append(f"{tag}[{'/'.join(feat['boards'][:3])}] 主线强度 {feat.get('strength', 0):.0f}（+{s_ml:.1f}）")
    else:
        reasons.append(f"无主线归属（+{s_ml:.1f}）")
        risks.append("无主线归属")
    m["boards"] = feat.get("boards") or []

    total = round(_clip(s_trend + s_vp + s_lim + s_ml), 1)
    return {
        "score": total,
        "parts": " | ".join([f"trend={s_trend:.1f}", f"vp={s_vp:.1f}", f"limit={s_lim:.1f}", f"ml={s_ml:.1f}"]),
        "reasons": reasons,
        "risks": risks,
        "metrics": m,
    }
