"""四维打分（主线/技术/资金/安全垫）+ 风控出票"""
from typing import Any, Dict, List, Tuple

_FUNDS_ENTRY = "TdxSharePCCW.tdxf10_gg_jyds"


def _technical(s: Dict[str, Any], cfg: Dict[str, Any]) -> float:
    kind = s.get("kind")
    return {"首板": 1.0, "连板": 1.0, "涨停": 0.6}.get(kind, 0.2)


def _funds(s: Dict[str, Any], client) -> float:
    """主力净额是否为正（1.0 正 / 0.0 负或取不到）"""
    try:
        d = client.call("tdx_api_data", {"entry": _FUNDS_ENTRY, "fixedTag": "zjlx", "code": s["code"]})
        tables = d.get("response", {}).get("transformed", {}).get("tables", [])
        rows = tables[0].get("rows", []) if tables else []
        if rows and (rows[0].get("主力净额金额(元)", 0) or 0) > 0:
            return 1.0
        return 0.0
    except Exception:
        return 0.0


def _safety(s: Dict[str, Any], cfg: Dict[str, Any]) -> float:
    """价格区间安全垫（5-25 元区间外判 0）"""
    p = s.get("price")
    if p is None:
        return 0.0
    sc = cfg["scoring"]
    return 1.0 if sc["price_min"] <= p <= sc["price_max"] else 0.0


def score_and_pick(
    mainlines: List[Tuple[str, float]],
    stocks: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    client,
) -> List[Dict[str, Any]]:
    sector_strength = dict(mainlines)
    sector_set = set(sector_strength)
    candidates = [s for s in stocks if s["sector"] in sector_set]

    w = cfg["scoring"]["weights"]
    scored = []
    for s in candidates:
        main = sector_strength[s["sector"]]
        tech = _technical(s, cfg)
        funds = _funds(s, client)
        safety = _safety(s, cfg)
        score = (w["mainline"] * main + w["technical"] * tech
                 + w["funds"] * funds + w["safety"] * safety)
        scored.append({**s, "mainline": round(main, 3), "technical": tech,
                       "funds": funds, "safety": safety, "score": round(score, 4)})

    # 风控：结构>0、资金>0、价格区间
    r = cfg["risk"]
    sc = cfg["scoring"]
    picks = [s for s in scored
             if s["technical"] > r["technical_min"]
             and s["funds"] > r["funds_min"]
             and sc["price_min"] <= (s["price"] or -1) <= sc["price_max"]]
    picks.sort(key=lambda x: (-x["score"], -(x["technical"] or 0)))
    return picks[: cfg["output"]["top_n"]]
