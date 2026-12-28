"""涨停股首板/2板热度三选（收盘建档 → 次日 09:30 竞价后选 3 只）。

老板口径（v1.2，规则参数见 config/limitup_heat_rule.json）：
1. 每交易日收盘后（15:30）扫描当日全市场涨停股并逐只建档：
   - 妙想 `mx_stocks_screener` 取收盘涨停股（含收盘价、涨跌幅、成交额、换手率、
     流通市值、量比、主力净额、连续涨停天数、首板、封单额、首次封板时间、
     申万行业、东财行业、概念标签），落盘 `var/limitup_archive/<YYYY-MM-DD>.json`；
   - 对符合次日硬门槛的 4–15 元首板/2板主板股调用 `build_profiles_batch`
     建个股档案（单次上限 20 只，避免撞上游配额）；
   - 建档后幂等刷新当月复盘台账 `var/limitup_archive/monthly_<YYYY-MM>.json`
     与 `output/涨停股月度复盘_<YYYY-MM>.md`，供每月复盘（也可单独运行 monthly 子命令补算）。
2. 下一交易日 09:30 集合竞价后，从昨日涨停股档案中筛选：
   - 硬门槛：连续涨停天数 ∈ {1, 2}（首板或 2 板）、4–15 元、沪深主板、
     非 ST/退、剔除银行/证券/保险/农业食品等冷门板块、流通市值 < 250 亿、
     剔除一字涨停（开盘即封板不可买）；
   - 热度分（0–100，六维可解释、缺项记 0 并标注缺口）：
     板块共振 20 + 封板质量 20 + 资金热度 20 + 竞价热度 25 + 连板高度 10
     + 东方财富热股标签 5；其中板块共振接入 `src/data/hot_mainline.py`
     （移植自 `热点主线.html` 的 100 分主线强度体系），取「同行业涨停家数」
     与「主线强度分」两者较高值，封顶 20，主线快照缺失时自动回退原口径；
   - 按热度分、资金净额占比、代码排序，取前 6 只过 `run_intraday_gate`
     妙想互查终审（fail-closed），最终放行前 3 只；不足 3 只按实际放行数输出，
     不硬凑、不放宽阈值。

边界：只做候选留痕与风险拦截，不给买卖指令；不修改 gain4_pick.py、
不改 14:30 `endday_flow` 核心打分与门槛，与 09:27/14:30 推票纪律并行。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.data.hot_mainline import load_snapshot as load_hot_mainline_snapshot
from src.data.mx_client import MXClient, parse_number
from src.data.screening_filter import is_excluded
from src.data.stock_profile import build_profiles_batch
from src.data.trading_calendar import is_trading_day, prev_trading_day
from src.strategy.intraday_picks import run_intraday_gate
from src.strategy.mx_final_gate import DISCLAIMER, parse_mx_quotes
from src.strategy.one_into_two import BID_OPEN_MAX, BID_OPEN_MIN

ROOT = Path(__file__).resolve().parents[2]
RULE_PATH = ROOT / "config" / "limitup_heat_rule.json"
ARCHIVE_DIR = ROOT / "var" / "limitup_archive"
OUTPUT_DIR = ROOT / "output"
MAINBOARD_RE = re.compile(r"^(600|601|603|605|000|001|002|003)\d{3}$")
HOT_TAG = "东方财富热股"
QUOTE_CLAUSE = "开盘价、最新价、涨跌幅、换手率、流通市值、主力净流入资金"
GATE_MODE = "limitup_bid"
DEFAULT_RULE: Dict[str, Any] = {
    "rule_name": "涨停股首板/2板热度三选",
    "version": "v1.0",
    "archive_scope": {"profile_build_limit": 20},
    "hard_filters": {
        "streak_days": [1, 2], "price_min": 4.0, "price_max": 15.0,
        "exclude_cold_sectors": ["银行", "证券", "保险", "券商", "农业", "种植",
                                 "农牧", "食品", "餐饮", "酒楼"],
        "float_mv_max_yi": 250.0, "exclude_one_word_limit_up": True,
    },
    "heat_weights": {
        "board_resonance": 20, "seal_quality": 20, "fund_heat": 20,
        "auction_heat": 25, "streak_stage": 10, "hot_tag": 5,
    },
    "top_n": 3,
}


def load_rule() -> Dict[str, Any]:
    """读取规则配置；缺少字段时以内置默认口径补齐。"""
    cfg = json.loads(RULE_PATH.read_text(encoding="utf-8")) if RULE_PATH.exists() else {}
    rule = dict(DEFAULT_RULE)
    for key in ("rule_name", "version", "schedule", "data_sources", "archive_scope",
                "hard_filters", "heat_weights", "heat_definition", "top_n",
                "short_fill_policy", "data_gaps", "hot_mainline_integration", "monthly_review"):
        if key in cfg:
            if isinstance(rule.get(key), dict) and isinstance(cfg[key], dict):
                rule[key] = {**rule[key], **cfg[key]}
            else:
                rule[key] = cfg[key]
    return rule


def _date_token(as_of: str) -> str:
    return as_of.replace("-", ".")


def _limit_flag_idx(cols: List[str]) -> Optional[int]:
    for i, c in enumerate(cols):
        bare = re.sub(r"-\d{4}[.\-]\d{2}[.\-]\d{2}$|-\d{2}:\d{2}$", "", str(c)).strip()
        if bare == "涨停":
            return i
    return None


def _col_idx(cols: List[str], *keys: str, date_token: Optional[str] = None,
             exclude: Tuple[str, ...] = ()) -> Optional[int]:
    hits = [i for i, c in enumerate(cols)
            if all(k in str(c) for k in keys) and not any(x in str(c) for x in exclude)]
    if not hits:
        return None
    if date_token:
        exact = [i for i in hits if date_token in str(cols[i])]
        if exact:
            return exact[0]
    dated = [i for i in hits if re.search(r"\d{4}[.\-]\d{2}[.\-]\d{2}", str(cols[i]))]
    if dated:
        return dated[-1]
    return hits[0]


def _limit_threshold(code: str, name: str) -> float:
    name = str(name or "").upper()
    if "ST" in name:
        return 4.8
    if code.startswith(("300", "301", "688", "689")):
        return 19.8
    if code.startswith(("920", "8", "4")):
        return 29.8
    return 9.8


def parse_screener(raw: Dict[str, Any], as_of: str) -> List[Dict[str, Any]]:
    """解析妙想涨停筛选表；同字段优先取 as_of 收盘列，避免混入实时盘中列。"""
    token = _date_token(as_of)
    out: List[Dict[str, Any]] = []
    for sheet in (raw or {}).get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        flag = _limit_flag_idx(cols)
        idx = {
            "code": _col_idx(cols, "代码"),
            "name": _col_idx(cols, "股票简称") or _col_idx(cols, "名称"),
            "price": _col_idx(cols, "收盘价", "元", date_token=token)
                     or _col_idx(cols, "最新价", "元", date_token=token),
            "chg": _col_idx(cols, "涨跌幅", "%", date_token=token),
            "amount": _col_idx(cols, "成交额", "元", date_token=token),
            "turnover": _col_idx(cols, "换手率", "%", date_token=token),
            "mv": _col_idx(cols, "流通市值", "元", date_token=token),
            "vol_ratio": _col_idx(cols, "量比", date_token=token),
            "main": _col_idx(cols, "主力净额", date_token=token),
            "streak": _col_idx(cols, "连续涨停天数", date_token=token),
            "first_board": _col_idx(cols, "首板", date_token=token),
            "seal": _col_idx(cols, "涨停封单额", date_token=token),
            "seal_time": _col_idx(cols, "涨停首次封板时间", date_token=token),
            "sw": _col_idx(cols, "申万行业分类"),
            "em": _col_idx(cols, "东财行业总分类"),
            "concepts": _col_idx(cols, "概念"),
        }
        if idx["code"] is None or idx["price"] is None:
            continue
        max_i = max(i for i in idx.values() if i is not None)
        for item in sheet.get("items") or []:
            if not item or len(item) <= max_i:
                continue

            def cell(key: str) -> Any:
                i = idx.get(key)
                return item[i] if i is not None and i < len(item) else None

            code = str(cell("code") or "").strip().zfill(6)
            name = str(cell("name") or "").strip()
            if not re.match(r"^\d{6}$", code):
                continue
            price = parse_number(cell("price"))
            chg = parse_number(cell("chg"))
            flag_val = str(item[flag]).strip() if flag is not None and flag < len(item) else ""
            if flag_val != "涨停" and (chg is None or chg < _limit_threshold(code, name)):
                continue
            streak = parse_number(cell("streak"))
            if streak is None and str(cell("first_board") or "").strip() == "首板":
                streak = 1
            main_yuan = parse_number(cell("main"))
            amount_yuan = parse_number(cell("amount"))
            mv_yuan = parse_number(cell("mv"))
            seal_yuan = parse_number(cell("seal"))
            concepts = str(cell("concepts") or "")
            out.append({
                "code": code, "name": name,
                "price": round(price, 3) if price is not None else None,
                "chg_pct": round(chg, 2) if chg is not None else None,
                "main_net_wan": round(main_yuan / 1e4, 2) if main_yuan is not None else None,
                "amount_yi": round(amount_yuan / 1e8, 4) if amount_yuan is not None else None,
                "float_mv_yi": round(mv_yuan / 1e8, 2) if mv_yuan is not None else None,
                "turnover_pct": parse_number(cell("turnover")),
                "vol_ratio": parse_number(cell("vol_ratio")),
                "streak_days": int(streak) if streak is not None else None,
                "board_stage": "首板" if streak == 1 else ("2板" if streak == 2
                               else ("高位连板" if streak and streak >= 3 else "未知")),
                "seal_amount_yi": round(seal_yuan / 1e8, 4) if seal_yuan is not None else None,
                "first_seal_time": str(cell("seal_time") or "").strip() or None,
                "sw_industry": str(cell("sw") or "").strip() or None,
                "em_industry": str(cell("em") or "").strip() or None,
                "concepts": concepts,
                "hot_tag": HOT_TAG in concepts,
                "limit_flag": flag_val or "涨停",
            })
    return out


def archive_eligible(row: Dict[str, Any], rule: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """收盘建档阶段判定该股是否进入次日三选硬门槛（用于限定个股建档范围）。"""
    hf = rule["hard_filters"]
    code, name = str(row.get("code") or ""), str(row.get("name") or "")
    industry = f"{row.get('sw_industry') or ''} {row.get('em_industry') or ''}"
    if not MAINBOARD_RE.match(code):
        return False, "非沪深主板"
    if is_excluded(code, name, industry):
        return False, "冷门板块/ST/退市"
    for kw in hf["exclude_cold_sectors"]:
        if kw in name or kw in industry:
            return False, f"禁选行业：{kw}"
    if row.get("streak_days") not in set(hf["streak_days"]):
        return False, "非首板/2板"
    price = row.get("price")
    if price is None or not (hf["price_min"] <= price <= hf["price_max"]):
        return False, "价格不在 4-15 元"
    mv = row.get("float_mv_yi")
    if mv is not None and mv >= hf["float_mv_max_yi"]:
        return False, f"流通市值 {mv:.2f} 亿 >= {hf['float_mv_max_yi']:.0f} 亿"
    return True, None


def _industry_of(row: Dict[str, Any]) -> str:
    sw = str(row.get("sw_industry") or "").strip()
    if sw:
        return sw.split("-")[0].strip()
    em = str(row.get("em_industry") or "").strip()
    return em.split("-")[0].strip() if em else "未分类"


def _seal_time_early(t: Optional[str]) -> bool:
    if not t:
        return False
    m = re.search(r"(\d{1,2}):(\d{2})", str(t))
    if not m:
        return False
    return int(m.group(1)) * 60 + int(m.group(2)) <= 10 * 60 + 30


def heat_breakdown(row: Dict[str, Any], pool: List[Dict[str, Any]],
                   archive: List[Dict[str, Any]], quote: Dict[str, Any],
                   rule: Dict[str, Any],
                   mainline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """纯函数：六维热度分解（总分 0–100），缺项记 0 并留痕。

    mainline 为 `src/data/hot_mainline.py` 产出的个股主线上下文；提供时板块共振
    取「同行业涨停家数」与「热点主线 100 分强度」较高值（封顶该维度权重），
    不提高总分上限，也不修改任何硬门槛。
    """
    w = rule["heat_weights"]
    gaps: List[str] = []
    ind = _industry_of(row)
    ind_count = sum(1 for r in archive if _industry_of(r) == ind)
    if ind == "未分类":
        gaps.append("行业未覆盖，板块共振记 0")
    industry_score = min(ind_count, 5) / 5.0 * w["board_resonance"]
    board_score = industry_score
    ml_strength = 0.0
    ml_source = "未接入主线快照（回退同行业涨停家数口径）"
    if mainline:
        ml_strength = round(float(mainline.get("best_strength") or 0.0), 2)
        ml_score = min(ml_strength, 100.0) / 100.0 * w["board_resonance"]
        board_score = min(float(w["board_resonance"]), max(industry_score, ml_score))
        plates = mainline.get("plates") or []
        ml_source = (f"热点主线强度 {ml_strength:.0f}（{mainline.get('best_rating') or '—'}）"
                     + (f"｜题材：{'、'.join(p['name'] for p in plates[:3])}" if plates else ""))
        if ml_strength <= 0:
            gaps.append("热点主线快照未覆盖所属题材，板块共振回退同行业涨停家数")
        if mainline.get("hot_value"):
            ml_source += f"｜题材热度值 {mainline['hot_value']:.0f}"
        elif mainline.get("hot_rank"):
            ml_source += f"｜题材热度排名 #{mainline['hot_rank']}"

    seal = row.get("seal_amount_yi") or 0.0
    seal_money = 12.0 if seal >= 1.0 else (8.0 if seal >= 0.3 else (4.0 if seal > 0 else 0.0))
    if row.get("seal_amount_yi") is None:
        gaps.append("封单额未覆盖，封板资金分记 0")
    seal_time_bonus = w["seal_quality"] * 0.4 if _seal_time_early(row.get("first_seal_time")) else 0.0
    if not row.get("first_seal_time"):
        gaps.append("首次封板时间未覆盖，早封分记 0")
    seal_score = min(w["seal_quality"], seal_money + seal_time_bonus)

    ratio = row.get("net_ratio_pct")
    ratios = [r.get("net_ratio_pct") or 0.0 for r in pool]
    pos = sum(1 for x in ratios if x < (ratio or 0.0))
    fund_score = pos / max(1, len(ratios) - 1) * w["fund_heat"] if len(ratios) > 1 else 0.0
    if row.get("main_net_wan") is None or row["main_net_wan"] <= 0:
        fund_score = 0.0
        if row.get("main_net_wan") is None:
            gaps.append("主力净额未覆盖，资金热度记 0")

    gap = quote.get("gap_pct")
    if gap is None:
        auction_score = 0.0
        gaps.append("09:30 竞价高开未覆盖，竞价热度记 0")
    elif BID_OPEN_MIN <= gap <= BID_OPEN_MAX:
        auction_score = w["auction_heat"]
    elif 0 <= gap < BID_OPEN_MIN or BID_OPEN_MAX < gap <= 8.0:
        auction_score = w["auction_heat"] * 0.6
    elif gap > 8.0:
        auction_score = w["auction_heat"] * 0.2
    else:
        auction_score = 0.0

    streak_score = w["streak_stage"] if row.get("streak_days") == 2 else w["streak_stage"] * 0.6
    hot_score = w["hot_tag"] if row.get("hot_tag") else 0.0
    if not row.get("hot_tag"):
        gaps.append("未命中「东方财富热股」标签（标签覆盖有限，不臆测）")

    parts = {
        "board_resonance": round(board_score, 2),
        "seal_quality": round(seal_score, 2),
        "fund_heat": round(fund_score, 2),
        "auction_heat": round(auction_score, 2),
        "streak_stage": round(streak_score, 2),
        "hot_tag": round(hot_score, 2),
    }
    return {
        "industry": ind, "industry_limitup_count": ind_count,
        "gap_pct": gap, "net_ratio_pct": ratio,
        "mainline_strength": ml_strength, "mainline_source": ml_source,
        "mainline": mainline or {},
        "components": parts, "total": round(sum(parts.values()), 2),
        "gaps": gaps,
    }


def _archive_query(as_of: str) -> str:
    # 注意：query 文本中不要出现「首板」字样，否则妙想筛选器会把结果裁成仅首板、丢失 2 板与连板
    return (f"{as_of} A股收盘涨停，包含股票代码、股票名称、收盘价、涨跌幅、成交额、"
            "换手率、流通市值、量比、主力净额、连续涨停天数、涨停封单额、"
            "涨停首次封板时间、申万行业分类、东财行业总分类、概念")


def _check_session(kind: str, now: datetime, force: bool) -> Tuple[bool, str]:
    hm = now.hour * 60 + now.minute
    if kind == "archive":
        if hm >= 15 * 60 or force:
            return True, "收盘后"
        return False, "尚未收盘，收盘涨停建档在 15:00 后执行"
    if 9 * 60 + 30 <= hm <= 10 * 60 or force:
        return True, "竞价后"
    return False, "仅在 09:30–10:00 竞价后窗口执行（force 可跳过）"


def build_archive(as_of: Optional[str] = None, client: Optional[MXClient] = None,
                  force: bool = False, save_profiles: bool = True) -> Dict[str, Any]:
    """收盘涨停建档：全市场涨停股清单 + 次日合格池个股档案。"""
    now = datetime.now()
    day = str(as_of or now.strftime("%Y-%m-%d"))
    compact = day.replace("-", "")
    trading = is_trading_day(compact)
    if trading is False:
        return {"status": "not_trading_day", "date": day}
    ok, note = _check_session("archive", now, force)
    if not ok:
        return {"status": "outside_session", "date": day, "note": note}
    mx = client or MXClient()
    if not mx.configured:
        return {"status": "mx_unavailable", "date": day}
    query = _archive_query(day)
    raw = mx.call_tool("mx_stocks_screener", query)
    rows = parse_screener(raw, day)
    if not rows:
        return {"status": "empty", "date": day, "query": query, "note": "妙想未返回涨停股"}
    rule = load_rule()
    eligible = [r for r in rows if archive_eligible(r, rule)[0]]
    limit = int(rule["archive_scope"].get("profile_build_limit") or 20)
    profiles = {"total": 0, "ok": 0, "failed": 0}
    if save_profiles and eligible:
        profiles = build_profiles_batch([r["code"] for r in eligible], limit=limit)
    payload = {
        "rule_name": rule["rule_name"], "version": rule["version"],
        "date": day, "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "session": note, "source": rule["data_sources"]["archive"], "query": query,
        "trading_day_verified": trading is True,
        "limit_up_count": len(rows),
        "first_board_count": sum(1 for r in rows if r.get("streak_days") == 1),
        "two_board_count": sum(1 for r in rows if r.get("streak_days") == 2),
        "next_day_eligible_count": len(eligible),
        "profile_build": profiles,
        "eligible_codes": [r["code"] for r in eligible],
        "rows": rows,
    }
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    path = ARCHIVE_DIR / f"{day}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    result = {
        "status": "ok", "date": day, "archive_path": str(path),
        "limit_up_count": len(rows), "first_board_count": payload["first_board_count"],
        "two_board_count": payload["two_board_count"],
        "next_day_eligible_count": len(eligible),
        "profile_ok": profiles.get("ok", 0), "profile_total": profiles.get("total", 0),
    }
    try:
        monthly = build_monthly_review(day[:7])
        result["monthly_path"] = monthly["monthly_path"]
        result["monthly_report"] = monthly["monthly_report"]
        result["monthly_session_days"] = monthly["session_days"]
    except Exception as exc:  # noqa: BLE001  月度台账刷新失败不阻塞当日建档
        result["monthly_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return result


def _industry_of(row: Dict[str, Any]) -> str:
    """取申万/东财行业的一级或二级名称，用于月度行业分布统计。"""
    for key in ("sw_industry", "em_industry"):
        val = str(row.get(key) or "").strip()
        if val:
            parts = [p.strip() for p in re.split(r"[-—/]", val) if p.strip()]
            return parts[1] if len(parts) > 1 else parts[0]
    return "未分类"


def build_monthly_review(month: Optional[str] = None,
                         archive_dir: Optional[Path] = None,
                         output_dir: Optional[Path] = None) -> Dict[str, Any]:
    """从逐日涨停档案聚合当月复盘台账（只读本地档案，幂等刷新，不额外调用上游）。"""
    now = datetime.now()
    m = str(month or now.strftime("%Y-%m"))
    if not re.fullmatch(r"\d{4}-\d{2}", m):
        raise ValueError(f"月份格式应为 YYYY-MM，收到 {m}")
    adir = Path(archive_dir or ARCHIVE_DIR)
    odir = Path(output_dir or OUTPUT_DIR)
    files = sorted(adir.glob(f"{m}-*.json"))
    daily: List[Dict[str, Any]] = []
    code_stat: Dict[str, Dict[str, Any]] = {}
    ind_counter: Counter = Counter()
    gaps: List[str] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            gaps.append(f"{path.name} 解析失败（{type(exc).__name__}），已跳过")
            continue
        rows = data.get("rows") or []
        d = {
            "date": data.get("date") or path.stem,
            "generated_at": data.get("generated_at"),
            "source": data.get("source"),
            "limit_up_count": int(data.get("limit_up_count") or len(rows)),
            "first_board_count": int(data.get("first_board_count") or 0),
            "two_board_count": int(data.get("two_board_count") or 0),
            "high_board_count": sum(1 for r in rows if (r.get("streak_days") or 0) >= 3),
            "next_day_eligible_count": int(data.get("next_day_eligible_count") or 0),
            "hot_tag_count": sum(1 for r in rows if r.get("hot_tag")),
        }
        daily.append(d)
        for r in rows:
            code = str(r.get("code") or "")
            if not code:
                continue
            stat = code_stat.setdefault(code, {
                "code": code, "name": r.get("name") or "", "times": 0,
                "stages": Counter(), "industry": _industry_of(r),
            })
            stat["times"] += 1
            stat["stages"][r.get("board_stage") or "未知"] += 1
            ind = _industry_of(r)
            ind_counter[ind] += 1
            if ind == "未分类":
                gaps.append(f"{d['date']} {code} 行业未覆盖，行业分布计入未分类")
    if not daily:
        gaps.append(f"{m} 尚无逐日涨停档案，月度台账为空")
    repeat = []
    for stat in code_stat.values():
        repeat.append({
            "code": stat["code"], "name": stat["name"], "times": stat["times"],
            "stages": dict(stat["stages"]), "industry": stat["industry"],
        })
    repeat.sort(key=lambda x: (-x["times"], x["code"]))
    if gaps and len(gaps) > 20:
        gaps = gaps[:20] + [f"其余 {len(gaps) - 20} 条同类缺口已省略"]
    payload = {
        "rule_name": "涨停股月度复盘台账",
        "version": "v1.2",
        "month": m,
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "var/limitup_archive/<YYYY-MM-DD>.json 逐日涨停档案聚合（东方财富妙想 mx_stocks_screener）",
        "session_days": len(daily),
        "total_limit_up": sum(d["limit_up_count"] for d in daily),
        "total_first_board": sum(d["first_board_count"] for d in daily),
        "total_two_board": sum(d["two_board_count"] for d in daily),
        "total_high_board": sum(d["high_board_count"] for d in daily),
        "total_next_day_eligible": sum(d["next_day_eligible_count"] for d in daily),
        "avg_limit_up": round(sum(d["limit_up_count"] for d in daily) / len(daily), 2) if daily else 0.0,
        "top_repeat_codes": repeat[:30],
        "top_industries": [{"industry": k, "times": v} for k, v in ind_counter.most_common(20)],
        "daily": daily,
        "data_gaps": gaps,
        "disclaimer": DISCLAIMER,
    }
    adir.mkdir(parents=True, exist_ok=True)
    odir.mkdir(parents=True, exist_ok=True)
    json_path = adir / f"monthly_{m}.json"
    md_path = odir / f"涨停股月度复盘_{m}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    md_path.write_text(_render_monthly_review(payload), encoding="utf-8")
    return {
        "status": "ok", "month": m, "session_days": len(daily),
        "monthly_path": str(json_path), "monthly_report": str(md_path),
        "total_limit_up": payload["total_limit_up"],
    }


def _render_monthly_review(p: Dict[str, Any]) -> str:
    lines = [
        f"# 涨停股月度复盘（{p['month']}）",
        "",
        f"> **数据源与时点**：{p['source']}；台账刷新 {p['generated_at']}。"
        f"覆盖 {p['session_days']} 个建档交易日，红涨绿跌。仅作复盘留痕，不给买卖指令。",
        "",
        "## 一、月度总览",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 建档交易日 | {p['session_days']} 天 |",
        f"| 累计涨停家次 | {p['total_limit_up']} 家次 |",
        f"| 日均涨停家数 | {p['avg_limit_up']} 家 |",
        f"| 首板 / 2板 / 高位连板(≥3板) | {p['total_first_board']} / {p['total_two_board']} / {p['total_high_board']} 家次 |",
        f"| 次日 4–15 元硬门槛合格累计 | {p['total_next_day_eligible']} 家次 |",
        "",
        "## 二、逐日涨停档案",
        "",
        "| 日期 | 涨停 | 首板 | 2板 | ≥3板 | 次日合格 | 东财热股标签 | 建档时点 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for d in p["daily"]:
        lines.append(
            f"| {d['date']} | {d['limit_up_count']} | {d['first_board_count']} | "
            f"{d['two_board_count']} | {d['high_board_count']} | "
            f"{d['next_day_eligible_count']} | {d['hot_tag_count']} | {d['generated_at'] or '—'} |")
    lines += ["", "## 三、月度高频涨停股（上榜天数 Top 30）", ""]
    top = p["top_repeat_codes"]
    if top:
        lines += ["| 代码 | 名称 | 上榜天数 | 板别分布 | 行业 |", "|---|---|---|---|---|"]
        for r in top:
            stages = "、".join(f"{k} {v}" for k, v in r["stages"].items())
            lines.append(f"| {r['code']} | {r['name']} | {r['times']} | {stages} | {r['industry']} |")
    else:
        lines.append("- 暂无数据")
    lines += ["", "## 四、行业涨停家次分布（Top 20）", ""]
    inds = p["top_industries"]
    if inds:
        lines += ["| 行业 | 涨停家次 |", "|---|---|"]
        for x in inds:
            lines.append(f"| {x['industry']} | {x['times']} |")
    else:
        lines.append("- 暂无数据")
    lines += ["", "## 五、口径与数据缺口", ""]
    lines.append("- 口径：每日涨停股由妙想 `mx_stocks_screener` 全市场查询入档，台账只读聚合 `var/limitup_archive/<YYYY-MM-DD>.json`，不改动原档案；每月 15:30 建档后自动刷新，也可运行 `python -m src.strategy.limitup_heat_pick monthly --month YYYY-MM` 补算。")
    lines.append("- 月度完整性取决于已建档交易日：若本月建档自月中开始，首日之前无档案，不计入统计也不臆测补齐。")
    for g in p["data_gaps"]:
        lines.append(f"- 缺口：{g}")
    lines += ["", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def _load_archive(day: str) -> Optional[Dict[str, Any]]:
    path = ARCHIVE_DIR / f"{day}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def pick_top3(as_of: Optional[str] = None, archive_date: Optional[str] = None,
              top_n: Optional[int] = None, client: Optional[MXClient] = None,
              force: bool = False, save: bool = True) -> Dict[str, Any]:
    """09:30 竞价后：昨日涨停档案 → 首板/2板 + 4–15 元 → 热度排序 → 妙想终审前 3 只。"""
    now = datetime.now()
    day = str(as_of or now.strftime("%Y-%m-%d"))
    compact = day.replace("-", "")
    trading = is_trading_day(compact)
    if trading is False:
        return {"status": "not_trading_day", "date": day}
    ok, note = _check_session("pick", now, force)
    if not ok:
        return {"status": "outside_session", "date": day, "note": note}
    rule = load_rule()
    base = archive_date or _fmt_day(prev_trading_day(compact))
    arch = _load_archive(base)
    if not arch:
        return {"status": "missing_archive", "date": day, "archive_date": base,
                "note": "缺少上一交易日涨停档案，先执行收盘建档"}
    mx = client or MXClient()
    if not mx.configured:
        return {"status": "mx_unavailable", "date": day}
    hf = rule["hard_filters"]
    archive_rows = arch.get("rows") or []
    base_rows: List[Dict[str, Any]] = []
    for row in archive_rows:
        ok_row, _ = archive_eligible(row, rule)
        if ok_row:
            base_rows.append(row)
    if not base_rows:
        return {"status": "empty", "date": day, "archive_date": base,
                "note": "昨日涨停档案中无 4–15 元首板/2板主板候选"}
    codes = "、".join(r["code"] for r in base_rows)
    quotes = parse_mx_quotes(mx.call_tool(
        "mx_comprehensive_finance_data", f"{day} {codes} {QUOTE_CLAUSE}"))
    if not quotes:
        return {"status": "mx_unavailable", "date": day, "archive_date": base,
                "note": "09:30 妙想竞价行情未覆盖，fail-closed，不出票"}
    # 热点主线快照（上一交易日收盘时点，来自 热点主线.html 同源引擎）；缺失则回退纯行业共振
    try:
        ml_snapshot = load_hot_mainline_snapshot(base)
    except Exception:  # noqa: BLE001
        ml_snapshot = None
    ml_map = ((ml_snapshot or {}).get("stock_mainline")) or {}
    if ml_snapshot:
        rule["data_gaps"] = [g for g in (rule.get("data_gaps") or [])
                             if not g.startswith("选股宝涨停池不可用")]
        rule["data_gaps"].extend(ml_snapshot.get("data_gaps") or [])
    eligible: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for row in base_rows:
        code = row["code"]
        q = quotes.get(code)
        if not q:
            excluded.append({"code": code, "name": row["name"], "reason": "09:30 行情未覆盖"})
            continue
        open_px = q.get("open")
        last_px = q.get("last") or q.get("close")
        pct = q.get("pct_chg")
        use_px = last_px or open_px
        if use_px is None or pct is None or pct <= -100:
            excluded.append({"code": code, "name": row["name"], "reason": "09:30 价格/涨跌幅缺失"})
            continue
        if not (hf["price_min"] <= use_px <= hf["price_max"]):
            excluded.append({"code": code, "name": row["name"],
                             "reason": f"09:30 现价 {use_px:.2f} 不在 4-15 元"})
            continue
        pre_close = row.get("price")
        gap_pct = ((open_px - pre_close) / pre_close * 100.0
                   if (open_px and pre_close and pre_close > 0) else pct)
        if hf.get("exclude_one_word_limit_up") and open_px and pre_close:
            limit_px = round(pre_close * 1.1, 2)
            if open_px >= limit_px - 0.01 and pct >= 9.8:
                excluded.append({"code": code, "name": row["name"],
                                 "reason": "开盘一字涨停不可买入"})
                continue
        amount_yi = q.get("amount_wan")
        main_wan = q.get("main_net_wan")
        ratio = (main_wan / (amount_yi * 1e4) * 100.0) if (main_wan is not None and amount_yi) else None
        eligible.append({
            "code": code, "name": q.get("name") or row["name"],
            "price": use_px, "open": open_px, "change": pct,
            "turnover": q.get("turnover"),
            "float_mv_yi": q.get("float_mv_yi") or row.get("float_mv_yi"),
            "main_net_wan": main_wan,
            "net_ratio_pct": round(ratio, 2) if ratio is not None else None,
            "gap_pct": round(gap_pct, 2),
            "streak_days": row.get("streak_days"),
            "board_stage": row.get("board_stage"),
            "seal_amount_yi": row.get("seal_amount_yi"),
            "first_seal_time": row.get("first_seal_time"),
            "sw_industry": row.get("sw_industry"),
            "em_industry": row.get("em_industry"),
            "hot_tag": row.get("hot_tag"),
            "mainline": ml_map.get(code),
        })
    for r in eligible:
        r["heat"] = heat_breakdown(r, eligible, archive_rows,
                                   {"gap_pct": r["gap_pct"]}, rule,
                                   mainline=r.get("mainline"))
    eligible.sort(key=lambda x: (-x["heat"]["total"], -(x["net_ratio_pct"] or 0), x["code"]))
    shortlist = eligible[:6]
    gate = run_intraday_gate(shortlist, compact, GATE_MODE, mx, save_cache=save)
    top_n = max(1, min(int(top_n or rule["top_n"]), 20))
    results = gate["approved"][:top_n]
    result = {
        "rule_name": rule["rule_name"], "version": rule["version"],
        "status": "ok", "date": day, "archive_date": base,
        "checked_at": now.strftime("%Y-%m-%d %H:%M:%S"), "session": note,
        "source": rule["data_sources"]["quote"],
        "hard_filters": hf, "heat_weights": rule["heat_weights"],
        "archive_limit_up_count": len(archive_rows),
        "hard_filter_pass_count": len(base_rows),
        "eligible_count": len(eligible),
        "excluded": excluded,
        "ranked": eligible,
        "final_gate": gate,
        "results": results,
        "target_top_n": top_n,
        "data_gaps": list(rule.get("data_gaps") or []),
        "hot_mainline": {
            "date": (ml_snapshot or {}).get("date"),
            "generated_at": (ml_snapshot or {}).get("generated_at"),
            "source": (ml_snapshot or {}).get("source"),
            "mainline_count": (ml_snapshot or {}).get("mainline_count"),
            "top_plates": [{"name": p["name"], "strength": p["strength"],
                            "rating": p["rating"], "total": p["total"]}
                           for p in sorted((ml_snapshot or {}).get("xu_plates") or [],
                                           key=lambda x: -x["strength"])[:8]],
            "data_gaps": (ml_snapshot or {}).get("data_gaps") or (
                ["热点主线快照缺失，板块共振回退同行业涨停家数口径"] if not ml_snapshot else []),
        },
        "disclaimer": DISCLAIMER,
    }
    if len(results) < top_n:
        result["note"] = (f"按首板/2板、4–15 元、热度排序与妙想终审，放行 {len(results)} 只，"
                          f"不足 {top_n} 只，按纪律不硬凑、不放宽阈值")
    if save:
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        (ARCHIVE_DIR / f"pick_{compact}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUTPUT_DIR / f"涨停股热度三选_{compact}.md").write_text(
            render_report(result), encoding="utf-8")
    return {
        "status": "ok", "date": day, "archive_date": base,
        "eligible_count": len(eligible), "picked": [r["code"] for r in results],
        "gate_status": gate.get("status"), "gate_blocked": len(gate.get("blocked") or []),
        "note": result.get("note"),
    }


def _heat_desc(heat: Dict[str, Any]) -> str:
    c = heat.get("components") or {}
    return (f"板块 {c.get('board_resonance', 0):.1f} + 封板 {c.get('seal_quality', 0):.1f} + "
            f"资金 {c.get('fund_heat', 0):.1f} + 竞价 {c.get('auction_heat', 0):.1f} + "
            f"连板 {c.get('streak_stage', 0):.1f} + 热股 {c.get('hot_tag', 0):.1f}")


def render_report(result: Dict[str, Any]) -> str:
    """生成涨停股热度三选清单（含热度分解、终审证据、数据缺口与免责声明）。"""
    gate = result.get("final_gate") or {}
    lines = [
        f"# 涨停股首板/2板热度三选（{result.get('date')}｜{result.get('version')}）", "",
        f"> 生成 {result.get('checked_at')}｜昨日涨停档案 {result.get('archive_date')}"
        f"（涨停 {result.get('archive_limit_up_count', 0)} 只）｜"
        f"行情与终审来源：{result.get('source')}；{gate.get('source', '')}",
        f"> 硬门槛：连续涨停 1 或 2 板、4–15 元、沪深主板、非 ST/退、剔除银行/证券/保险/农业食品、"
        f"流通市值 < 250 亿、剔除一字涨停；不足 3 只不硬凑，不放宽阈值。",
        f"> 热度权重（总分 100）：板块共振 20 + 封板质量 20 + 资金热度 20 + 竞价热度 25 + "
        f"连板高度 10 + 东方财富热股标签 5；板块共振取「同行业涨停家数」与「热点主线.html 100 分主线强度」较高值（封顶 20）。",
        "",
        f"## 一、放行清单（{len(result.get('results') or [])}/{result.get('target_top_n', 3)} 只）", "",
    ]
    rows = result.get("results") or []
    if rows:
        lines += ["| 代码 | 名称 | 板别 | 现价 | 涨幅 | 竞价高开 | 主力净额 | 热度分 | 六维分解 | 终审提示 |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            heat = r.get("heat") or {}
            notes = "；".join((r.get("gate_notes") or [])[:2]) or "三层互查无阻断"
            lines.append(
                f"| {r['code']} | {r.get('name', '')} | {r.get('board_stage') or '—'} | "
                f"{r.get('price', 0):.2f} 元 | {r.get('change', 0):+.2f}% | "
                f"{r.get('gap_pct', 0):+.2f}% | "
                f"{(f'{r['main_net_wan']/1e4:+.2f} 亿' if r.get('main_net_wan') is not None else '—')} | "
                f"**{heat.get('total', 0):.2f}** | {_heat_desc(heat)} | {notes} |")
    else:
        lines.append("- 无放行标的（fail-closed 或全部拦截，按纪律不硬凑）")
    lines += ["", f"## 二、合格池热度排序（{result.get('eligible_count', 0)} 只）", ""]
    ranked = result.get("ranked") or []
    if ranked:
        lines += ["| 排名 | 代码 | 名称 | 板别 | 行业涨停家数 | 主线强度 | 净额占比 | 热度分 | 终审状态 |",
                  "|---|---|---|---|---|---|---|---|---|"]
        approved = {r["code"] for r in rows}
        blocked = {b["code"] for b in (gate.get("blocked") or [])}
        for i, r in enumerate(ranked, 1):
            heat = r.get("heat") or {}
            status = "放行" if r["code"] in approved else ("拦截" if r["code"] in blocked else "未入短名单")
            ml = (f"{heat.get('mainline_strength', 0):.0f}（{heat.get('mainline', {}).get('best_rating') or '—'}）"
                  if heat.get("mainline") else "—")
            lines.append(
                f"| {i} | {r['code']} | {r.get('name', '')} | {r.get('board_stage') or '—'} | "
                f"{heat.get('industry_limitup_count', 0)} 只 | {ml} | "
                f"{(f'{r['net_ratio_pct']:.2f}%' if r.get('net_ratio_pct') is not None else '—')} | "
                f"{heat.get('total', 0):.2f} | {status} |")
    else:
        lines.append("- 无合格候选")
    lines += ["", "## 三、终审拦截与剔除", ""]
    blocked = gate.get("blocked") or []
    if blocked:
        lines += ["| 代码 | 名称 | 拦截依据 |", "|---|---|---|"]
        for b in blocked:
            lines.append(f"| {b['code']} | {b.get('name', '')} | {'；'.join(b.get('reasons') or [])} |")
    else:
        lines.append("- 无拦截项")
    for x in (result.get("excluded") or [])[:15]:
        lines.append(f"- 剔除 {x['code']} {x.get('name', '')}：{x.get('reason')}")
    ml = result.get("hot_mainline") or {}
    lines += ["", f"## 四、热点主线参照（{ml.get('date') or '无快照'} 收盘时点）", ""]
    if ml.get("date"):
        lines.append(f"- 来源：{ml.get('source', {}).get('limitup', '—')} + "
                     f"{ml.get('source', {}).get('boards', '—')} + "
                     f"{ml.get('source', {}).get('themes', '—')}；生成 {ml.get('generated_at')}；"
                     f"评分≥70 的主线板块 {ml.get('mainline_count', 0)} 个；看板 `热点主线.html`（`/hot-mainline`）。")
        top = ml.get("top_plates") or []
        if top:
            lines += ["", "| 板块 | 主线强度 | 评级 | N日涨停家数 |", "|---|---|---|---|"]
            for p in top:
                lines.append(f"| {p['name']} | {p['strength']} | {p['rating']} | {p['total']} |")
        for g in ml.get("data_gaps") or []:
            lines.append(f"- 缺口：{g}")
    else:
        lines.append("- 无热点主线快照，板块共振已回退同行业涨停家数口径。")
    lines += ["", "## 五、数据缺口与纪律", ""]
    for gap in result.get("data_gaps") or []:
        lines.append(f"- {gap}")
    if result.get("note"):
        lines.append(f"- {result['note']}")
    lines.append(f"- 终审统计：{gate.get('note', '')}")
    lines.append("- 只做候选留痕与风险拦截，不给买卖指令、不做隔日正向收益预测；所有数字附来源与时点。")
    lines += ["", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def _fmt_day(compact: Optional[str]) -> str:
    s = str(compact or "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


def main() -> None:
    ap = argparse.ArgumentParser(description="涨停股首板/2板热度三选（15:30 收盘建档 / 次日 09:30 三选 / 月度复盘）")
    ap.add_argument("action", choices=["archive", "pick", "monthly"])
    ap.add_argument("--as-of", default=None, help="交易日 YYYY-MM-DD（默认今天）")
    ap.add_argument("--archive-date", default=None, help="pick 时指定涨停档案日期 YYYY-MM-DD")
    ap.add_argument("--month", default=None, help="monthly 时指定月份 YYYY-MM（默认本月）")
    ap.add_argument("--top-n", type=int, default=None)
    ap.add_argument("--force", action="store_true", help="跳过时段校验（用于测试/补跑）")
    ap.add_argument("--no-profiles", action="store_true", help="建档时跳过个股档案批量构建")
    args = ap.parse_args()
    if args.action == "archive":
        res = build_archive(args.as_of, force=args.force, save_profiles=not args.no_profiles)
    elif args.action == "monthly":
        res = build_monthly_review(args.month)
    else:
        res = pick_top3(args.as_of, args.archive_date, args.top_n, force=args.force)
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
