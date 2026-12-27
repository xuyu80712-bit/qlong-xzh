"""次日 4% 候选选股（追当日涨停/准涨停强势股）。

规则（老板口径「推荐的票第二天卖出有 4% 以上利润」，我按历史数据定死并每周复盘改进）：

硬条件（严格可买进口径）：
1. 当日涨停（主板 10% / 创业板·科创板 20% / 北交所 30% / ST 5% 区分）
2. 非一字板（open==high==low==close，全天封死买不进，单独列出但不推荐）
3. 换手率 >= 2%（确保有真实换手可成交）
4. 流通市值 < 80 亿（小盘易拉升）
5. 剔除 ST/*ST

历史验证（2024-01~2026-12，Tushare 复权面板，28150 笔真实可买进涨停股）：
- 次日收盘 >=4% 胜率 33.32%；次日不亏(>0)胜率 56.75%；均值 +1.88%
- 分年 >=4% 胜率（含一字板 29118 笔）：2024 37.6% → 2025 34.1% → 2026 31.6%（逐年递减，须警惕）
- 无任何规则能保证次日必到 4%，本规则是追强的客观上限，纪律执行才是正期望来源

数据：复用 var/factor_cache 已缓存的 Tushare 日线面板；不依赖本地通达信 DLL。
板块共振度：复用益盟本地板块成分（src/data/em_stock_codes.py）作为展示字段。
  实测（2024~2026，可买进涨停股）：共振 >=8 只涨停时次日 >=4% 胜率 39.84%（vs 基线 34.8%）、
  不亏率 60.8%；但将其直接用于排序未提升 top10 胜率，故仅作展示与复盘跟踪。
封板质量代理 seal_proxy = 涨停日最低价/收盘价（越接近1=越早封死、分歧越小）：
  ⚠️ 重要纠偏：seal_proxy>=0.99 的 1152 笔中 968 笔(84%)是一字板、实盘买不进，
  剔除一字板后「可买进封死」184 笔次日 >=4% 胜率 46.74%、不亏率 66.85%、均值 +3.27%；
  分层优先排序 top10（可买池）胜率 34.70% vs 原排序 33.32%（+1.38pp），故作为第一排序键接入。
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = PROJECT_ROOT / "output"

# 规则参数（可调，复盘依据）
MIN_TURNOVER = 2.0        # 换手率下限 %
MAX_FLOAT_MV_YI = 80.0    # 流通市值上限（亿元）
RULES = [
    {"id": 1, "label": "当日涨停（按板块区分 10/20/30/5%）", "role": "硬门槛"},
    {"id": 2, "label": "非一字板（open=high=low=close 全天封死买不进）", "role": "硬门槛"},
    {"id": 3, "label": "换手率 >= 2%（确保可成交）", "role": "硬门槛"},
    {"id": 4, "label": "流通市值 < 80 亿（小盘易拉升）", "role": "硬门槛"},
    {"id": 5, "label": "剔除 ST/*ST", "role": "硬门槛"},
]

DISCLAIMER = (
    "以上选股结果基于公开历史数据与量化规则，仅供参考，不构成投资建议。"
    "次日 4% 仅统计上约三成胜率，非保证。市场有风险，投资需谨慎。"
)


def _limit_threshold(code: str, name: str) -> float:
    """涨停幅度：ST 5% / 创业板科创板 20% / 北交所 30% / 主板 10%。"""
    c0 = code.split(".")[0]
    if "ST" in str(name).upper():
        return 0.049
    if c0.startswith(("300", "301", "688", "689")):
        return 0.195
    if c0.startswith(("4", "8", "920")):
        return 0.295
    return 0.095


# 宽基/风格类板块关键词，计算题材共振时剔除（避免所有股票互相"共振"）
_EXCLUDE_CONCEPT_KW = (
    "中证", "中盘", "小盘", "大盘", "低价", "中价", "高价", "昨日",
    "融资融券", "深股通", "沪股通", "QFII", "机构", "基金", "社保", "保险",
    "送转", "高送转", "ST", "AH股", "B股", "次新", "解禁", "预增", "预减",
    "扭亏", "增持", "回购", "分红", "高股息",
)


def _concept_map() -> Dict[str, List[str]]:
    """加载题材概念映射 {6位代码 -> [题材板块名]}；益盟数据不可用时返回空字典。"""
    try:
        from src.data.em_stock_codes import build_concept_membership
        mem = build_concept_membership()
    except Exception:
        return {}
    out: Dict[str, List[str]] = defaultdict(list)
    for cat in ("概念板块", "二级概念"):
        for bname, codes in mem.get(cat, {}).items():
            if any(k in bname for k in _EXCLUDE_CONCEPT_KW) or len(codes) > 400:
                continue
            for c in codes:
                out[c].append(bname)
    return dict(out)


def _board_resonance(day_df: pd.DataFrame, concept_of: Dict[str, List[str]]) -> Dict[str, tuple]:
    """统计当日全市场涨停股在每个题材板块的涨停数，返回 {code -> (共振涨停数, 最强题材板块)}。"""
    if not concept_of:
        return {}
    cnt: Dict[tuple, int] = defaultdict(int)
    codes = day_df["ts_code"].str.split(".").str[0].tolist()
    for c in set(codes):
        for b in concept_of.get(c, []):
            cnt[(b,)] += 1
    out: Dict[str, tuple] = {}
    for c in set(codes):
        cs = concept_of.get(c, [])
        if not cs:
            out[c] = (0, "")
            continue
        best = max(cs, key=lambda b: cnt[(b,)])
        out[c] = (cnt[(best,)], best)
    return out


# 大盘强弱档阈值：由 2024~2026 全A上涨家数占比三分位回测定死（确定性纯函数）
REGIME_WEAK_MAX = 0.434
REGIME_STRONG_MIN = 0.724


def _market_regime(panel: pd.DataFrame, as_of: str) -> Dict[str, Any]:
    """按当日全A上涨家数占比判大盘强弱，用于仓位/出手力度控制，不改动选股硬门槛与排序。

    实测（2024~2026，28150 笔可买进涨停股，次日收盘>=4% 胜率）：
    - 强势(占比>=0.724)：37.99%、不亏率 61.64%、均值 +2.49%
    - 中性(0.434~0.724)：30.57%、不亏率 51.79%、均值 +1.20%
    - 弱势(<0.434)：33.00%、不亏率 51.08%、均值 +1.13%
    与封板质量叠加：tier2(可买进封死) x 强势 = 56.5%(n=46)，x 弱势 = 39.5%(n=76)
    """
    sub = panel[panel["trade_date"] == as_of]["pct_chg"]
    if sub.empty:
        return {"regime": "unknown", "regime_label": "无数据", "up_ratio": None,
                "position_note": "大盘数据缺失，按常规纪律执行"}
    ratio = float((sub > 0).mean())
    if ratio >= REGIME_STRONG_MIN:
        regime, label, note = "strong", "强势", "正常出票，单票<=10%，可择优分散"
    elif ratio <= REGIME_WEAK_MAX:
        regime, label, note = "weak", "弱势", "收缩出手：只做「封死(非一字)」或空仓观望，仓位减半"
    else:
        regime, label, note = "neutral", "中性", "只做「封死(非一字)」与「较强」，仓位减半"
    return {
        "regime": regime, "regime_label": label,
        "up_ratio": round(ratio, 4), "position_note": note,
        "thresholds": {"weak_max": REGIME_WEAK_MAX, "strong_min": REGIME_STRONG_MIN},
    }


def pick_gain4_stocks(
    as_of: Optional[str] = None,
    top_n: int = 10,
    min_turnover: float = MIN_TURNOVER,
    max_float_mv_yi: float = MAX_FLOAT_MV_YI,
    with_resonance: bool = True,
) -> Dict[str, Any]:
    """按规则选出 as_of 当日（默认最新交易日）的「次日 4%」候选强势股。

    返回按「换手率健康度 + 市值升序 + 当日涨幅」排序的前 top_n 只。
    """
    from src.factor.price_impact import prepare_and_compute_factor
    from src.factor.tushare_data import build_panel, stock_basic, DEFAULT_CACHE_DIR

    # 面板区间：从缓存里现存的交易日动态取，避免硬编码导致「最新」失真
    end = max(p.stem for p in (DEFAULT_CACHE_DIR / "raw").glob("*.parquet")) \
        if (DEFAULT_CACHE_DIR / "raw").exists() else "20261225"
    start = "20240102"
    panel = build_panel(start, end, DEFAULT_CACHE_DIR, workers=4)
    basic = stock_basic(DEFAULT_CACHE_DIR)
    long_df = prepare_and_compute_factor(panel, basic, window=20)

    if as_of is None:
        as_of = long_df["trade_date"].max()
    day = long_df[long_df["trade_date"] == as_of]
    if day.empty:
        return {"rule_name": "次日4%候选（追涨停强势股）", "as_of": as_of,
                "results": [], "note": f"交易日 {as_of} 无数据"}

    day = day.copy()
    day["_thr"] = [_limit_threshold(c, n) for c, n in zip(day["ts_code"], day["name"])]
    day["limit_up"] = day["ret"] >= day["_thr"]
    day["mv_yi"] = day["circ_mv"] / 1e4
    # 封板质量代理：涨停日最低价/收盘价，越接近1=越早封死、分歧越小
    day["seal_proxy"] = day["low"] / day["close"]
    # 一字板：开盘即涨停且全天最低价=涨停价，普通账户无法买进
    day["is_yizi"] = (day["open"] >= day["close"] - 1e-6) & (day["low"] >= day["close"] - 1e-6)
    day["seal_tier"] = (
        (day["seal_proxy"] >= 0.99).astype(int) * 2
        + ((day["seal_proxy"] >= 0.96) & (day["seal_proxy"] < 0.99)).astype(int)
    )

    pool = day[
        day["limit_up"]
        & (day["turnover_rate"] >= min_turnover)
        & (day["mv_yi"] < max_float_mv_yi)
        & (~day["name"].fillna("").str.upper().str.contains("ST", regex=False))
        & day["eligible"]
    ].copy()

    # 一字板单独列出（封板质量最高但买不进），不进入推荐清单
    yizi = pool[pool["is_yizi"]].copy()
    yizi_rows = [{
        "code": r["ts_code"].split(".")[0],
        "name": r["name"],
        "close": round(float(r["close"]), 2),
        "turnover": round(float(r["turnover_rate"]), 2),
        "note": "全天一字封死，实盘无法买进，仅作情绪观察",
    } for _, r in yizi.iterrows()]
    cand = pool[~pool["is_yizi"]].copy()

    # 排序：封板质量分层优先（可买池 top10 胜率 34.70% vs 原排序 33.32%），
    # 其次换手越低(越封得住)优先，其次小盘，其次当日涨幅高
    # 注：板块共振度纳入排序无增益，仅作展示字段
    cand = cand.sort_values(
        by=["seal_tier", "turnover_rate", "mv_yi", "ret"],
        ascending=[False, True, True, False],
    ).head(top_n)

    # 板块共振度（当日全市场涨停股在题材板块的共振数，仅展示/复盘跟踪）
    resonance = _board_resonance(day[day["limit_up"]], _concept_map()) if with_resonance else {}

    rows: List[Dict[str, Any]] = []
    for _, r in cand.iterrows():
        code = r["ts_code"].split(".")[0]
        res_num, res_board = resonance.get(code, (0, ""))
        rows.append({
            "code": code,
            "ts_code": r["ts_code"],
            "name": r["name"],
            "close": round(float(r["close"]), 2),
            "pct_chg": round(float(r["ret"]) * 100, 2),
            "turnover": round(float(r["turnover_rate"]), 2),
            "float_mv_yi": round(float(r["mv_yi"]), 1),
            "limit_kind": ("20%板" if r["_thr"] > 0.19 else "10%板" if r["_thr"] > 0.09 else "ST板"),
            "board_resonance": res_num,
            "hot_board": res_board,
            "seal_proxy": round(float(r["seal_proxy"]), 4),
            "seal_tier": int(r["seal_tier"]),
            "seal_grade": "封死(非一字)" if r["seal_tier"] == 2 else "较强" if r["seal_tier"] == 1 else "分歧大",
            "is_yizi": False,
        })

    return {
        "rule_name": "次日4%候选（追涨停强势股·严格可买进）",
        "as_of": as_of,
        "provider": "tushare",
        "rules": RULES,
        "params": {"min_turnover": min_turnover, "max_float_mv_yi": max_float_mv_yi,
                   "top_n": top_n},
        "candidate_total": int(len(day[day["limit_up"]])),
        "pick_total": len(rows),
        "history_note": "严格可买进池28150笔：原排序次日>=4%胜率33.32%、不亏率56.75%、均值+1.88%；封板分层排序top10胜率34.70%",
        "seal_note": "封板质量=涨停日最低价/收盘价：>=0.99全部1152笔胜率59.03%中84%是一字板买不进；剔除一字板后「可买进封死」184笔胜率46.74%、不亏率66.85%、均值+3.27%",
        "resonance_note": "板块共振度仅作展示与复盘跟踪：共振>=8只涨停时次日>=4%胜率39.84%，但纳入排序未提升top10胜率，故不改排序",
        "market_regime": _market_regime(panel, as_of),
        "market_note": "大盘复盘作为出手力度/仓位开关接入，不改变选股硬门槛与排序：强势档37.99%、中性30.57%、弱势33.00%；tier2(可买进封死)x强势档56.5%",
        "disclaimer": DISCLAIMER,
        "yizi_excluded": yizi_rows,
        "results": rows,
    }


if __name__ == "__main__":
    import json
    import argparse

    ap = argparse.ArgumentParser(description="次日4%候选选股")
    ap.add_argument("--as-of", default=None, help="交易日 YYYYMMDD，默认最新")
    ap.add_argument("--top-n", type=int, default=10)
    args = ap.parse_args()
    result = pick_gain4_stocks(as_of=args.as_of, top_n=args.top_n)
    print(json.dumps(result, ensure_ascii=False, indent=2))
