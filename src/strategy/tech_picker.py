"""8 条件技术形态选股规则（用户给定口径，直接出结果）。

用户条件：
1. 涨幅 2%–5%
2. 流通市值 50–200 亿；换手率 4%–10%
3. 量比 > 1
4. 成交量 > 1
5. 成交量：量价齐升
6. 均线：多头排列
7. K 线：强于大盘
8. 分时：主力流入

通达信口径实测（2026-12-24 收盘）：
- 条件 1–4 同时成立命中 17 只；叠加条件 8 命中 16 只（硬门槛池）
- 条件 6+7+8 同时成立仅 2 只（600933 爱柯迪、603809 豪能股份）
- 条件 5「价量齐升」是通达信形态标签（当日全市场仅 8 只），与硬门槛池交集为 0

因此采用「硬门槛 + 形态排序」分层规则：
- 硬门槛：1、2、3、4、8（条件 8 要求主力净额 > 0）
- 形态项：6（多头排列）、7（阶段强于大盘）、5（严格「价量齐升」标签；
  若未打标签，则用「涨幅>0 且 量比>1 且 成交量>0」作为价涨量增的本地代理并标注）
- 排序：形态项命中数降序 → 主力净额降序；默认沿用 4–15 元价格区间与冷门排除规则。
"""
import re
from typing import Any, Dict, List, Optional

from src.data.screening_filter import EXCLUDE_DESCRIPTION

HARD_CLAUSE = "涨幅2%到5% 流通市值50亿到200亿 换手率4%到10% 量比大于1 成交量大于1"
FLOW_CLAUSE = "分时主力流入"
MA_CLAUSE = "均线多头排列"
STRONG_CLAUSE = "强于大盘"
PV_CLAUSE = "量价齐升"

CONDITIONS: List[Dict[str, Any]] = [
    {"id": 1, "label": "涨幅 2%–5%", "clause": "涨幅2%到5%", "role": "硬门槛"},
    {"id": 2, "label": "流通市值 50–200 亿 · 换手率 4%–10%",
     "clause": "流通市值50亿到200亿 换手率4%到10%", "role": "硬门槛"},
    {"id": 3, "label": "量比 > 1", "clause": "量比大于1", "role": "硬门槛"},
    {"id": 4, "label": "成交量 > 1", "clause": "成交量大于1", "role": "硬门槛"},
    {"id": 5, "label": "成交量：量价齐升", "clause": "量价齐升", "role": "形态/量价"},
    {"id": 6, "label": "均线：多头排列", "clause": "均线多头排列", "role": "形态/量价"},
    {"id": 7, "label": "K 线：强于大盘", "clause": "强于大盘", "role": "形态/量价"},
    {"id": 8, "label": "分时：主力流入", "clause": "分时主力流入", "role": "硬门槛"},
]


def _flag_set(rows: List[Dict[str, Any]], key: str) -> set:
    return {str(r.get("code")) for r in rows if r.get(key)}


def _shape_codes(rows: List[Dict[str, Any]], flag_key: str) -> set:
    """取形态命中代码。有形态标签列时按标签取值；无标签列（降级到妙想语义筛选）时，
    该查询本身已限定该形态条件，返回的整集都视为命中。两种情况统一归一为字符串代码。"""
    if any(flag_key in r and r.get(flag_key) for r in rows):
        return _flag_set(rows, flag_key)
    return {str(r.get("code")) for r in rows if r.get("code") is not None}


