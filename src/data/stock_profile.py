"""个股档案：把通达信行情/估值/财务/K线 与 本地利好、行业缓存汇总为一份可追溯档案。

数据源与口径：
- 通达信 tdx_quotes：HQInfo 行情（成交量单位手、成交额单位元）、ExtInfo 估值、CwInfo 财务（金额单位万元、股本单位万股）
- 通达信 tdx_kline：日线，用于均线与技术画像
- 本地 var/stock_news.json：个股利好/利空明细
- 本地 var/industry_map.json、var/market_reviews.json：行业与大盘背景
所有字段均标注来源与数据日期，缺失项返回 None 并记入 warnings，不臆造数值。
"""
import json
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from src.data import legacy_profile
from src.data.mx_client import MXClient, parse_number
from src.data.screening_filter import is_excluded
from src.data.tdx_client import TDXClient, _to_float

PROFILE_DIR = os.path.join("var", "stock_profiles")
_CODE_RE = re.compile(r"^\d{6}$")


def setcode_of(code: str) -> str:
    """按 A 股代码段推导通达信市场码：沪 1、深 0、北 2。"""
    if code.startswith(("920", "4", "8")):
        return "2"
    if code.startswith(("6", "9", "5")):
        return "1"
    if code.startswith(("0", "3", "2")):
        return "0"
    return "1"


def segment_of(code: str) -> str:
    if code.startswith(("688", "689")):
        return "科创板"
    if code.startswith(("300", "301")):
        return "创业板"
    if code.startswith(("920", "8", "4")):
        return "北交所/老三板"
    if code.startswith(("200", "900")):
        return "B股"
    return "沪深主板"


def _fmt_date(v: Any) -> Optional[str]:
    s = str(v or "").strip()
    if not s or s == "None":
        return None
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def _fmt_datetime(v: Any) -> Optional[str]:
    s = str(v or "").strip()
    if len(s) == 14 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}:{s[12:14]}"
    if len(s) == 6 and s.isdigit():
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    return _fmt_date(s)


