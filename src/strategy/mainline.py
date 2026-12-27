"""主线识别：三层（政策/行业/个股）动态主线池

个股层用选股接口抓涨停/首板/连板；「涨停」这类通用查询不带行业字段，
故对每只涨停股补一次公司基本资料查询，取其「通达信研究行业」作为板块归属；
政策层优先用短线主线情报验证智能体抓取的动态关键词缓存
（var/mainline_intel/dynamic_keywords.json）替换 config/strategy.json 静态列表，
缓存缺失时才回退静态配置。
"""
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_GSGK_ENTRY = "TdxSharePCCW.tdxf10_gg_gsgk"
_DYNAMIC_KEYWORDS = Path(__file__).resolve().parents[2] / "var" / "mainline_intel" / "dynamic_keywords.json"


def load_dynamic_keywords(path: Optional[Path] = None) -> Dict[str, List[str]]:
    """读取定时抓取的动态关键词表；不存在或未标记替换时返回空字典。"""
    target = path if path is not None else _DYNAMIC_KEYWORDS
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not data.get("replace_static"):
        return {}
    kws = data.get("keywords") or {}
    return {str(k): [str(v) for v in vals] for k, vals in kws.items() if isinstance(vals, list) and vals}


def load_policy_keywords(cfg: Dict[str, Any]) -> List[str]:
    """动态关键词替换静态 policy_keywords；动态缓存为空时回退静态配置。"""
    dyn = load_dynamic_keywords()
    if dyn:
        return [kw for vals in dyn.values() for kw in vals]
    mc = cfg.get("mainline", {})
    return [k for v in (mc.get("policy_keywords") or {}).values() for k in v]


def _f(value: Any):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _industry(client, code: str, cache: Dict[str, str]) -> str:
    """查单只股票的「通达信研究行业」，失败返回空串"""
    if code in cache:
        return cache[code]
    industry = ""
    try:
        d = client.call("tdx_api_data", {"entry": _GSGK_ENTRY, "fixedTag": "0", "code": code})
        tables = d.get("response", {}).get("transformed", {}).get("tables", [])
        rows = tables[0].get("rows", []) if tables else []
        if rows:
            industry = str(rows[0].get("通达信研究行业", "") or "").strip()
    except Exception:
        industry = ""
    cache[code] = industry
    return industry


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
            sector = str(r.get("所属通达信行业", "")).strip("@").strip()
            stocks.append({
                "code": code,
                "name": str(r.get("sec_name", "")).replace(" ", ""),
                "price": _f(r.get("now_price")),
                "change": _f(r.get("chg0#") if r.get("chg0#") is not None else r.get("chg")),
                "sector": sector,
                "kind": kw,
            })

    # 通用选股接口不返回行业 → 逐只补「通达信研究行业」
    industry_cache: Dict[str, str] = {}
    for s in stocks:
        if not s["sector"]:
            s["sector"] = _industry(client, s["code"], industry_cache) or "未分类"

    by_sector: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for s in stocks:
        by_sector[s["sector"]].append(s)

    # 行业层：板块内涨停家数（归一化）
    strength: Dict[str, float] = {}
    for sector, members in by_sector.items():
        n = len(members)
        if n >= mc["limit_up_min"]:
            strength[sector] = min(1.0, n / 10.0) * mc["limit_up_weight"]

    # 政策层：动态抓取关键词（替换静态配置）命中板块 → 加政策权重
    policy_kws = load_policy_keywords(cfg)
    for sector in list(strength):
        if any(k.lower() in sector.lower() for k in policy_kws):
            strength[sector] = min(1.0, strength[sector] + mc["policy_weight"])

    top = sorted(strength.items(), key=lambda x: -x[1])[:mc["top_sectors"]]
    return top, stocks