def pick_technical_stocks(top_n: int = 3, price_min: float = 4.0, price_max: float = 15.0,
                          client: Optional[Any] = None) -> Dict[str, Any]:
    """按 8 条件规则执行选股，返回形态命中数 + 主力净额排序的前 top_n 只。"""
    if client is None:
        from src.data.tdx_client import TDXClient
        client = TDXClient()

    main_q = f"{HARD_CLAUSE} {FLOW_CLAUSE}"
    # 上游耗时随 pageSize 线性增长；硬门槛池约 16 只，60 条足够覆盖
    main = client.screen_stocks_raw(main_q, page_size=60, exclude_cold=True)
    base_rows = main["rows"]
    if not base_rows:
        raise RuntimeError("硬门槛条件未筛选到股票，请检查上游数据源或放宽条件")

    # 形态标记查询：逐项取上游验证列，避免组合过严导致 0 条
    ma = client.screen_stocks_raw(f"{main_q} {MA_CLAUSE}", page_size=60, exclude_cold=True)
    strong = client.screen_stocks_raw(f"{main_q} {STRONG_CLAUSE}", page_size=60, exclude_cold=True)
    pv = client.screen_stocks_raw(f"{HARD_CLAUSE} {PV_CLAUSE}", page_size=60, exclude_cold=True)

    ma_codes = _shape_codes(ma["rows"], "ma_bull")
    strong_codes = _shape_codes(strong["rows"], "stronger")
    pv_codes = _shape_codes(pv["rows"], "price_volume_tag")

    strict_shape = ma_codes & strong_codes & pv_codes
    scanned: List[Dict[str, Any]] = []
    for r in base_rows:
        code = r["code"]
        price = r.get("price")
        if price is not None and price_min and price < price_min:
            continue
        if price is not None and price_max and price > price_max:
            continue
        inflow = r.get("net_inflow")
        if inflow is not None and inflow <= 0:
            continue

        ma_hit = code in ma_codes
        strong_hit = code in strong_codes
        pv_tag = code in pv_codes
        pv_proxy = bool(r.get("change") and r["change"] > 0
                        and r.get("volume_ratio") and r["volume_ratio"] > 1
                        and r.get("volume") and r["volume"] > 1)
        proxy_used = pv_proxy and not pv_tag
        shape_hits = int(ma_hit) + int(strong_hit) + int(pv_tag)
        matched = [1, 2, 3, 4, 8]
        if pv_tag or proxy_used:
            matched.append(5)
        if ma_hit:
            matched.append(6)
        if strong_hit:
            matched.append(7)
        missing = [i for i in range(1, 9) if i not in matched]
        scanned.append({
            "code": code,
            "name": r["name"],
            "price": price,
            "change": r.get("change"),
            "net_inflow": inflow,
            "turnover": r.get("turnover"),
            "volume_ratio": r.get("volume_ratio"),
            "float_mv": r.get("float_mv"),
            "volume": r.get("volume"),
            "sector": r.get("sector"),
            "market": r.get("market"),
            "ma_bull": ma_hit,
            "stronger_than_market": strong_hit,
            "price_volume_tag": pv_tag,
            "price_volume_proxy": proxy_used,
            "matched_ids": sorted(matched),
            "missing_ids": missing,
            "matched_summary": (f"{len(matched)}/8"
                                + ("（条件5为价涨量增代理）" if proxy_used else "")),
            "shape_hits": shape_hits,
        })

    ranked = sorted(scanned, key=lambda x: (x["shape_hits"], x["net_inflow"] or 0), reverse=True)
    as_of = str(main.get("as_of") or "")
    if not as_of and base_rows and isinstance(base_rows[0].get("raw"), dict):
        for key in base_rows[0]["raw"]:
            m = re.search(r"20\d\d\.\d\d\.\d\d", str(key))
            if m:
                as_of = m.group(0).replace(".", "-")
                break

    degraded = bool(main.get("degraded"))
    notes = [
        "条件 1–4 + 8 为硬门槛，条件 5/6/7 为形态排序项；按形态命中数、主力净额降序取前 N",
        "条件 5 的通达信「价量齐升」形态标签与硬门槛池交集为 0，未命中时以「涨幅>0 且 量比>1 且 成交量>1」作为价涨量增代理并单独标注",
    ]
    if degraded:
        notes += main.get("notes", [])
        notes.append("⚠ 降级口径：形态项来自妙想语义条件筛选的结果集，非通达信形态标签；"
                     "主力净额单位为元、成交量单位为股，与通达信口径不完全一致")

    return {
        "rule_name": "8 条件技术形态选股",
        "provider": main.get("provider", "tdx"),
        "degraded": degraded,
        "degrade_reason": main.get("degrade_reason"),
        "quote_time": main.get("quote_time"),
        "coverage_note": main.get("coverage_note"),
        "conditions": CONDITIONS,
        "price_range": [price_min, price_max],
        "exclude_cold": True,
        "exclude_description": EXCLUDE_DESCRIPTION,
        "hard_match_total": main["total"],
        "shape_match_total": len(ma_codes & strong_codes),
        "strict_all_match_total": len(strict_shape),
        "candidate_total": len(ranked),
        "as_of": as_of,
        "notes": notes,
        "results": ranked[:max(1, min(top_n, 20))],
    }
