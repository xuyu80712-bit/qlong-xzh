# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 数据接入层。

数据源优先级（已实测）：
  实时行情：东财 push2（0.14s，稳定） > 妙想 MX（备用） > 通达信 TDX（配额耗尽时不可用）
  日线：Tushare daily / stk_limit（盘后）+ 主系统 var/factor_cache 只读
  涨停池：东财 push2ex 涨停池（含连板数/封板时间/炸板数）
  主线：主系统 var/hot_mainline/latest.json（15:12 生成）
  板块归因：东财 f127（行业）/ f128（概念）
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LocModel/1.0"
_HTTP_TIMEOUT = 8


def _get_json(url: str, retries: int = 1) -> Optional[dict]:
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.25)
    if last is not None:
        raise last
    return None


# ---------------------------------------------------------------- 东财 push2 实时行情
_EM_FIELDS = "f43,f44,f45,f46,f47,f48,f50,f52,f57,f58,f60,f127,f128,f170,f169,f171,f168"


def em_secid(code: str) -> str:
    c = code.split(".")[0]
    if c.startswith(("6", "9")):
        return "1." + c
    if c.startswith(("4", "8")) or c.startswith("920"):
        return "0." + c
    return "0." + c


def fetch_em_quotes(codes: Iterable[str], chunk: int = 80) -> Dict[str, dict]:
    """东财 push2 批量实时行情。返回 {6位代码: {price, prev_close, open, high, low,
    volume, amount, turnover, name, industry, concepts, pct, limit_up}}。

    单位约定：price/open/high/low/prev_close 为元；amount 为元；turnover 为 %。
    """
    out: Dict[str, dict] = {}
    codes = [c.split(".")[0].zfill(6) for c in codes]
    for i in range(0, len(codes), chunk):
        part = codes[i:i + chunk]
        secids = ",".join(em_secid(c) for c in part)
        url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2"
               f"&fields={_EM_FIELDS}&secids={urllib.parse.quote(secids)}")
        try:
            j = _get_json(url)
        except Exception:  # noqa: BLE001
            continue
        rows = ((j or {}).get("data") or {}).get("diff") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        for r in rows:
            code = str(r.get("f57") or "").zfill(6)
            if not code or code == "000000":
                continue
            pct = _f(r.get("f170"))
            price = _f(r.get("f43"))
            prev = _f(r.get("f60"))
            if price <= 0:
                continue
            out[code] = {
                "code": code,
                "name": r.get("f58") or "",
                "price": price,
                "pct": pct,
                "prev_close": prev,
                "open": _f(r.get("f46")),
                "high": _f(r.get("f44")),
                "low": _f(r.get("f45")),
                "volume": _f(r.get("f47")),
                "amount": _f(r.get("f48")),
                "turnover": _f(r.get("f50")),
                "ratio": _f(r.get("f168")) if r.get("f168") is not None else _f(r.get("f50")),
                "industry": r.get("f127") if isinstance(r.get("f127"), str) else "",
                "concepts": r.get("f128") if isinstance(r.get("f128"), str) else "",
                "pct_5d": _f(r.get("f169")),
                "source": "eastmoney_push2",
            }
        time.sleep(0.05)
    return out


def _f(v: Any) -> float:
    if v is None or v == "" or v == "-":
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def fetch_em_quote_single(code: str) -> Optional[dict]:
    m = fetch_em_quotes([code])
    return m.get(code.split(".")[0].zfill(6))


# ---------------------------------------------------------------- 东财涨停池
def fetch_em_zt_pool(trade_date: str, pagesize: int = 200) -> List[dict]:
    """东财涨停池（push2ex）。trade_date=YYYYMMDD。返回带连板数 lbc、炸板次数
    zbc、封板时间 fbt 的涨停股列表(entries)；中途炸板回封也在其中。"""
    url = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
           f"&dpt=wz.ztzt&Pageindex=0&pagesize={pagesize}&sort=fbt:asc&date={trade_date}&_={int(time.time() * 1000)}")
    try:
        j = _get_json(url)
    except Exception:  # noqa: BLE001
        return []
    pool = ((j or {}).get("data") or {}).get("pool") or []
    out = []
    for r in pool:
        c = str(r.get("c") or "").zfill(6)
        out.append({
            "code": c,
            "name": r.get("n") or "",
            "price": round(_f(r.get("p")) / 100.0, 2),
            "pct": round(_f(r.get("zdp")), 2),
            "amount": _f(r.get("amount")),
            "float_mv": _f(r.get("ltsz")),
            "turnover": round(_f(r.get("hs")), 2),
            "lianban": int(r.get("lbc") or 1),
            "zbc": int(r.get("zbc") or 0),
            "fbt": str(r.get("fbt") or ""),
            "lbt": str(r.get("lbt") or ""),
            "fund": _f(r.get("fund")),
            "hybk": r.get("hybk") or "",
        })
    return out


