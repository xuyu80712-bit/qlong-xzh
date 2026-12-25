"""大盘情绪驱动的选股规则（用户只需结果，规则在此集中定义）。

规则来源：
- 本地大盘复盘 var/market_reviews.json（TSP Daily Stock Analysis）：盘面信号分、宽度、指数状态
- 联网公开收盘数据与机构观点：2026-12-24 缩量普涨、情绪中性偏暖、成交额年内新低，
  资金主线为机器人产业链（减速器/执行器/汽车零部件/自动化设备）与 AI 应用/算力，
  机构一致建议「震荡结构市精选个股、不追高」。

三档情绪 → 选股方式：
- attack（>=70）：进攻，主线扩散，涨幅 1%~9%，按主力净额取前 N
- selective（48~69）：精选，主线资金跟随且不追高，涨幅 1%~7%，按主力净额取前 N
- defensive（<48）：防守，低波动，涨幅 0%~3%，按主力净额取前 N

全程默认叠加冷门排除规则（创业板/科创板/北交所/B股/银行/证券/保险/ST），
价格区间默认 4~15 元。
"""
import json
import os
from typing import Any, Dict, List, Optional

from src.data.screening_filter import EXCLUDE_CLAUSE, is_excluded

REVIEW_PATH = "var/market_reviews.json"

REGIME_RULES = {
    "attack": {
        "label": "进攻 · 主线扩散",
        "chg_min": 1.0, "chg_max": 9.0,
        "themes": ["减速器", "汽车零部件", "自动化设备", "通用设备", "机器人概念", "人工智能"],
        "note": "情绪偏强，顺着资金主线选，仍控制追高幅度",
    },
    "selective": {
        "label": "精选 · 主线资金跟随、不追高",
        "chg_min": 1.0, "chg_max": 7.0,
        "themes": ["减速器", "汽车零部件", "自动化设备", "通用设备", "机器人概念", "人工智能"],
        "note": "缩量震荡偏暖，只取当日主线内主力净流入居前、涨幅适中的标的",
    },
    "defensive": {
        "label": "防守 · 低波动现金流",
        "chg_min": 0.0, "chg_max": 3.0,
        "themes": ["交通运输", "公用事业", "食品饮料"],
        "note": "情绪偏冷，降低弹性预期，取资金承接稳健的标的",
    },
}


def load_latest_review(path: str = REVIEW_PATH) -> Dict[str, Any]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and "reviews" in data:
        items = data["reviews"]
    elif isinstance(data, list):
        items = data
    else:
        return {}
    return items[0] if items else {}


def choose_regime(review: Optional[Dict[str, Any]] = None) -> str:
    """按盘面信号分判档；无复盘数据时默认 selective（稳健精选）"""
    if not review:
        return "selective"
    light = review.get("market_light") or {}
    score = light.get("score")
    if score is None:
        summary = review.get("summary") or {}
        score = summary.get("temperature")
    try:
        score = float(score)
    except (TypeError, ValueError):
        return "selective"
    if score >= 70:
        return "attack"
    if score >= 48:
        return "selective"
    return "defensive"


def build_theme_query(theme: str, regime: str,
                      price_min: float = 4.0, price_max: float = 15.0) -> str:
    rule = REGIME_RULES[regime]
    return (
        f"股价{price_min:g}到{price_max:g}元 主力净流入 "
        f"涨幅{rule['chg_min']:g}%到{rule['chg_max']:g}% {theme} {EXCLUDE_CLAUSE}"
    )


def pick_stocks(top_n: int = 3, price_min: float = 4.0, price_max: float = 15.0,
                review: Optional[Dict[str, Any]] = None,
                client: Optional[Any] = None) -> Dict[str, Any]:
    """按当前情绪档位执行选股规则，返回按主力净额排序的前 top_n 只。"""
    review = review if review is not None else load_latest_review()
    regime = choose_regime(review)
    rule = REGIME_RULES[regime]
    if client is None:
        from src.data.tdx_client import TDXClient
        client = TDXClient()

    merged: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    degraded = False
    provider = "tdx"
    quote_time = None
    coverage_note = None
    for theme in rule["themes"]:
        q = build_theme_query(theme, regime, price_min, price_max)
        try:
            # 上游耗时随 pageSize 线性增长，60 条足够覆盖主题候选池
            page = client.screen_stocks_page(q, page_size=60, exclude_cold=True)
            if page.get("degraded"):
                degraded = True
                provider = page.get("provider", provider)
                quote_time = quote_time or page.get("quote_time")
                coverage_note = coverage_note or page.get("coverage_note")
        except Exception as e:  # 单主题失败不影响其余主线
            errors.append(f"{theme}: {e}")
            continue
        for r in page["results"]:
            code = str(r.get("code", ""))
            price = r.get("price")
            change = r.get("change")
            inflow = r.get("net_inflow")
            if not code or is_excluded(code, str(r.get("name", "")), str(r.get("sector", ""))):
                continue
            if price is None or not (price_min <= price <= price_max):
                continue
            if change is None or not (rule["chg_min"] <= change <= rule["chg_max"]):
                continue
            if inflow is None or inflow <= 0:
                continue
            item = {**r, "theme": theme}
            if code not in merged or inflow > (merged[code].get("net_inflow") or 0):
                merged[code] = item

    if not merged and errors:
        raise RuntimeError("; ".join(errors))

    ranked = sorted(merged.values(), key=lambda x: x["net_inflow"], reverse=True)[:top_n]
    light = review.get("market_light") or {}
    summary = review.get("summary") or {}
    return {
        "regime": regime,
        "regime_label": rule["label"],
        "rule_note": rule["note"],
        "market_score": light.get("score"),
        "market_status": summary.get("market_status"),
        "price_range": [price_min, price_max],
        "themes": rule["themes"],
        "as_of": review.get("date"),
        "provider": provider,
        "degraded": degraded,
        "quote_time": quote_time,
        "coverage_note": coverage_note,
        "candidate_total": len(merged),
        "results": ranked,
        "errors": errors,
    }
