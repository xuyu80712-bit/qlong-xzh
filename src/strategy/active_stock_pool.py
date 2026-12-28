"""30 日滚动活股池（每日尾盘选股唯一候选范围，v2.0）。

老板口径（规则参数见 config/active_stock_pool.json）：
1. 价格 4–15 元；近 30 个交易日内曾经涨停封板的个股入池；当日涨停炸板（冲板/封板失败/烂板）符合价格条件直接入池；
2. 固定剔除：300/301/688/689/920/北交所、ST/*ST/S/退市风险标的、银行/证券板块，
   以及基本面暴雷、大额减持、立案调查等风险股；新增公开利空同步更新档案并立刻移出；
3. 滚动维护：个股入池开始按交易日计时，满 30 个交易日且期间再无涨停/炸板记录则移出；每日新增当日炸板/涨停票；
4. 每只入池个股自动生成档案：首次入池日期、历次涨停/炸板日期、涨停原因（代理）、所属板块、
   主力资金历史记录（main_net_history）与逐条事件来源；
5. 每日收盘后同步生成 output/活股池资金覆盖核对清单_<YYYYMMDD>.md（含板块龙一/龙二/龙三标注）；
   尾盘选股只允许在清单标记【保留参与尾盘选股】的标的内筛选，池外及清单后置标的一律不选；
6. 两类标记：【涨停标的（成功涨停）】与【炸板试盘标的（炸板试盘）】，权重不同，炸板票重点看承接，
   不直接当强势涨停；尾盘按主线题材、板块资金、主力净额、量价、均线共振五维打分并叠加板块龙头地位权重。

数据源：本地日线 var/factor_cache/raw/<YYYYMMDD>.parquet（近 30 交易日精确判定涨停/炸板）
+ 交易日历 var/trading_calendar.json + 东财 push2ex 涨停池/炸板池（dpt=wz.ztzt，当日封单/首封/炸板次数/行业）
+ 东财 ulist 当日主力资金 + Tushare moneyflow 近 5 日主力资金 + 热点主线快照（题材/板块资金代理，缺口如实标注）。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config" / "active_stock_pool.json"
POOL_DIR = ROOT / "var" / "active_stock_pool"
PROFILE_DIR = POOL_DIR / "profiles"
RAW_KLINE_DIR = ROOT / "var" / "factor_cache" / "raw"
BASIC_PATH = ROOT / "var" / "factor_cache" / "stock_basic.parquet"
INDUSTRY_MAP_PATH = ROOT / "var" / "industry_map.json"
STOCK_NEWS_PATH = ROOT / "var" / "stock_news.json"
HOT_MAINLINE_DIR = ROOT / "var" / "hot_mainline"
LIMITUP_ARCHIVE_DIR = ROOT / "var" / "limitup_archive"
INTRADAY_FLOW_DIR = ROOT / "var" / "intraday_flow"
OUTPUT_DIR = ROOT / "output"

EM_UT = "7eea3edcaed734bea9cbfc24409ed989"
EM_ZT_URL = "https://push2ex.eastmoney.com/getTopicZTPool"
EM_ZB_URL = "https://push2ex.eastmoney.com/getTopicZBPool"
EM_ULIST_URL = "https://push2delay2.eastmoney.com/api/qt/ulist.np/get"
EM_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
EM_FUND_SOURCE = "东财 push2delay2 ulist.np/get（f62 主力净额 / f184 净额占比）"
DISCLAIMER = ("以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。"
              "任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，"
              "必要时咨询持牌专业机构。过往表现不预示未来收益。")

DEFAULT_CONFIG: Dict[str, Any] = {
    "lookback_trading_days": 30,
    "lookback_calendar_days": 30,  # 兼容旧字段；滚动口径以 lookback_trading_days 为准
    "price_min": 4.0, "price_max": 15.0,
    "mainboard_prefixes": ["600", "601", "603", "605", "000", "001", "002", "003"],
    "excluded_code_prefixes": ["300", "301", "688", "689", "920", "4", "8"],
    "excluded_name_keywords": ["ST", "*ST", "退", "S"],
    "excluded_sector_keywords": ["银行", "证券", "券商"],
    "risk_keywords": ["立案调查", "立案", "大额减持", "减持", "暴雷", "退市风险",
                      "财务造假", "停牌核查", "问询函", "监管函"],
    "tag_weights": {"成功涨停": 1.0, "炸板试盘": 0.7},
    "tail_score_weights": {"mainline_theme": 20, "sector_fund": 20, "main_net": 20,
                           "volume_price": 20, "ma_resonance": 20},
}


def load_config() -> Dict[str, Any]:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    return {**DEFAULT_CONFIG, **cfg}


def to_date(value: Optional[str] = None) -> datetime:
    if not value:
        return datetime.now()
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"日期格式应为 YYYY-MM-DD 或 YYYYMMDD，收到 {value}")


def day_str(value: Optional[str] = None) -> str:
    return to_date(value).strftime("%Y-%m-%d")


def compact_day(value: Optional[str] = None) -> str:
    return to_date(value).strftime("%Y%m%d")


def is_excluded(code: str, name: str = "", sector: str = "",
                risk_flags: Optional[Sequence[str]] = None,
                cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """固定排除清单：非主板/ST/退市/银行证券/风险股，返回 (是否剔除, 理由)。"""
    c = load_config() if cfg is None else cfg
    code = str(code or "").strip()
    if not code.isdigit() or len(code) != 6:
        return True, "无效证券代码"
    if code.startswith(tuple(c["excluded_code_prefixes"])):
        return True, f"板别剔除（{code[:3]} 开头，含创业板/科创板/北交所）"
    if not code.startswith(tuple(c["mainboard_prefixes"])):
        return True, "非沪深主板"
    up = str(name or "").upper().replace(" ", "")
    for kw in c["excluded_name_keywords"]:
        if kw.upper() in up:
            return True, f"名称命中剔除词：{kw}"
    text = f"{name or ''} {sector or ''}"
    for kw in c["excluded_sector_keywords"]:
        if kw in text:
            return True, f"板块剔除：{kw}"
    flags = " ".join(risk_flags or [])
    for kw in c["risk_keywords"]:
        if kw in flags or kw in text:
            return True, f"风险剔除：{kw}"
    return False, ""


def limit_up_price(pre_close: float) -> float:
    """沪深主板 10% 涨停价，四舍五入到分。"""
    return round(float(pre_close) * 1.1 + 1e-9, 2)


def classify_bar(pre_close: Optional[float], high: Optional[float],
                 close: Optional[float]) -> Optional[str]:
    """纯函数：由昨收/最高/收盘判定涨停或炸板（容错 0.02 元）。"""
    if pre_close is None or high is None or close is None:
        return None
    if pre_close <= 0:
        return None
    lp = limit_up_price(pre_close)
    if close >= lp - 0.02:
        return "limit_up"
    if high >= lp - 0.02:
        return "broken"
    return None


def _load_basic() -> Dict[str, Dict[str, str]]:
    """代码 → {name, industry}，来自本地 stock_basic.parquet。"""
    out: Dict[str, Dict[str, str]] = {}
    if BASIC_PATH.exists():
        try:
            df = pd.read_parquet(BASIC_PATH, columns=["symbol", "name", "industry"])
            for row in df.itertuples(index=False):
                out[str(row.symbol).zfill(6)] = {
                    "name": str(row.name or ""), "industry": str(row.industry or ""),
                }
        except Exception:  # noqa: BLE001
            pass
    if INDUSTRY_MAP_PATH.exists():
        try:
            inds = json.loads(INDUSTRY_MAP_PATH.read_text(encoding="utf-8"))
            for code, val in (inds or {}).items():
                rec = out.setdefault(str(code), {"name": "", "industry": ""})
                if not rec["industry"]:
                    rec["industry"] = str(val or "")
        except Exception:  # noqa: BLE001
            pass
    return out


def _risk_flags_map(as_of: str) -> Dict[str, List[str]]:
    """从 var/stock_news.json 近 7 日利空提取风险标记（代码 → 风险短语）。"""
    out: Dict[str, List[str]] = defaultdict(list)
    if not STOCK_NEWS_PATH.exists():
        return dict(out)
    try:
        data = json.loads(STOCK_NEWS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return dict(out)
    if not isinstance(data, list):
        return dict(out)
    day = to_date(as_of)
    kws = load_config()["risk_keywords"]
    for entry in data:
        if not isinstance(entry, dict):
            continue
        try:
            d = datetime.strptime(str(entry.get("date") or "")[:10], "%Y-%m-%d")
            if not (day - timedelta(days=10) <= d <= day + timedelta(days=1)):
                continue
        except ValueError:
            continue
        for neg in (entry.get("negatives") or []):
            if not isinstance(neg, dict):
                continue
            text = json.dumps(neg, ensure_ascii=False)
            if not any(k in text for k in kws):
                continue
            hit = next((c for c in re.findall(r"\b\d{6}\b", text)), None)
            if hit:
                kw = next((k for k in kws if k in text), "风险提示")
                if kw not in out[hit]:
                    out[hit].append(kw)
    return dict(out)


def trading_days_upto(as_of: str, count: int = 30) -> List[str]:
    """截至 as_of（含）最近 count 个交易日，升序 YYYY-MM-DD；日历不可用回退本地日线交易日文件。"""
    compact = compact_day(as_of)
    try:
        from src.data.trading_calendar import calendar_days
        cal = {**calendar_days(int(compact[:4]) - 1, allow_fetch=False),
               **calendar_days(int(compact[:4]))}
        days = sorted(d for d, flag in cal.items() if flag and d <= compact)[-count:]
        if days:
            return [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in days]
    except Exception:  # noqa: BLE001 - 日历不可用降级为本地日线文件
        pass
    stems = sorted(p.stem for p in RAW_KLINE_DIR.glob("*.parquet")
                   if len(p.stem) == 8 and p.stem.isdigit() and p.stem <= compact)
    days = stems[-count:]
    return [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in days]


def lookback_trading_days(cfg: Optional[Dict[str, Any]] = None) -> int:
    c = load_config() if cfg is None else cfg
    return int(c.get("lookback_trading_days") or c.get("lookback_calendar_days") or 30)


def _local_files(as_of: str, lookback_days: int) -> List[Path]:
    """只取最近 lookback_days 个交易日对应的本地日线文件（非自然日窗口）。"""
    allowed = set(trading_days_upto(as_of, lookback_days))
    day_limit = to_date(as_of)
    files = []
    for p in sorted(RAW_KLINE_DIR.glob("*.parquet")):
        try:
            d = datetime.strptime(p.stem, "%Y%m%d")
        except ValueError:
            continue
        if d.strftime("%Y-%m-%d") in allowed and d <= day_limit:
            files.append(p)
    return files


def scan_local_events(as_of: str, cfg: Optional[Dict[str, Any]] = None,
                      basic: Optional[Dict[str, Dict[str, str]]] = None) -> List[Dict[str, Any]]:
    """由本地日线精确判定近 30 个交易日全部涨停/炸板事件（含价格与排除过滤）。"""
    c = load_config() if cfg is None else cfg
    info = basic if basic is not None else _load_basic()
    risks = _risk_flags_map(as_of)
    events: List[Dict[str, Any]] = []
    for path in _local_files(as_of, lookback_trading_days(c)):
        day = f"{path.stem[:4]}-{path.stem[4:6]}-{path.stem[6:8]}"
        try:
            df = pd.read_parquet(path, columns=["ts_code", "pre_close", "high", "close",
                                                "pct_chg", "amount", "turnover_rate", "circ_mv"])
        except Exception:  # noqa: BLE001
            continue
        for row in df.itertuples(index=False):
            code = str(row.ts_code).split(".")[0].zfill(6)
            price = float(row.close) if pd.notna(row.close) else None
            if price is None or not (c["price_min"] <= price <= c["price_max"]):
                continue
            kind = classify_bar(row.pre_close if pd.notna(row.pre_close) else None,
                                row.high if pd.notna(row.high) else None, price)
            if not kind:
                continue
            meta = info.get(code, {"name": "", "industry": ""})
            sector = meta["industry"]
            excluded, reason = is_excluded(code, meta["name"], sector, risks.get(code), c)
            if excluded:
                continue
            events.append({
                "code": code, "name": meta["name"] or code, "date": day, "kind": kind,
                "price": round(price, 2),
                "limit_price": limit_up_price(float(row.pre_close)),
                "pct_chg": round(float(row.pct_chg), 2) if pd.notna(row.pct_chg) else None,
                "amount_wan": round(float(row.amount) / 10, 2) if pd.notna(row.amount) else None,
                "turnover_pct": round(float(row.turnover_rate), 2) if pd.notna(row.turnover_rate) else None,
                "float_mv_yi": round(float(row.circ_mv) / 1e4, 2) if pd.notna(row.circ_mv) else None,
                "sector": sector, "seal_amount_yi": None, "first_seal_time": None,
                "broken_times": None, "main_net_wan": None, "reason": "",
                "source": "本地日线 parquet",
            })
    return events


def _fetch_em_pool(url: str, day_compact: str, timeout: float = 12.0) -> List[Dict[str, Any]]:
    q = (f"{url}?ut={EM_UT}&dpt=wz.ztzt&Pageindex=0&pagesize=800"
         f"&sort=fbt%3Aasc&date={day_compact}")
    r = httpx.get(q, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return (r.json().get("data") or {}).get("pool") or []


def fetch_em_events(as_of: str, cfg: Optional[Dict[str, Any]] = None,
                    basic: Optional[Dict[str, Dict[str, str]]] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    """东财涨停池/炸板池：当日封单、首封时间、炸板次数、行业，结束后返回 (事件, 缺口)。"""
    c = load_config() if cfg is None else cfg
    info = basic if basic is not None else _load_basic()
    risks = _risk_flags_map(as_of)
    day = day_str(as_of)
    compact = compact_day(as_of)
    events: List[Dict[str, Any]] = []
    gaps: List[str] = []
    for kind, url in (("limit_up", EM_ZT_URL), ("broken", EM_ZB_URL)):
        try:
            rows = _fetch_em_pool(url, compact)
        except Exception as exc:  # noqa: BLE001
            gaps.append(f"东财{'涨停' if kind == 'limit_up' else '炸板'}池不可用：{type(exc).__name__}")
            continue
        for raw in rows:
            code = str(raw.get("c") or "").zfill(6)
            price = _em_price(raw.get("p"))
            if price is None or not (c["price_min"] <= price <= c["price_max"]):
                continue
            meta = info.get(code, {"name": "", "industry": ""})
            name = str(raw.get("n") or meta["name"] or code)
            sector = str(raw.get("hybk") or meta["industry"] or "")
            excluded, _ = is_excluded(code, name, sector, risks.get(code), c)
            if excluded:
                continue
            events.append({
                "code": code, "name": name, "date": day, "kind": kind,
                "price": round(price, 2), "limit_price": _em_price(raw.get("ztp")),
                "pct_chg": round(float(raw.get("zdp")), 2) if raw.get("zdp") is not None else None,
                "amount_wan": round(float(raw.get("amount")) / 1e4, 2) if raw.get("amount") else None,
                "turnover_pct": round(float(raw.get("hs")), 2) if raw.get("hs") is not None else None,
                "float_mv_yi": round(float(raw.get("ltsz")) / 1e8, 2) if raw.get("ltsz") else None,
                "sector": sector,
                "seal_amount_yi": round(float(raw.get("fund")) / 1e8, 4) if raw.get("fund") else None,
                "first_seal_time": _em_time(raw.get("fbt")),
                "broken_times": int(raw.get("zbc")) if raw.get("zbc") is not None else None,
                "main_net_wan": None, "reason": "",
                "source": "东财 push2ex 涨停池" if kind == "limit_up" else "东财 push2ex 炸板池",
            })
    return events, gaps


def _em_price(v: Any) -> Optional[float]:
    try:
        return float(v) / 1000.0 if v is not None else None
    except (TypeError, ValueError):
        return None


def _em_time(v: Any) -> Optional[str]:
    try:
        s = str(int(v)).zfill(6)
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    except (TypeError, ValueError):
        return None


def _ulist_secid(code: str) -> str:
    """东财 ulist secid：沪市 1.<code>，深市 0.<code>。"""
    return ("1." if str(code).startswith(("6", "9")) else "0.") + str(code)


def parse_ulist_fund(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """纯函数：解析东财 ulist.np/get 批量行情/资金 → {code: {main_net_wan, net_ratio_pct, ...}}。"""
    diff = ((payload or {}).get("data") or {}).get("diff") or []
    out: Dict[str, Dict[str, Any]] = {}
    for row in diff:
        if not isinstance(row, dict) or not row.get("f12"):
            continue
        f62 = row.get("f62")
        f184 = row.get("f184")
        out[str(row["f12"])] = {
            "name": row.get("f14"),
            "price": _num_or_none(row.get("f2")),
            "chg_pct": _num_or_none(row.get("f3")),
            "main_net_wan": round(float(f62) / 1e4, 2) if isinstance(f62, (int, float)) else None,
            "net_ratio_pct": round(float(f184), 2) if isinstance(f184, (int, float)) else None,
        }
    return out


def _num_or_none(v: Any) -> Optional[float]:
    try:
        return float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None


def fetch_em_fund_flow(codes: Sequence[str], batch: int = 80, timeout: float = 12.0) -> Dict[str, Dict[str, Any]]:
    """按代码批量取东财当日主力净额与净额占比（f62/f184），失败分批降级不中断。"""
    uniq = sorted({str(c) for c in codes if c})
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(uniq), batch):
        secids = ",".join(_ulist_secid(c) for c in uniq[i:i + batch])
        url = (f"{EM_ULIST_URL}?fltt=2&invt=2&secids={secids}"
               "&fields=f12,f14,f2,f3,f62,f184")
        for attempt in range(3):
            try:
                r = httpx.get(url, timeout=timeout, headers=EM_HEADERS)
                r.raise_for_status()
                parsed = parse_ulist_fund(r.json())
                out.update(parsed)
                if len(parsed) >= len(uniq[i:i + batch]) * 0.9:
                    break
            except Exception:  # noqa: BLE001 - 单批失败重试，仍失败不阻断池构建
                continue
    return out


def _enrich_reason_and_fund(events: List[Dict[str, Any]], as_of: str,
                            em_fund: Optional[Dict[str, Dict[str, Any]]] = None,
                            fetch_fund: bool = True) -> List[str]:
    """用热点主线快照、涨停档案、东财批量资金与盘中资金流快照补涨停原因代理与主力资金，缺口如实标注。"""
    day = day_str(as_of)
    compact = compact_day(as_of)
    ml = _read_json(HOT_MAINLINE_DIR / f"hot_mainline_{compact}.json", {})
    arch = _read_json(LIMITUP_ARCHIVE_DIR / f"{day}.json", {})
    flow = _read_json(INTRADAY_FLOW_DIR / f"watch_{compact}.json", {})
    concepts = {r["code"]: r.get("concepts") or "" for r in (arch.get("rows") or []) if r.get("code")}
    arch_net: Dict[str, Optional[float]] = {}
    for p in sorted(LIMITUP_ARCHIVE_DIR.glob("*.json")):
        if p.name.startswith(("monthly_", "pick_")):
            continue
        d = _read_json(p, {}) or {}
        for r in (d.get("rows") or []):
            if r.get("code") and r.get("main_net_wan") is not None:
                arch_net[r["code"]] = r.get("main_net_wan")
    main_net = {r["code"]: r.get("main_net_wan") for r in (arch.get("rows") or []) if r.get("code")}
    main_net = {**arch_net, **{k: v for k, v in main_net.items() if v is not None}}
    rows = (flow.get("all_rows") or []) if isinstance(flow, dict) else []
    if rows:
        main_net.update({r["code"]: r.get("main_net_wan") for r in rows if r.get("code")})
    codes = sorted({ev["code"] for ev in events})
    em_fund = em_fund or {}
    fund_time = datetime.now().strftime("%Y-%m-%d %H:%M")
    stock_ml = ml.get("stock_mainline") or {}
    for ev in events:
        code = ev["code"]
        if ev["date"] == day:
            f = em_fund.get(code) or {}
            if f.get("main_net_wan") is not None:
                ev["main_net_wan"] = f["main_net_wan"]
                ev["main_net_ratio_pct"] = f.get("net_ratio_pct")
                ev["main_net_source"] = EM_FUND_SOURCE
                ev["main_net_as_of"] = fund_time
            elif main_net.get(code) is not None:
                ev["main_net_wan"] = main_net[code]
                ev["main_net_source"] = "妙想涨停档案 / 盘中资金流快照"
                ev["main_net_as_of"] = day
        elif ev.get("main_net_wan") is None and main_net.get(code) is not None:
            ev["main_net_wan"] = main_net[code]
        reasons: List[str] = []
        m = stock_ml.get(code) or {}
        if m.get("best_rating"):
            reasons.append(f"{m.get('best_rating')}（主线强度 {m.get('best_strength')}）")
        cons = concepts.get(code) or ""
        if cons:
            tags = [t.strip() for t in str(cons).split("、") if t.strip() and "中盘" not in t and "小盘" not in t]
            if tags:
                reasons.append("概念：" + "、".join(tags[:4]))
        if not reasons and ev.get("sector"):
            reasons.append(f"行业归因：{ev['sector']}")
        ev["reason"] = "；".join(reasons) or "未覆盖"
    gaps = []
    if not ml:
        gaps.append("热点主线快照缺失，主线题材归因未覆盖")
    if not concepts:
        gaps.append("妙想涨停档案缺失，原始涨停原因与概念未覆盖；以行业/主线题材归因代理")
    if fetch_fund:
        covered = sum(1 for c in codes if (em_fund.get(c) or {}).get("main_net_wan") is not None)
        if codes and covered < len(codes):
            gaps.append(f"东财批量主力资金覆盖 {covered}/{len(codes)}，其余回退妙想/盘中快照或记未覆盖")
    elif not main_net:
        gaps.append("当日主力资金快照缺失，个股主力净额记未覆盖")
    return gaps


def merge_events(groups: Sequence[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """按 (code, date) 合并事件，后序来源（东财实时）覆盖前序（本地日线）的细粒度字段。"""
    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for group in groups:
        for ev in group:
            key = (ev["code"], ev["date"])
            prev = merged.get(key)
            if prev is None:
                merged[key] = dict(ev)
            else:
                for k, v in ev.items():
                    if v is not None and v != "":
                        prev[k] = v
                # 当日东财炸板池优先于涨停池（若同时出现，按炸板标记承接风险）
                if prev["kind"] == "limit_up" and ev["kind"] == "broken":
                    prev["kind"] = "broken"
    return sorted(merged.values(), key=lambda x: (x["date"], x["code"]))


def build_profiles(events: List[Dict[str, Any]], as_of: str, cfg: Optional[Dict[str, Any]] = None,
                   out_dir: Optional[Path] = None,
                   fund_map: Optional[Dict[str, Dict[str, Any]]] = None,
                   fund_time: Optional[str] = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按个股生成/更新档案，返回 (活跃档案, 移出档案)。"""
    c = load_config() if cfg is None else cfg
    pdir = Path(out_dir or PROFILE_DIR)
    pdir.mkdir(parents=True, exist_ok=True)
    by_code: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for ev in events:
        by_code[ev["code"]].append(ev)
    day = to_date(as_of)
    horizon = lookback_trading_days(c)
    today_s = day.strftime("%Y-%m-%d")
    tdays = trading_days_upto(as_of, horizon + 10)
    tday_idx = {d: i for i, d in enumerate(tdays)}
    cur_idx = tday_idx.get(today_s, len(tdays) - 1)
    active: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    for code, evs in sorted(by_code.items()):
        evs.sort(key=lambda x: x["date"])
        lu_dates = sorted({e["date"] for e in evs if e["kind"] == "limit_up"})
        zb_dates = sorted({e["date"] for e in evs if e["kind"] == "broken"})
        tags = []
        if lu_dates:
            tags.append("成功涨停")
        if zb_dates:
            tags.append("炸板试盘")
        last = evs[-1]
        last_active = max(lu_dates + zb_dates)
        # 按交易日计时：自最近一次涨停/炸板起满 30 个交易日无新记录则移出
        if last_active in tday_idx:
            stale = (cur_idx - tday_idx[last_active]) >= horizon
        else:
            # 事件日不在交易日历（停牌/补录）：按约 5/7 折算交易日，宁可保守保留也不误移出
            stale = (day - to_date(last_active)).days * 5.0 / 7.0 >= horizon
        old = _read_json(pdir / f"{code}.json", {})
        first_entry = old.get("first_entry_date") or evs[0]["date"]
        fund_ev = next((e for e in reversed(evs) if e.get("main_net_wan") is not None), None)
        profile = {
            "code": code, "name": last.get("name") or old.get("name") or code,
            "first_entry_date": first_entry,
            "limit_up_dates": lu_dates, "broken_dates": zb_dates,
            "tags": tags,
            "primary_tag": "成功涨停" if lu_dates else "炸板试盘",
            "tag_weight": float(c["tag_weights"]["成功涨停"] if lu_dates else c["tag_weights"]["炸板试盘"]),
            "limit_up_reason": next((e["reason"] for e in reversed(evs) if e["kind"] == "limit_up" and e.get("reason")),
                                    last.get("reason") or "未覆盖"),
            "main_net_wan": fund_ev.get("main_net_wan") if fund_ev else None,
            "main_net_ratio_pct": fund_ev.get("main_net_ratio_pct") if fund_ev else None,
            "main_net_as_of": fund_ev.get("main_net_as_of") if fund_ev else None,
            "main_net_source": fund_ev.get("main_net_source") if fund_ev else None,
            "sector": last.get("sector") or old.get("sector") or "未分类",
            "last_price": last.get("price"), "last_active_date": last_active,
            "status": "removed" if stale else "active",
            "removed_date": last_active if stale else None,
            "main_net_history": list(old.get("main_net_history") or [])[-15:],
            "events": evs,
        }
        # 当日主力资金快照覆盖全部活跃个股，并追加到个股主力资金历史记录（不伪造历史）
        if not stale and fund_map:
            f = fund_map.get(code) or {}
            if f.get("main_net_wan") is not None:
                profile["main_net_wan"] = f["main_net_wan"]
                profile["main_net_ratio_pct"] = f.get("net_ratio_pct")
                profile["main_net_as_of"] = fund_time or today_s
                profile["main_net_source"] = EM_FUND_SOURCE
                rec = {
                    "date": today_s, "main_net_wan": f["main_net_wan"],
                    "net_ratio_pct": f.get("net_ratio_pct"),
                    "as_of": profile["main_net_as_of"], "source": EM_FUND_SOURCE,
                }
                hist = [h for h in profile["main_net_history"] if h.get("date") != today_s]
                profile["main_net_history"] = (hist + [rec])[-15:]
        (pdir / f"{code}.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
        (removed if stale else active).append(profile)
    return active, removed


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def update_pool(as_of: Optional[str] = None, cfg: Optional[Dict[str, Any]] = None,
                fetch_live: bool = True, out_dir: Optional[Path] = None,
                with_checklist: bool = True) -> Dict[str, Any]:
    """构建/滚动更新 30 交易日活股池，并同步生成当日资金覆盖核对清单。"""
    c = load_config() if cfg is None else cfg
    day = day_str(as_of)
    compact = compact_day(as_of)
    base = Path(out_dir or POOL_DIR)
    pdir = base / "profiles"
    info = _load_basic()
    local = scan_local_events(day, c, info)
    gaps: List[str] = []
    live: List[Dict[str, Any]] = []
    if fetch_live:
        live, live_gaps = fetch_em_events(day, c, info)
        gaps += live_gaps
    events = merge_events([local, live])
    codes = sorted({ev["code"] for ev in events})
    fund_time = datetime.now().strftime("%Y-%m-%d %H:%M")
    em_fund = fetch_em_fund_flow(codes) if fetch_live and codes else {}
    gaps += _enrich_reason_and_fund(events, day, em_fund=em_fund, fetch_fund=fetch_live)
    active, removed = build_profiles(events, day, c, pdir,
                                     fund_map=em_fund, fund_time=fund_time)
    payload = {
        "rule_name": c["rule_name"], "version": c["version"],
        "as_of": day, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "lookback_trading_days": lookback_trading_days(c),
        "lookback_calendar_days": c.get("lookback_calendar_days", 30),
        "trading_days": trading_days_upto(day, lookback_trading_days(c)),
        "price_range": [c["price_min"], c["price_max"]],
        "source": "本地日线 parquet（近30交易日）+ 东财 push2ex 涨停/炸板池（当日）+ 东财 ulist 批量主力资金（当日）",
        "active_count": len(active),
        "success_limit_up_count": sum(1 for p in active if "成功涨停" in p["tags"]),
        "broken_try_count": sum(1 for p in active if "炸板试盘" in p["tags"]),
        "both_tag_count": sum(1 for p in active if len(p["tags"]) == 2),
        "main_net_covered": sum(1 for p in active if p.get("main_net_wan") is not None),
        "removed_count": len(removed),
        "codes": [p["code"] for p in active],
        "profiles": active,
        "removed": [{"code": p["code"], "name": p["name"], "last_active_date": p["last_active_date"]}
                    for p in removed],
        "data_gaps": gaps,
        "disclaimer": DISCLAIMER,
    }
    base.mkdir(parents=True, exist_ok=True)
    (base / "active_pool.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (base / f"pool_{compact}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report = _render_pool_report(payload)
    (OUTPUT_DIR / f"短线活股基础池_{day}.md").write_text(report, encoding="utf-8")
    out: Dict[str, Any] = {
        "status": "ok", "as_of": day, "active_count": len(active),
        "success_limit_up_count": payload["success_limit_up_count"],
        "broken_try_count": payload["broken_try_count"],
        "removed_count": len(removed), "pool_path": str(base / "active_pool.json"),
        "report_path": str(OUTPUT_DIR / f"短线活股基础池_{day}.md"),
        "data_gaps": gaps,
    }
    if with_checklist:
        from src.strategy import active_pool_checklist as apc
        chk = apc.build_checklist(payload, day, c)
        out.update({
            "checklist_path": chk["checklist_path"],
            "checklist_json": chk["json_path"],
            "retained_count": chk["retained_count"],
            "leader_count": chk["leader_count"],
            "data_gaps": gaps + chk.get("data_gaps", []),
        })
    return out


def load_pool(as_of: Optional[str] = None, pool_dir: Optional[Path] = None) -> Dict[str, Any]:
    """读取当前活股池；不存在返回空结构（下游 fail-closed）。"""
    base = Path(pool_dir or POOL_DIR)
    path = base / f"pool_{compact_day(as_of)}.json" if as_of else base / "active_pool.json"
    return _read_json(path, {"status": "missing", "as_of": day_str(as_of), "codes": [], "profiles": []})


def _render_pool_report(p: Dict[str, Any]) -> str:
    lines = [
        f"# 短线活股基础池（{p['as_of']}）", "",
        f"> **数据源与时点**：{p['source']}；生成 {p['generated_at']}；回溯 {p.get('lookback_trading_days', 30)} 个交易日，"
        f"价格 {p['price_range'][0]}–{p['price_range'][1]} 元，红涨绿跌。本池为每日尾盘选股唯一候选范围，"
        f"尾盘仅允许在核对清单标记【保留参与尾盘选股】的标的内筛选。",
        "",
        "## 一、池总览",
        "",
        "| 指标 | 数值 |", "|---|---|",
        f"| 当前活跃个股 | {p['active_count']} 只 |",
        f"| 【成功涨停】标签 | {p['success_limit_up_count']} 只 |",
        f"| 【炸板试盘】标签 | {p['broken_try_count']} 只 |",
        f"| 两类兼具 | {p['both_tag_count']} 只 |",
        f"| 主力资金已覆盖 | {p.get('main_net_covered', 0)} / {p['active_count']} 只（东财 f62/f184，{p['generated_at']}） |",
        f"| 满 30 日无记录已移出 | {p['removed_count']} 只 |",
        "",
        "## 二、入池明细（按最近活跃日倒序）",
        "",
        "| 代码 | 名称 | 主标记 | 首次入池 | 涨停日期 | 炸板日期 | 最新价 | 板块 | 主力净额(万) | 净额占比 | 涨停原因/题材代理 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for prof in sorted(p["profiles"], key=lambda x: x["last_active_date"], reverse=True):
        lu = "、".join(prof["limit_up_dates"][-3:]) or "—"
        zb = "、".join(prof["broken_dates"][-3:]) or "—"
        net = f"{prof['main_net_wan']:+,.0f}" if prof.get("main_net_wan") is not None else "未覆盖"
        ratio = f"{prof['main_net_ratio_pct']:+.2f}%" if prof.get("main_net_ratio_pct") is not None else "—"
        reason = str(prof.get("limit_up_reason") or "未覆盖").replace("|", "／")[:60]
        lines.append(
            f"| {prof['code']} | {prof['name']} | {prof['primary_tag']} | {prof['first_entry_date']} | "
            f"{lu} | {zb} | {prof.get('last_price') or '—'} | {prof.get('sector') or '—'} | {net} | {ratio} | {reason} |")
    lines += ["", "## 三、固定剔除与维护规则", "",
              "- 剔除：300/301/688/689/920/北交所、ST/*ST/S/退市风险标的、银行/证券板块、基本面暴雷/大额减持/立案调查风险股。",
              "- 滚动：入池后按交易日计时，满 30 个交易日且期间再无涨停/炸板记录则移出；当日符合价格条件的涨停/炸板票当天新增入池。",
              "- 个股档案：`var/active_stock_pool/profiles/<CODE>.json`，含首次入池日期、历次涨停/炸板日期、涨停原因代理、所属板块、主力资金历史记录（main_net_history）与逐条事件来源。",
              "- 标记权重：【涨停标的（成功涨停）】1.0、【炸板试盘标的（炸板试盘）】0.7；炸板票重点看承接，不直接当强势涨停。",
              "", "## 四、数据缺口", ""]
    for g in p.get("data_gaps") or []:
        lines.append(f"- {g}")
    lines.append(f"- 选股宝涨停原因接口 504 不可用，涨停原因以行业/主线题材/概念归因代理，不臆测原始公告原因。")
    lines += ["", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def tail_signal(profile: Dict[str, Any], quote: Dict[str, Any],
                mainline: Optional[Dict[str, Any]] = None,
                sector_fund: Optional[Dict[str, Any]] = None,
                cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """纯函数：池内个股尾盘五维打分（主线题材/板块资金/主力净额/量价/均线共振）+ 逻辑与风险点。"""
    c = load_config() if cfg is None else cfg
    w = c["tail_score_weights"]
    weight = float(c["tag_weights"].get(profile.get("primary_tag", "成功涨停"), 1.0))
    price = quote.get("price") or profile.get("last_price")
    chg = quote.get("chg_pct")
    amount = quote.get("amount_wan")
    main_net = quote.get("main_net_wan") if quote.get("main_net_wan") is not None else profile.get("main_net_wan")
    net_ratio = (main_net / amount * 100.0) if (main_net is not None and amount) else None
    ml = mainline or {}
    sf = sector_fund or {}
    ml_strength = float(ml.get("best_strength") or 0.0)
    sector_score = float(sf.get("score") or 0.0)
    parts = {
        "mainline_theme": round(min(ml_strength / 100.0, 1.0) * w["mainline_theme"], 2),
        "sector_fund": round(min(sector_score / 100.0, 1.0) * w["sector_fund"], 2),
        "main_net": round(min(max(net_ratio or 0.0, 0.0) / 10.0, 1.0) * w["main_net"], 2)
                    if net_ratio is not None and main_net and main_net > 0 else 0.0,
        "volume_price": 0.0, "ma_resonance": 0.0,
    }
    logic: List[str] = []
    risks: List[str] = []
    if profile.get("primary_tag") == "炸板试盘":
        carry = float(quote.get("close_pos") or 0.0)
        parts["volume_price"] = round(min(carry, 1.0) * w["volume_price"] * 0.7, 2)
        if carry < 0.5 and (net_ratio is None or net_ratio < 2.0):
            risks.append("炸板承接不足（收盘位置<0.5 且主力净额占比<2%），不按强势涨停对待")
        elif carry >= 0.7:
            logic.append(f"炸板后回封承接较好（收盘位置 {carry:.2f}）")
        else:
            risks.append("炸板后承接一般，需复核尾盘量能与回封意愿")
    else:
        vol_ratio = float(quote.get("vol_ratio") or 0.0)
        parts["volume_price"] = round(min(vol_ratio / 2.0, 1.0) * w["volume_price"] * 0.7, 2) if vol_ratio else 0.0
        logic.append("近 30 自然日内有收盘封板记录")
    ma_ok = bool(quote.get("ma_bull"))
    parts["ma_resonance"] = float(w["ma_resonance"]) if ma_ok else 0.0
    if ma_ok:
        logic.append("均线多头共振")
    else:
        risks.append("均线共振未确认")
    if ml_strength >= 70:
        logic.append(f"命中主线题材（{ml.get('best_rating') or '主线'}，强度 {ml_strength:.0f}）")
    elif ml_strength > 0:
        logic.append(f"题材热度 {ml_strength:.0f}（未达核心主线）")
    else:
        risks.append("主线题材归因未确认")
    if net_ratio is not None:
        if net_ratio >= 2.0:
            logic.append(f"主力净额占比 {net_ratio:.2f}%（≥2% 有效流入）")
        else:
            risks.append(f"主力净额占比 {net_ratio:.2f}% 低于 2%，谨防假流入")
    else:
        risks.append("主力净额未覆盖，资金维度记 0")
    if chg is not None and chg > 8.0:
        risks.append(f"当日涨幅 {chg:+.2f}% 偏高，追高与回落风险")
    total = round(sum(parts.values()) * weight, 2)
    return {
        "code": profile["code"], "name": profile["name"],
        "tag": profile["primary_tag"], "tag_weight": weight,
        "price": price, "chg_pct": chg, "sector": profile.get("sector"),
        "main_net_wan": main_net, "net_ratio_pct": round(net_ratio, 2) if net_ratio is not None else None,
        "parts": parts, "total": total,
        "logic": "；".join(logic) or "池内活跃标的，证据不足需复核",
        "risk": "；".join(risks) or "三层互查无阻断",
    }


def _cli() -> None:
    ap = argparse.ArgumentParser(description="30 交易日滚动活股池、个股资金历史与每日资金覆盖核对清单")
    ap.add_argument("action", choices=["update", "status"])
    ap.add_argument("--as-of", default=None, help="交易日 YYYY-MM-DD（默认今天）")
    ap.add_argument("--no-live", action="store_true", help="跳过东财实时涨停/炸板池，仅用本地日线")
    args = ap.parse_args()
    if args.action == "update":
        print(json.dumps(update_pool(args.as_of, fetch_live=not args.no_live), ensure_ascii=False, indent=2))
    else:
        p = load_pool(args.as_of)
        print(json.dumps({k: p.get(k) for k in ("as_of", "generated_at", "active_count",
                                                "success_limit_up_count", "broken_try_count",
                                                "removed_count", "data_gaps")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