def _read_json(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def parse_quote_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    """把通达信 tdx_quotes 原始包解析为行情/估值/财务三段标准结构（纯函数）。"""
    hq = data.get("HQInfo") or {}
    ext = data.get("ExtInfo") or {}
    cw = data.get("CwInfo") or {}
    warnings: List[str] = []

    price = _to_float(hq.get("Now"))
    prev_close = _to_float(hq.get("Close"))
    change_pct = ((price - prev_close) / prev_close * 100) if (price and prev_close) else None
    volume = _to_float(hq.get("Volume"))
    amount = _to_float(hq.get("Amount"))
    hsl = _to_float(hq.get("HSL"))
    lb = _to_float(hq.get("LB"))

    mgsy = _to_float(ext.get("MGSY") or cw.get("MGSY2"))
    mgjzc = _to_float(ext.get("MGJZC") or cw.get("MGJZC2"))
    pe = _to_float(ext.get("SYL"))
    pb = (price / mgjzc) if (price and mgjzc) else None
    total_shares = _to_float(cw.get("ZGB") or ext.get("ZGB"))  # 万股
    float_shares = _to_float(cw.get("LTGB") or ext.get("LTGB"))  # 万股
    free_float = _to_float(ext.get("FreeLtgb"))  # 万股
    zsz = _to_float(ext.get("ZSZ"))  # 元
    total_mv = zsz if zsz is not None else (total_shares * price * 1e4 if total_shares and price else None)
    circ_mv = float_shares * price * 1e4 if float_shares and price else None
    free_float_mv = free_float * price * 1e4 if free_float and price else None

    revenue = _to_float(cw.get("YYSR"))  # 万元
    cost = _to_float(cw.get("YYCB"))
    net_profit = _to_float(cw.get("JLY") or cw.get("SHLY"))
    op_profit = _to_float(cw.get("YYLR"))
    total_asset = _to_float(cw.get("ZZC"))
    net_asset = _to_float(cw.get("JZC"))
    total_liab = (total_asset - net_asset) if (total_asset and net_asset) else None
    ocf = _to_float(cw.get("JYXJL"))
    gross_margin = ((revenue - cost) / revenue * 100) if (revenue and cost is not None and revenue != 0) else None
    net_margin = (net_profit / revenue * 100) if (net_profit is not None and revenue) else None
    debt_ratio = (total_liab / total_asset * 100) if (total_liab is not None and total_asset) else None

    if not hq:
        warnings.append("行情字段缺失")
    if not cw:
        warnings.append("财务字段缺失")

    return {
        "quote": {
            "as_of": _fmt_date(hq.get("HQDate")),
            "time": _fmt_datetime(hq.get("HQTime")),
            "price": price,
            "prev_close": prev_close,
            "open": _to_float(hq.get("Open")),
            "high": _to_float(hq.get("MaxP")),
            "low": _to_float(hq.get("MinP")),
            "change_pct": round(change_pct, 2) if change_pct is not None else None,
            "volume_lots": volume,
            "amount_yuan": amount,
            "turnover_rate": hsl,
            "volume_ratio": lb,
            "avg_price": _to_float(hq.get("Average")),
            "limit_up": _to_float(ext.get("ZTPrice")),
            "limit_down": _to_float(ext.get("DTPrice")),
        },
        "valuation": {
            "pe": pe,
            "pb": round(pb, 2) if pb is not None else None,
            "dividend_yield": _to_float(ext.get("股息率")),
            "eps": mgsy,
            "bvps": mgjzc,
            "total_mv": total_mv,
            "circ_mv": circ_mv,
            "free_float_mv": free_float_mv,
            "total_shares_wan": total_shares,
            "float_shares_wan": float_shares,
        },
        "financials": {
            "report_updated": _fmt_date(cw.get("GXRQ")),
            "unit": "万元（每股指标为元）",
            "revenue": revenue,
            "operating_cost": cost,
            "operating_profit": op_profit,
            "net_profit": net_profit,
            "total_asset": total_asset,
            "net_asset": net_asset,
            "total_liab": total_liab,
            "operating_cashflow": ocf,
            "gross_margin": round(gross_margin, 2) if gross_margin is not None else None,
            "net_margin": round(net_margin, 2) if net_margin is not None else None,
            "debt_ratio": round(debt_ratio, 2) if debt_ratio is not None else None,
            "shareholder_count": _to_float(cw.get("GDRS")),
            "ipo_price": _to_float(cw.get("IPOPrice")),
        },
        "meta": {
            "listed_date": _fmt_date(cw.get("Start")),
            "industry_code": str(ext.get("BelongHY") or cw.get("BelongHY") or "").strip(),
            "margin_trading": bool(ext.get("BelongRZRQ")),
            "stock_connect": bool(ext.get("BelongHGTAG")),
        },
        "warnings": warnings,
    }


def compute_technical(df: pd.DataFrame) -> Dict[str, Any]:
    """从日线 DataFrame 计算技术画像（纯函数）。"""
    if df is None or df.empty or "close" not in df.columns:
        return {"as_of": None, "bars": 0, "warnings": ["K线数据为空"]}
    s = df.sort_index()
    close = s["close"].astype(float)
    last = float(close.iloc[-1])
    ma = {f"ma{n}": round(float(close.tail(n).mean()), 2) for n in (5, 10, 20, 60) if len(close) >= n}
    ma_bull = None
    if all(k in ma for k in ("ma5", "ma10", "ma20")):
        ma_bull = ma["ma5"] > ma["ma10"] > ma["ma20"]
    out: Dict[str, Any] = {
        "as_of": str(s.index[-1])[:10],
        "bars": len(s),
        "last_close": round(last, 2),
        "ma": ma,
        "ma_bull": ma_bull,
        "warnings": [],
    }
    for n in (20, 60):
        if len(close) > n:
            base = float(close.iloc[-1 - n])
            out[f"chg_{n}d"] = round((last - base) / base * 100, 2) if base else None
    if len(close) >= 60:
        tail = close.tail(60)
        hi, lo = float(tail.max()), float(tail.min())
        out["high_60d"] = round(hi, 2)
        out["low_60d"] = round(lo, 2)
        out["pos_in_60d"] = round((last - lo) / (hi - lo) * 100, 1) if hi > lo else None
    if "volume" in s.columns and len(s) >= 21:
        v = s["volume"].astype(float)
        avg20 = float(v.iloc[-21:-1].mean())
        out["volume_ratio_20d"] = round(float(v.iloc[-1]) / avg20, 2) if avg20 else None
    return out


NAME_CACHE = os.path.join("var", "stock_name_cache.json")


def save_name(code: str, name: str) -> None:
    """缓存已确认的股票简称，减少名称解析对上游的依赖。"""
    if not name:
        return
    cache = _read_json(NAME_CACHE, {})
    cache[str(code)] = str(name)
    os.makedirs(os.path.dirname(NAME_CACHE), exist_ok=True)
    with open(NAME_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def resolve_name(code: str, client: Optional[TDXClient] = None,
                 news: Optional[Dict[str, Any]] = None,
                 mx_client: Optional[MXClient] = None) -> Optional[str]:
    """名称多级解析：本地缓存 → 本地利好代码表 → 通达信查询 → 妙想查询；全部失败返回 None。"""
    cache = _read_json(NAME_CACHE, {})
    if isinstance(cache, dict) and cache.get(code):
        return str(cache[code])
    news = news if news is not None else (_read_json(os.path.join("var", "stock_news.json"), []) or [None])[0]
    if isinstance(news, dict):
        for item in news.get("code_names") or []:
            if str(item.get("code")) == code and item.get("name"):
                save_name(code, str(item["name"]))
                return str(item["name"])
        for key in ("positives", "negatives"):
            for item in news.get(key) or []:
                if str(item.get("code")) == code and item.get("name"):
                    save_name(code, str(item["name"]))
                    return str(item["name"])
    info = legacy_profile.get_stock_info(code)
    if info and info.get("name"):
        save_name(code, str(info["name"]))
        return str(info["name"])
    c = client or TDXClient(timeout=15)
    for _ in range(1):
        try:
            r = c.call("tdx_lookup_stock", {"query": code, "range": "AG"})
            text = r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
            m = re.search(r"([^\s,，\"'\[\]{}:：()（）]{2,12})\s*[\(（]\s*" + re.escape(code) + r"\s*[\)）]", text)
            if m:
                save_name(code, m.group(1))
                return m.group(1)
            if code in text and isinstance(r, list):
                for row in r:
                    if isinstance(row, dict) and str(row.get("code") or row.get("sec_code")) == code:
                        n = row.get("name") or row.get("sec_name")
                        if n:
                            save_name(code, str(n))
                        return n
            break
        except Exception:
            time.sleep(1)
    try:
        mx = mx_client or MXClient(timeout=15)
        payload = mx.call(f"{code} 股票简称与公司名称")
        n = _name_from_mx(payload)
        if n:
            save_name(code, n)
        return n
    except Exception:
        return None


def collect_events(code: str, news: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """从本地个股利好报告汇总该代码的利好/利空明细。"""
    news = news if news is not None else (_read_json(os.path.join("var", "stock_news.json"), []) or [None])[0]
    if not isinstance(news, dict):
        return {"report_date": None, "positive_count": 0, "negative_count": 0,
                "max_level": None, "positives": [], "negatives": []}
    pos = [x for x in (news.get("positives") or []) if str(x.get("code")) == code]
    neg = [x for x in (news.get("negatives") or []) if str(x.get("code")) == code]
    levels = [int(x["level"]) for x in pos if str(x.get("level", "")).isdigit()]
    return {
        "report_date": news.get("date"),
        "report_generated_at": news.get("generated_at"),
        "positive_count": len(pos),
        "negative_count": len(neg),
        "max_level": max(levels) if levels else None,
        "positives": pos[:10],
        "negatives": neg[:10],
    }


def market_context() -> Dict[str, Any]:
    reviews = _read_json(os.path.join("var", "market_reviews.json"), [])
    if not reviews:
        return {}
    r = reviews[0] if isinstance(reviews, list) else {}
    light = r.get("market_light") or {}
    return {"date": r.get("date"), "score": light.get("score"), "status": light.get("status")}


def _mx_latest_metrics(payload: Dict[str, Any]) -> Dict[str, str]:
    """取妙想返回所有表格的最新一列，整理成 {指标名: 最新值}。"""
    out: Dict[str, str] = {}
    for tab in payload.get("data") or []:
        if not isinstance(tab, dict) or not tab.get("items"):
            continue
        for item in tab["items"]:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] is not None:
                out[str(item[0]).strip()] = str(item[1]).strip()
    return out


def parse_mx_payload(quote_payload: Dict[str, Any],
                     fin_payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把东方财富妙想查询结果映射为个股档案的标准三段结构（纯函数）。"""
    metrics = _mx_latest_metrics(quote_payload)
    fin_metrics = _mx_latest_metrics(fin_payload) if fin_payload else {}
    all_metrics = {**fin_metrics, **metrics}
    warnings: List[str] = []

    as_of = None
    for tab in quote_payload.get("data") or []:
        cols = (tab or {}).get("columns") or []
        for col in cols[1:2]:
            m = re.search(r"\d{4}-\d{2}-\d{2}", str(col))
            if m:
                as_of = m.group(0)
                break
        if as_of:
            break

    price = parse_number(all_metrics.get("收盘价"))
    prev_close = price / (1 + parse_number(all_metrics.get("涨跌幅")) / 100) if (
        price and parse_number(all_metrics.get("涨跌幅")) is not None) else None

    def num(key: str, scale: float = 1.0) -> Optional[float]:
        v = parse_number(all_metrics.get(key))
        return v * scale if v is not None else None

    # parse_number 已处理「亿/万」单位，结果单位为元；财务金额统一换算为万元与通达信 CwInfo 对齐
    def num_wan(key: str) -> Optional[float]:
        v = parse_number(all_metrics.get(key))
        return v / 1e4 if v is not None else None

    revenue = num_wan("营业收入")
    net_profit = num_wan("归属于母公司股东的净利润") or num_wan("净利润")
    gross_margin = num("销售毛利率") or num("毛利率")
    debt_ratio = num("资产负债率")

    industry = None
    for k, v in all_metrics.items():
        if k == "东财行业(2016)" and v not in ("-", ""):
            industry = v.split("-")[-1]
            break
    if industry is None:
        for k, v in all_metrics.items():
            if "行业" in k and ("申万" in k or "东财" in k) and v not in ("-", ""):
                industry = v.split("-")[-1]
                break

    if not metrics:
        warnings.append("妙想未返回行情指标")
    return {
        "quote": {
            "as_of": as_of, "time": None, "price": price, "prev_close": prev_close,
            "open": None, "high": None, "low": None,
            "change_pct": num("涨跌幅"), "volume_lots": None, "amount_yuan": None,
            "turnover_rate": num("换手率"), "volume_ratio": num("量比"),
            "avg_price": None, "limit_up": None, "limit_down": None,
        },
        "valuation": {
            "pe": num("市盈率PE(TTM)") or num("市盈率PE"),
            "pb": num("市净率PB") or num("市净率"),
            "dividend_yield": num("股息率(TTM)") or num("股息率"),
            "eps": num("基本每股收益") or num("每股收益"),
            "bvps": num("每股净资产"),
            "total_mv": num("总市值") or num("总市值(证监会算法)"),
            "circ_mv": num("流通市值"),
            "free_float_mv": None, "total_shares_wan": None, "float_shares_wan": None,
        },
        "financials": {
            "report_updated": None, "unit": "万元（妙想金额已换算）",
            "revenue": revenue, "net_profit": net_profit,
            "operating_cost": None, "operating_profit": None,
            "total_asset": None, "net_asset": None, "total_liab": None,
            "operating_cashflow": num_wan("经营活动产生的现金流量净额"),
            "gross_margin": gross_margin, "net_margin": num("销售净利率") or num("净利率"),
            "debt_ratio": debt_ratio,
            "shareholder_count": num("股东户数"), "ipo_price": None,
        },
        "meta": {
            "listed_date": all_metrics.get("首发上市日") or all_metrics.get("上市日期"),
            "industry_code": "", "margin_trading": False, "stock_connect": False,
        },
        "industry": industry,
        "name": _name_from_mx(quote_payload),
        "warnings": warnings,
    }


def resolve_industry(code: str, industry_map: Dict[str, str],
                     mx_client: Optional[MXClient] = None) -> Optional[str]:
    """行业名解析：本地缓存优先；缺失时向妙想查一次并回填缓存，失败返回 None。"""
    if industry_map.get(code):
        return str(industry_map[code])
    try:
        mx = mx_client or MXClient(timeout=12)
        payload = mx.call(f"{code} 所属行业 东财行业分类")
        for tab in payload.get("data") or []:
            for item in (tab or {}).get("items") or []:
                if isinstance(item, (list, tuple)) and len(item) >= 2 and "东财行业" in str(item[0]):
                    val = str(item[1] or "").strip()
                    if val and val != "-":
                        industry = "—".join(val.split("-")[-2:])
                        industry_map[code] = industry
                        with open(os.path.join("var", "industry_map.json"), "w", encoding="utf-8") as f:
                            json.dump(industry_map, f, ensure_ascii=False, indent=2)
                        return industry
    except Exception:
        pass
    return None


def _name_from_mx(payload: Dict[str, Any]) -> Optional[str]:
    for tab in payload.get("data") or []:
        for col in ((tab or {}).get("columns") or [])[:2]:
            m = re.match(r"^([\u4e00-\u9fa5A-Za-z0-9*]+)\s*\(\d{6}\.", str(col))
            if m:
                return m.group(1)
    return None


def build_stock_profile(code: str, client: Optional[TDXClient] = None,
                        include_kline: bool = True,
                        mx_client: Optional[MXClient] = None) -> Dict[str, Any]:
    """按代码建立个股档案，并落盘 var/stock_profiles/<code>.json。

    数据源优先级：通达信（行情+财务+K线）→ 东方财富妙想（行情+估值+财务）→ 本地最近一次建档缓存。
    任一路径均保留 warnings 与来源标注，不编造缺失数值。
    """
    code = str(code).strip()
    if not _CODE_RE.match(code):
        raise ValueError("股票代码须为 6 位数字")
    c = client or TDXClient(timeout=20)
    warnings: List[str] = []
    parsed: Optional[Dict[str, Any]] = None
    name_from_source = None
    industry_from_source = None
    sources: List[str] = []
    tech = {"as_of": None, "bars": 0}

    try:
        quote_data = None
        for attempt in range(2):
            try:
                quote_data = c.quotes(code, setcode_of(code))
                break
            except Exception:
                if attempt == 1:
                    raise
                time.sleep(1)
        parsed = parse_quote_payload(quote_data)
        warnings.extend(parsed.pop("warnings", []))
        sources.append("通达信 tdx_quotes")
        if include_kline:
            try:
                tech = compute_technical(c.kline(code, setcode_of(code), "4", 90))
                sources.append("通达信 tdx_kline")
            except Exception as e:
                warnings.append(f"K线获取失败：{str(e)[:80]}")
    except Exception as tdx_err:
        warnings.append(f"通达信暂不可用：{str(tdx_err)[:100]}")
        try:
            mx = mx_client or MXClient(timeout=20)
            q_payload = None
            for attempt in range(3):
                try:
                    q_payload = mx.call(
                        f"{code} 最新收盘价、涨跌幅、换手率、量比、市盈率、市净率、总市值、流通市值、股息率、上市日期、所属行业")
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    time.sleep(1)
            fin_payload = None
            try:
                fin_payload = mx.call(
                    f"{code} 最近财报营业收入、归属于母公司股东的净利润、销售毛利率、资产负债率、每股净资产")
            except Exception:
                pass
            parsed = parse_mx_payload(q_payload, fin_payload)
            warnings.extend(parsed.pop("warnings", []))
            name_from_source = parsed.pop("name", None)
            industry_from_source = parsed.pop("industry", None)
            sources.append("东方财富妙想 mx_ashare_finance_data")
        except Exception as mx_err:
            warnings.append(f"妙想暂不可用：{str(mx_err)[:100]}")
            cached = load_stock_profile(code)
            if cached:
                cached = dict(cached)
                cached["warnings"] = list(cached.get("warnings") or []) + warnings + ["上游暂不可用，返回最近一次建档缓存"]
                return cached
            raise RuntimeError(f"个股档案建立失败：通达信 {tdx_err}；妙想 {mx_err}") from mx_err

    news = (_read_json(os.path.join("var", "stock_news.json"), []) or [None])[0]
    industry_map = _read_json(os.path.join("var", "industry_map.json"), {})
    name = name_from_source or resolve_name(code, c, news)
    if name:
        save_name(code, name)
    else:
        warnings.append("名称未从已连接数据源取得")
    industry = industry_map.get(code) or industry_from_source
    if not industry:
        industry = resolve_industry(code, industry_map, mx_client) or parsed["meta"].get("industry_code") or None
        if industry and industry.isdigit():
            warnings.append("行业名称未从已连接数据源取得，暂显示通达信行业代码")
    excluded = is_excluded(code, name or "", industry or "")
    try:
        history = legacy_profile.get_legacy_profile(code)
    except Exception as e:
        history = {"available": False, "warnings": [f"历史档案读取失败：{str(e)[:80]}"]}
    profile = {
        "code": code,
        "name": name,
        "exchange": "上交所" if setcode_of(code) == "1" else ("深交所" if setcode_of(code) == "0" else "北交所"),
        "segment": segment_of(code),
        "industry": industry,
        "cold_excluded": excluded,
        "exclude_reason": "命中冷门排除规则" if excluded else "",
        **parsed,
        "technical": tech,
        "events": collect_events(code, news),
        "history": history,
        "market_context": market_context(),
        "sources": sources + ["本地 var/stock_news.json", "本地 var/industry_map.json",
                              "本地 var/market_reviews.json",
                              "历史档案 data/legacy（资金画像 / 股性 / 事件）"],
        "as_of": parsed["quote"]["as_of"] or tech.get("as_of"),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "warnings": warnings,
    }
    os.makedirs(PROFILE_DIR, exist_ok=True)
    with open(os.path.join(PROFILE_DIR, f"{code}.json"), "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)
    return profile


def load_stock_profile(code: str) -> Optional[Dict[str, Any]]:
    path = os.path.join(PROFILE_DIR, f"{str(code).strip()}.json")
    return _read_json(path, None)


def list_stock_profiles() -> List[Dict[str, Any]]:
    if not os.path.isdir(PROFILE_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(PROFILE_DIR)):
        if not fn.endswith(".json"):
            continue
        p = load_stock_profile(fn[:-5])
        if isinstance(p, dict):
            q = p.get("quote") or {}
            out.append({"code": p.get("code"), "name": p.get("name"),
                        "price": q.get("price"), "change_pct": q.get("change_pct"),
                        "as_of": p.get("as_of"), "generated_at": p.get("generated_at")})
    return out


def build_profiles_batch(codes: List[str], limit: Optional[int] = None) -> Dict[str, Any]:
    """批量建档：逐个调用 build_stock_profile，单只失败不中断，返回统计。

    codes 由调用方提供（如档案建立范围过滤后的代码清单）；limit 限制本次建档数量，
    便于分批执行、避免一次撞上游配额。
    """
    codes = [str(c).strip() for c in codes]
    if limit:
        codes = codes[:limit]
    ok = 0
    results: List[Dict[str, Any]] = []
    for code in codes:
        try:
            p = build_stock_profile(code)
            ok += 1
            results.append({"code": code, "ok": True, "name": p.get("name")})
        except Exception as e:
            results.append({"code": code, "ok": False, "error": f"{type(e).__name__}: {e}"})
    return {"total": len(codes), "ok": ok, "failed": len(codes) - ok, "results": results}
