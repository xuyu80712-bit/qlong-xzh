"""主线识别：三层（政策/行业/个股）动态主线池

个股层用选股接口抓涨停/首板/连板，按「所属通达信行业」聚合出强势板块；
政策层用配置里的关键词 → 板块映射兜底（新闻源不稳定时可用）。
"""
from collections import defaultdict
from typing import Any, Dict, List, Tuple


def _f(value: Any):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def identify_mainlines(client, cfg: Dict[str, Any]) -> Tuple[List[Tuple[str, float]], List[Dict[str, Any]]]:
    mc = cfg["mainline"]
    stocks: List[Dict[str, Any]] = []
    seen = set()
    for kw in mc["screener_keywords"]:
        data = client.call("tdx_screener", {"message": kw, "pageNo": "1", "pageSize": "100"})
        if not isinstance(data, dict) or not data.get("data"):
            continue
        for r in data["data"]:
            code = str(r.get("sec_code", ""))
            if not code or code in seen:
                continue
            seen.add(code)
            sector = str(r.get("所属通达信行业", "")).strip("@") or "未分类"
            stocks.append({
                "code": code,
                "name": str(r.get("sec_name", "")).replace(" ", ""),
                "price": _f(r.get("now_price")),
                "change": _f(r.get("chg0#")),
                "sector": sector,
                "kind": kw,
            })

    by_sector: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for s in stocks:
        by_sector[s["sector"]].append(s)

    # 行业层：板块内涨停家数（归一化）
    strength: Dict[str, float] = {}
    for sector, members in by_sector.items():
        n = len(members)
        if n >= mc["limit_up_min"]:
            strength[sector] = min(1.0, n / 10.0) * mc["limit_up_weight"]

    # 政策层：关键词命中板块 → 加政策权重
    policy_kws = [k for v in mc["policy_keywords"].values() for k in v]
    for sector in list(strength):
        if any(k.lower() in sector.lower() for k in policy_kws):
            strength[sector] = min(1.0, strength[sector] + mc["policy_weight"])

    top = sorted(strength.items(), key=lambda x: -x[1])[:mc["top_sectors"]]
    return top, stocks
