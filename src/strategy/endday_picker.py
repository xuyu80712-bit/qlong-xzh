"""尾盘选股（14:30~14:55）：通达信尾盘选股公式的量化实现。

用户公式 7 条件：
1. 涨幅 2%~5%（ZF，有资金介入但未过度拉升）
2. 量比 >1.5（LB，尾盘增量资金）
3. 站上 5 日、10 日均线（C>MA5 且 C>MA10，短期趋势向上）
4. 收盘位置 (C-L)/(H-L)>0.8（尾盘强势收高位）
5. 收阳 C>O
6. 换手率 3%~15%（HS，活跃但非过度炒作）
7. 排除 ST/停牌

另加：价格 4~15 元；默认排除创业板/科创板/北交所/B股/银行/证券/保险/ST（exclude_cold）。

纯选股器口径（14:30 全市场，与 /api/screening/tech 同机制）：
- 条件 1/2/6 + 价格区间 用通达信自然语言选股器精确过滤（硬门槛）；
- 条件 3 用选股器「均线多头排列」标签近似（多头排列是更严口径）；
- 条件 5 由「涨幅 2%~5%」隐含（相对昨收上涨，几乎必然收阳）；
- 条件 4 选股器无对应字段，不做强过滤，在结果中标注需人工复核。
"""
from typing import Any, Dict, List, Optional

from src.data.screening_filter import EXCLUDE_DESCRIPTION

HARD_CLAUSE = "涨幅2%到5% 量比大于1.5 换手率3%到15%"
MA_CLAUSE = "均线多头排列"

CONDITIONS: List[Dict[str, Any]] = [
    {"id": 1, "label": "涨幅 2%~5%", "role": "硬门槛"},
    {"id": 2, "label": "量比 >1.5", "role": "硬门槛"},
    {"id": 3, "label": "站上 5/10 日均线", "role": "形态（均线多头近似）"},
    {"id": 4, "label": "收盘位置 (C-L)/(H-L)>0.8", "role": "需人工复核"},
    {"id": 5, "label": "收阳 C>O", "role": "隐含（涨幅2~5%）"},
    {"id": 6, "label": "换手率 3%~15%", "role": "硬门槛"},
    {"id": 7, "label": "排除 ST/停牌/低价值", "role": "硬门槛"},
]


def _shape_codes(rows: List[Dict[str, Any]], key: str) -> set:
    """有标签列时按标签取值；无标签列（降级到妙想语义结果）时整集视为命中。"""
    if any(key in r and r.get(key) for r in rows):
        return {str(r.get("code")) for r in rows if r.get(key)}
    return {str(r.get("code")) for r in rows if r.get("code") is not None}


def pick_endday_stocks(top_n: int = 5, price_min: float = 4.0, price_max: float = 15.0,
                       client: Optional[Any] = None,
                       use_active_pool: bool = False,
                       pool_date: Optional[str] = None,
                       pool_dir: Optional[Any] = None) -> Dict[str, Any]:
    """按尾盘 7 条件选股，返回按「均线命中 + 量比」降序的前 top_n 只。

    use_active_pool=True 时，只保留 30 日滚动活股池（当日池，T-1 回退）内的标的——
    即老板口径「14:30 以 30 日滚动活股池作为选股范围」。池缺失时 fail-closed 不出票。
    use_active_pool=False（默认）保持全市场口径，向后兼容。
    """
    if client is None:
        from src.data.tdx_client import TDXClient
        client = TDXClient()

    pool_codes: Optional[set] = None
    if use_active_pool:
        from src.strategy import active_stock_pool as asp

        pool = asp.load_pool(pool_date, pool_dir=pool_dir)
        if not pool or pool.get("status") == "missing" or not pool.get("codes"):
            return {
                "rule_name": "尾盘选股（14:30 活股池）",
                "price_range": [price_min, price_max],
                "as_of": pool_date,
                "provider": None,
                "results": [], "hard_match_total": 0, "ma_match_total": 0,
                "candidate_total": 0, "degraded": False, "degrade_reason": None,
                "quote_time": None, "coverage_note": None,
                "pool_size": 0, "pool_source": "active_stock_pool",
                "notes": ["30 日滚动活股池缺失或为空 → fail-closed 不出票（池外一律不选）"],
            }
        pool_codes = {str(c) for c in pool["codes"]}

    main = client.screen_stocks_raw(HARD_CLAUSE, page_size=60, exclude_cold=True)
    base_rows = main["rows"]
    if not base_rows:
        raise RuntimeError("尾盘选股条件未筛选到股票，请稍后重试或放宽条件")

    ma = client.screen_stocks_raw(f"{HARD_CLAUSE} {MA_CLAUSE}", page_size=60, exclude_cold=True)
    ma_codes = _shape_codes(ma["rows"], "ma_bull")

    scanned: List[Dict[str, Any]] = []
    for r in base_rows:
        code = str(r.get("code"))
        if pool_codes is not None and code not in pool_codes:
            continue
        price = r.get("price")
        if price is not None and price_min and price < price_min:
            continue
        if price is not None and price_max and price > price_max:
            continue
        ma_hit = code in ma_codes
        matched = [1, 2, 5, 6, 7]  # 硬门槛 + 隐含收阳
        if ma_hit:
            matched.append(3)
        scanned.append({
            "code": code,
            "name": r.get("name"),
            "price": price,
            "change": r.get("change"),
            "volume_ratio": r.get("volume_ratio"),
            "turnover": r.get("turnover"),
            "float_mv": r.get("float_mv"),
            "sector": r.get("sector"),
            "ma_bull": ma_hit,
            "matched_ids": sorted(matched),
            "matched_summary": f"{len(matched)}/7（收盘位置需人工复核）",
        })

    ranked = sorted(scanned, key=lambda x: (x["ma_bull"], x["volume_ratio"] or 0), reverse=True)

    degraded = bool(main.get("degraded"))
    notes = [
        "尾盘选股时间窗 14:30~14:55；大盘弱势时尾盘拉升多为诱多，请结合大盘情绪二次确认",
        "条件 4「(C-L)/(H-L)>0.8」选股器无对应字段，未强过滤，请在结果中人工复核尾盘强势",
        "条件 3「站上 5/10 日均线」以「均线多头排列」标签近似（比原条件更严）",
        "止损纪律：次日低开跌破买入价 3% 或跌破 5 日线止损",
    ]
    if degraded:
        notes += main.get("notes", [])
        notes.append("⚠ 降级口径：妙想不提供均线多头标签，条件 3 无法判定")
    if pool_codes is not None:
        notes.append(f"选股范围限定为 30 日滚动活股池（{len(pool_codes)} 只），池外标的不选")

    return {
        "rule_name": "尾盘选股（14:30 活股池）" if pool_codes is not None
                     else "尾盘选股（14:30 全市场）",
        "provider": main.get("provider", "tdx"),
        "degraded": degraded,
        "degrade_reason": main.get("degrade_reason"),
        "quote_time": main.get("quote_time"),
        "coverage_note": main.get("coverage_note"),
        "conditions": CONDITIONS,
        "price_range": [price_min, price_max],
        "exclude_cold": True,
        "exclude_description": EXCLUDE_DESCRIPTION,
        "pool_size": len(pool_codes) if pool_codes is not None else 0,
        "pool_source": "active_stock_pool" if pool_codes is not None else "all_market",
        "hard_match_total": main["total"],
        "ma_match_total": len(ma_codes),
        "candidate_total": len(ranked),
        "as_of": str(main.get("as_of") or ""),
        "notes": notes,
        "results": ranked[:max(1, min(top_n, 20))],
    }