def fetch_em_zhaban_pool(trade_date: str, pagesize: int = 200) -> List[dict]:
    """东财炸板池（触及涨停未封住）。"""
    url = ("https://push2ex.eastmoney.com/getTopicZBPool?ut=7eea3edcaed734bea9cbfc24409ed989"
           f"&dpt=wz.ztzt&Pageindex=0&pagesize={pagesize}&sort=fbt:asc&date={trade_date}&_={int(time.time() * 1000)}")
    try:
        j = _get_json(url)
    except Exception:  # noqa: BLE001
        return []
    pool = ((j or {}).get("data") or {}).get("pool") or []
    out = []
    for r in pool:
        out.append({
            "code": str(r.get("c") or "").zfill(6),
            "name": r.get("n") or "",
            "price": round(_f(r.get("p")) / 100.0, 2),
            "pct": round(_f(r.get("zdp")), 2),
            "turnover": round(_f(r.get("hs")), 2),
            "zbc": int(r.get("zbc") or 0),
            "hybk": r.get("hybk") or "",
        })
    return out


# ---------------------------------------------------------------- 同花顺热榜
def fetch_ths_hot_list() -> Dict[str, dict]:
    """同花顺热榜（题材热度代理，非交易时间仍可用）。返回 {代码: {rank, tag, rate}}。"""
    url = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock?stock_type=a&type=hour&list_type=normal"
    try:
        j = _get_json(url)
    except Exception:  # noqa: BLE001
        return {}
    out: Dict[str, dict] = {}
    for i, r in enumerate(((j or {}).get("data") or {}).get("stock_list") or []):
        c = str(r.get("code") or "").zfill(6)
        tag = r.get("tag") or {}
        out[c] = {"rank": i + 1, "pop_tag": tag.get("popularity_tag") or "",
                  "concept_tag": tag.get("concept_tag") or [], "name": r.get("name") or ""}
    return out


# ---------------------------------------------------------------- Tushare（盘后日线）
_TOKEN: Optional[str] = None


def ts_token() -> str:
    global _TOKEN
    if _TOKEN is None:
        from config import load_env_value
        _TOKEN = load_env_value("TUSHARE_TOKEN", "TUSHARE_TOKEN")
    return _TOKEN or ""


def ts_query(api: str, params: dict, retries: int = 2) -> List[dict]:
    """Tushare Pro 查询。token 来自 环境变量 / var/settings.json / DSA .env。"""
    tok = ts_token()
    if not tok:
        raise RuntimeError("未找到 TUSHARE_TOKEN")
    body = json.dumps({"api_name": api, "token": tok, "params": params, "fields": ""}).encode()
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request("http://api.tushare.pro", data=body,
                                         headers={"Content-Type": "application/json",
                                                  "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                j = json.loads(r.read())
            if j.get("code") != 0:
                raise RuntimeError(f"{api}: {j.get('msg')}")
            data = j.get("data") or {}
            fields = data.get("fields") or []
            items = data.get("items") or []
            return [dict(zip(fields, row)) for row in items]
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0)
    raise RuntimeError(f"tushare {api} 失败: {last}")


def ts_daily(trade_date: str) -> List[dict]:
    return ts_query("daily", {"trade_date": trade_date})


def ts_limit(trade_date: str) -> List[dict]:
    return ts_query("stk_limit", {"trade_date": trade_date})


# ---------------------------------------------------------------- 交易日历（读主系统缓存）
_CAL: Optional[dict] = None


def _load_cal() -> dict:
    global _CAL
    if _CAL is None:
        from config import TRADING_CALENDAR
        try:
            _CAL = json.loads(TRADING_CALENDAR.read_text(encoding="utf-8"))
        except Exception:
            _CAL = {}
    return _CAL


def is_trade_day(date8: str) -> Optional[bool]:
    """主系统缓存交易日历（年份 -> {YYYYMMDD: 0/1}）。无缓存返回 None。"""
    cal = _load_cal()
    year = date8[:4]
    week = cal.get(year)
    if not isinstance(week, dict):
        return None
    v = week.get(date8)
    return None if v is None else bool(int(v))


def prev_trade_day(date8: str) -> str:
    """上一交易日（YYYYMMDD）。优先用主系统日历，缺失时用 Tushare trade_cal。"""
    cal = _load_cal().get(date8[:4])
    if isinstance(cal, dict):
        cands = sorted(k for k, v in cal.items() if str(k) < date8 and str(v) == "1")
        if cands:
            return cands[-1]
    rows = ts_query("trade_cal", {"exchange": "SSE", "start_date": "20261101",
                                  "end_date": date8, "is_open": "1"})
    dates = sorted(str(r["cal_date"]) for r in rows if str(r["cal_date"]) < date8)
    if not dates:
        raise RuntimeError(f"无法确定 {date8} 的上一交易日")
    return dates[-1]


def next_trade_day(date8: str) -> Optional[str]:
    cal = _load_cal().get(date8[:4])
    if isinstance(cal, dict):
        cands = sorted(k for k, v in cal.items() if str(k) > date8 and str(v) == "1")
        if cands:
            return cands[0]
    return None


# ---------------------------------------------------------------- 主系统主线快照
def load_mainline_snapshot() -> dict:
    """读主系统 var/hot_mainline/latest.json。返回 {file_generated_at, date, stock_mainline}。"""
    from config import MAINLINE_LATEST
    try:
        d = json.loads(MAINLINE_LATEST.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {
        "date": d.get("date") or "",
        "generated_at": d.get("generated_at") or "",
        "mainline_count": d.get("mainline_count"),
        "stock_mainline": d.get("stock_mainline") or {},
        "plates": (d.get("xu_plates") or []) + (d.get("em_plates") or []),
    }

