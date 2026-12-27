"""短线主线情报验证智能体（只读情报层，严禁干预 gain4_pick 主选股）。

职责边界（硬约束）：
- 不修改 gain4_pick.py 的打分、量价硬门槛、大盘档位闸门与次日 4% 出票排序；
- 政策 / 新闻只做验证、避雷、复盘，不做隔日正向收益预测，不给个股加分；
- 板块资金、板块共振与公开催化交叉核验后只输出标记 / 预警 / 观察池；
- 所有结论附证据来源，区分「已经落地政策」「传闻」「公开行业催化」「纯资金异动」。

数据来源（均为本地已有通道，不引入新依赖）：
- Tushare `moneyflow`（个股超大单/大单/中单/小单资金流）按益盟 996 板块成分聚合为板块资金；
- `var/factor_cache/raw/*.parquet` 日线面板（板块红盘占比、涨停共振数）；
- 东方财富妙想 `mx_finance_search_news`（全网政策 / 行业新闻检索）；
- `var/stock_news.json`（个股利好/利空报告，仅取利空做避雷清单）；
- `var/stock_profiles/*.json`（收盘档案字段完整性校验）；
- `gain4_pick._market_regime()`（只读复用大盘档位，不修改其阈值）。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
INTEL_DIR = PROJECT_ROOT / "var" / "mainline_intel"
FUND_DIR = INTEL_DIR / "sector_funds"
NEWS_DIR = INTEL_DIR / "news"
KEYWORDS_PATH = INTEL_DIR / "dynamic_keywords.json"
REVIEW_DIR = PROJECT_ROOT / "output"
STOCK_NEWS_PATH = PROJECT_ROOT / "var" / "stock_news.json"
PROFILE_DIR = PROJECT_ROOT / "var" / "stock_profiles"

# 极端弱势为情报层独立阈值（不改 gain4_pick 的 0.434 / 0.724）
EXTREME_WEAK_MAX = 0.10
TOP_RANK_RATIO = 0.20
TOP_RANK_MIN = 20
COUNTER_RED_RATIO = 0.50
CONSECUTIVE_PERIODS = 3

# 收盘档案必查字段（按职责固定）
REQUIRED_PROFILE_FIELDS = [
    "主力净额", "净额占比", "超大单/大单", "主买净额",
    "5日/15日净流入", "连续净流入天数", "摘帽属性",
]

# 宽基 / 风格类板块排除，避免所有股票互相"共振"
_EXCLUDE_BOARD_KW = (
    "中证", "中盘", "小盘", "大盘", "低价", "中价", "高价", "昨日",
    "融资融券", "深股通", "沪股通", "QFII", "机构", "基金", "社保", "保险",
    "送转", "高送转", "ST", "AH股", "B股", "次新", "解禁", "预增", "预减",
    "扭亏", "增持", "回购", "分红", "高股息", "地区", "板块", "指数",
    "上证", "深证", "中证", "沪深", "北证", "H股", "证金", "央企", "国企改革",
    "创业", "科创", "成分股", "50", "180", "300", "500", "1000",
)
_FUND_ONLY_MARKERS = (
    "主力资金净流入", "主力资金净流出", "主力板块资金", "资金流向日报",
    "资金净流出", "资金净流入", "抢筹", "出逃",
)

# 证据类型判定词（确定性规则，不做主观推断）
_POLICY_MARKERS = (
    "发布《", "印发", "正式发布", "施行", "实施细则", "裁量权基准表", "国常会",
    "中央经济工作会议", "证监会公布", "央行公告", "工信部发布", "财政部",
    "优化消费品以旧换新政策", "稳市机制", "长钱入市",
)
_RUMOR_MARKERS = (
    "传闻", "据传", "网传", "消息人士", "或将", "有望", "预期",
    "征求意见", "拟", "计划推出", "研究推出",
)
_OFFICIAL_ACTION_MARKERS = (
    "会谈", "会议", "公布", "公告", "召开", "发布", "开展", "部署",
)


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _norm_board(name: str) -> str:
    s = str(name or "").strip()
    s = re.sub(r"(概念|板块|Ⅱ|Ⅲ|Ⅰ|行业)$", "", s)
    return s


def intel_regime(up_ratio: Optional[float]) -> Dict[str, Any]:
    """在 gain4_pick 大盘档位之上叠加「极端弱势」识别，仅供情报层联动，不改主选股闸门。"""
    # 阈值与 gain4_pick._market_regime 保持一致（weak_max=0.434, strong_min=0.724），
    # 仅追加情报层「极端弱势」判断，不改动主选股闸门。
    thresholds = {"weak_max": 0.434, "strong_min": 0.724, "extreme_weak_max": EXTREME_WEAK_MAX}
    if up_ratio is None:
        return {"regime": "unknown", "regime_label": "无数据", "up_ratio": None,
                "thresholds": thresholds, "linkage": "情报收集，不输出主线清单"}
    if up_ratio <= EXTREME_WEAK_MAX:
        regime, label = "extreme_weak", "极端弱势"
        linkage = "只做情报收集，不推荐任何标的"
    elif up_ratio <= thresholds["weak_max"]:
        regime, label = "weak", "弱势"
        linkage = "优先筛选逆势抱团板块；清单仅作人工观察池，禁止自动推送进主选股出票列表"
    elif up_ratio < thresholds["strong_min"]:
        regime, label = "neutral", "中性"
        linkage = "主线清单只保留有明确政策 / 新闻催化的板块"
    else:
        regime, label = "strong", "强势"
        linkage = "正常输出主线清单，供给复盘参考"
    return {"regime": regime, "regime_label": label, "up_ratio": round(up_ratio, 4),
            "thresholds": thresholds, "linkage": linkage}


def classify_fund_flow(history: List[Dict[str, Any]], rank: int, total: int,
                       red_ratio: float, regime: str) -> Dict[str, Any]:
    """按固定周期规则判定单个板块资金状态（纯函数）。

    history 按时间升序，元素含 net_amount(万元)、rank、red_ratio、elg_lg_net。
    """
    if not history:
        return {"fund_status": "数据缺失", "verdict": "【数据缺失，不判定】",
                "counter_trend": False, "consecutive_days": 0}
    last = history[-1]
    rank_cap = max(TOP_RANK_MIN, int(total * TOP_RANK_RATIO)) if total else TOP_RANK_MIN
    prev = history[-2] if len(history) >= 2 else {}
    tail = history[-CONSECUTIVE_PERIODS:]
    consec = 0
    for item in reversed(history):
        if _num(item.get("net_amount")) > 0:
            consec += 1
        else:
            break
    is_top = rank <= rank_cap
    is_consec = len(tail) >= CONSECUTIVE_PERIODS and all(_num(x.get("net_amount")) > 0 for x in tail)

    # 1) 资金回流 / 兑现风险：由正转负
    if _num(prev.get("net_amount")) > 0 and _num(last.get("net_amount")) < 0:
        return {"fund_status": "资金回流", "verdict": "【资金兑现风险】",
                "counter_trend": False, "consecutive_days": 0,
                "rank": rank, "rank_cap": rank_cap, "red_ratio": round(red_ratio, 4)}
    # 2) 逆势流入：弱势/中性 + 连续净流入 + 板块红盘占比高
    if regime in ("weak", "neutral", "extreme_weak") and is_consec and is_top and red_ratio >= COUNTER_RED_RATIO:
        return {"fund_status": "逆势流入", "verdict": "【逆势抱团候选】",
                "counter_trend": True, "consecutive_days": consec,
                "rank": rank, "rank_cap": rank_cap, "red_ratio": round(red_ratio, 4)}
    # 3) 持续流入：连续 3 周期净流入且排名靠前
    if is_consec and is_top:
        return {"fund_status": "持续流入", "verdict": "【资金持续流入】",
                "counter_trend": False, "consecutive_days": consec,
                "rank": rank, "rank_cap": rank_cap, "red_ratio": round(red_ratio, 4)}
    # 4) 脉冲流入：单周期突然大额且未持续
    if _num(last.get("net_amount")) > 0 and is_top and not is_consec:
        return {"fund_status": "脉冲流入", "verdict": "【游资脉冲，存疑】",
                "counter_trend": False, "consecutive_days": consec,
                "rank": rank, "rank_cap": rank_cap, "red_ratio": round(red_ratio, 4)}
    return {"fund_status": "中性", "verdict": "【无持续资金信号】",
            "counter_trend": False, "consecutive_days": consec,
            "rank": rank, "rank_cap": rank_cap, "red_ratio": round(red_ratio, 4)}


def classify_catalyst(text: str) -> Tuple[str, str]:
    """把公开线索归为「已经落地政策」「传闻」「公开行业催化」「纯资金异动」（确定性规则）。"""
    s = str(text or "")
    if any(k in s for k in _RUMOR_MARKERS) and not any(k in s for k in ("正式发布", "正式印发", "施行", "公布")):
        return "传闻", "命中预期/传闻措辞，未证实落地"
    if any(k in s for k in _POLICY_MARKERS):
        return "已经落地政策", "命中官方发布/施行/会议部署措辞"
    if any(k in s for k in _FUND_ONLY_MARKERS) and not any(k in s for k in _OFFICIAL_ACTION_MARKERS):
        return "纯资金异动", "仅资金流向统计，无政策/产业催化线索"
    if any(k in s for k in _OFFICIAL_ACTION_MARKERS):
        return "公开行业催化", "命中公开会议/公告/产业事件措辞"
    return "纯资金异动", "无明确政策或产业催化措辞"


def classify_mainline(fund_status: str, catalyst_type: str, regime: str,
                      counter_trend: bool = False) -> Dict[str, Any]:
    """主线分级：有效主线必须同时具备持续/逆势资金 + 公开催化线索。"""
    has_fund = fund_status in ("持续流入", "逆势流入")
    has_catalyst = catalyst_type in ("已经落地政策", "公开行业催化")
    if fund_status == "脉冲流入":
        return {"grade": "③一日游脉冲热点", "effective": False,
                "note": "【游资脉冲，存疑】，不推荐进入主选股"}
    if catalyst_type == "纯资金异动":
        return {"grade": "纯资金偷袭", "effective": False,
                "note": "纯资金偷袭，不推荐进入主选股"}
    if not has_fund:
        return {"grade": "③一日游脉冲热点", "effective": False,
                "note": "资金未形成持续流入"}
    if not has_catalyst:
        return {"grade": "纯资金偷袭", "effective": False,
                "note": "纯资金偷袭，不推荐进入主选股"}
    if regime in ("weak", "neutral", "extreme_weak") and counter_trend:
        return {"grade": "②逆势抱团支线", "effective": True,
                "note": "逆势持续流入 + 公开催化，仅作人工观察池"}
    if regime == "neutral" and catalyst_type != "已经落地政策":
        return {"grade": "③一日游脉冲热点", "effective": False,
                "note": "中性档只保留有明确政策/新闻催化的板块"}
    return {"grade": "①市场共识主线", "effective": True,
            "note": "资金持续流入 + 公开催化，供给复盘参考"}


def regime_allows(regime: str, grade: str, catalyst_type: str) -> Tuple[bool, str]:
    """大盘档位联动：返回 (是否纳入主线清单, 用途说明)。"""
    if regime == "extreme_weak":
        return False, "极端弱势：只做情报收集，不推荐任何标的"
    if regime == "weak":
        if grade == "②逆势抱团支线":
            return True, "人工观察池，禁止自动推送进主选股出票列表"
        return False, "弱势档非逆势板块不入主线清单"
    if regime == "neutral":
        if catalyst_type == "已经落地政策" and grade in ("①市场共识主线", "②逆势抱团支线"):
            return True, "中性档仅保留明确政策催化板块"
        return False, "中性档剔除无明确政策催化的板块"
    if grade in ("①市场共识主线", "②逆势抱团支线"):
        return True, "强势档正常输出主线清单，供给复盘参考"
    return False, "未通过主线验证"


def build_dynamic_keywords(news_items: List[Dict[str, Any]],
                           board_names: List[str],
                           as_of: str) -> Dict[str, Any]:
    """从最新新闻 + 板块热度生成动态关键词表，供 mainline.py 替换静态配置。"""
    stop = {"板块", "概念", "指数", "行业", "涨幅", "主力", "资金", "流入", "流出", "A股", "市场"}
    counter: Dict[str, int] = defaultdict(int)
    for item in news_items:
        text = f"{item.get('title', '')} {item.get('summary', '')}"
        for board in board_names:
            key = _norm_board(board)
            if len(key) >= 2 and key in text:
                counter[key] += 1
    keywords = {k: [k] for k, c in sorted(counter.items(), key=lambda x: -x[1]) if c >= 1}
    # 补充新闻高频主题词（从标题中抽取常见 2~6 字主题）
    for item in news_items[:30]:
        for kw in re.findall(r"[\u4e00-\u9fa5]{2,6}", str(item.get("title", ""))):
            if kw in stop or len(kw) < 2:
                continue
            keywords.setdefault(kw, [kw])
    return {
        "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "东方财富妙想 mx_finance_search_news + 益盟板块成分",
        "replace_static": True,
        "keywords": keywords,
        "board_hits": dict(sorted(counter.items(), key=lambda x: -x[1])),
    }


def extract_negatives(news_path: Path = STOCK_NEWS_PATH,
                      recent_days: int = 5) -> List[Dict[str, Any]]:
    """从 stock_news 新闻库汇总个股利空（利好只做复盘展示，不进正向因子）。"""
    data = _read_json(news_path, [])
    if not isinstance(data, list):
        return []
    cutoff = sorted([str(x.get("date", "")) for x in data if isinstance(x, dict)], reverse=True)[:recent_days]
    out: Dict[str, Dict[str, Any]] = {}
    for item in data:
        if not isinstance(item, dict) or item.get("date") not in cutoff:
            continue
        for neg in item.get("negatives") or []:
            code = str(neg.get("code", "")).strip()
            if not re.fullmatch(r"\d{6}", code):
                continue
            rec = {
                "code": code,
                "name": str(neg.get("name", "")),
                "level": str(neg.get("level_label") or f"N{neg.get('level') or '?'}"),
                "summary": str(neg.get("summary", ""))[:160],
                "source": str(neg.get("source", "")),
                "report_date": item.get("date"),
            }
            old = out.get(code)
            if old is None or (rec["report_date"], rec["level"]) >= (old["report_date"], old["level"]):
                out[code] = rec
    return sorted(out.values(), key=lambda x: (x["report_date"], x["code"]), reverse=True)


def verify_profile_fields(codes: List[str],
                          profile_dir: Path = PROFILE_DIR,
                          fund_stats: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """收盘档案字段校验：返回正常 / 缺失标的 + 缺失字段（确定性纯函数）。"""
    fund_stats = fund_stats or {}
    normal: List[str] = []
    missing: List[Dict[str, Any]] = []
    for code in codes:
        prof = _read_json(profile_dir / f"{code}.json", {}) or {}
        funds = prof.get("funds") or {}
        fs = fund_stats.get(code, {})
        present: List[str] = []
        absent: List[str] = []
        checks = {
            "主力净额": funds.get("main_net") if funds.get("main_net") is not None else fs.get("main_net"),
            "净额占比": funds.get("main_net_ratio"),
            "超大单/大单": (fs.get("elg_net"), fs.get("lg_net")),
            "主买净额": funds.get("main_buy_net"),
            "5日/15日净流入": (fs.get("net_5d"), fs.get("net_15d")),
            "连续净流入天数": fs.get("consecutive_days"),
            "摘帽属性": (prof.get("meta") or {}).get("st_remove_tag"),
        }
        for field, val in checks.items():
            if val is None or val == "" or (isinstance(val, tuple) and any(v is None for v in val)):
                absent.append(field)
            else:
                present.append(field)
        if absent:
            missing.append({"code": code, "name": prof.get("name", ""), "missing": absent,
                            "present": present, "has_profile": bool(prof)})
        else:
            normal.append(code)
    return {"total": len(codes), "normal": normal, "missing": missing,
            "required_fields": list(REQUIRED_PROFILE_FIELDS),
            "supplement_hint": "缺失字段需通过 L2 逐笔/主买口径与摘帽标签补采集；"
                               "当前系统仅有 Tushare moneyflow 超大单/大单汇总，不含主买净额与摘帽属性"}


def _board_membership(board_cats: Tuple[str, ...] = ("概念板块", "二级概念", "行业板块")) -> Dict[str, List[str]]:
    from src.data.em_stock_codes import build_concept_membership
    mem = build_concept_membership()
    out: Dict[str, List[str]] = {}
    for cat in board_cats:
        for name, codes in (mem.get(cat) or {}).items():
            if any(k in name for k in _EXCLUDE_BOARD_KW) or len(codes) > 400:
                continue
            out[name] = codes
    return out


def fetch_sector_funds(as_of: str, lookback: int = 20,
                       membership: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    """按益盟板块聚合 Tushare 个股资金流，落盘板块资金文件。"""
    from src.factor.tushare_data import call_api, trade_dates

    board_members = membership or _board_membership()
    dates = trade_dates("20240101", as_of)
    dates = [d for d in dates if d <= as_of][-lookback:]
    if not dates:
        raise RuntimeError(f"无法获取 {as_of} 之前的交易日列表")

    # 板块代码 -> 成分集合（含 6 位代码）
    board_sets = {name: set(codes) for name, codes in board_members.items()}
    by_date: Dict[str, Dict[str, Dict[str, float]]] = {d: defaultdict(lambda: {
        "net_amount": 0.0, "elg_net": 0.0, "lg_net": 0.0, "mf_net_amount": 0.0,
        "up_count": 0, "limit_up_count": 0, "stock_count": 0,
    }) for d in dates}

    fields = ("ts_code,trade_date,buy_sm_amount,sell_sm_amount,buy_md_amount,sell_md_amount,"
              "buy_lg_amount,sell_lg_amount,buy_elg_amount,sell_elg_amount,net_mf_amount")
    for d in dates:
        mf = call_api("moneyflow", {"trade_date": d}, fields, retries=4)
        if mf.empty:
            continue
        mf["code6"] = mf["ts_code"].str.split(".").str[0]
        # 主力净额口径 = 大单 + 超大单净额（万元），与东方财富板块「主力净流入」一致；
        # Tushare net_mf_amount 是另一套净流入口径，单独保留作参考，不与主力口径混用。
        mf["elg_net"] = _num_series(mf["buy_elg_amount"]) - _num_series(mf["sell_elg_amount"])
        mf["lg_net"] = _num_series(mf["buy_lg_amount"]) - _num_series(mf["sell_lg_amount"])
        mf["main_net"] = mf["elg_net"] + mf["lg_net"]
        mf["net_amount"] = mf["main_net"]
        mf["mf_net_amount"] = _num_series(mf["net_mf_amount"])
        parquet = PROJECT_ROOT / "var" / "factor_cache" / "raw" / f"{d}.parquet"
        if parquet.exists():
            import pandas as pd
            px = pd.read_parquet(parquet, columns=["ts_code", "pct_chg"])
            px["code6"] = px["ts_code"].str.split(".").str[0]
            mf = mf.merge(px[["code6", "pct_chg"]], on="code6", how="left")
            mf["up_flag"] = _num_series(mf["pct_chg"]) > 0
            mf["lu_flag"] = _num_series(mf["pct_chg"]) >= 9.8
        else:
            mf["up_flag"] = False
            mf["lu_flag"] = False
        for row in mf.itertuples(index=False):
            c = row.code6
            for bname, cset in board_sets.items():
                if c not in cset:
                    continue
                agg = by_date[d][bname]
                agg["net_amount"] += float(row.main_net)
                agg["elg_net"] += float(row.elg_net)
                agg["lg_net"] += float(row.lg_net)
                agg["mf_net_amount"] += float(row.mf_net_amount)
                agg["stock_count"] += 1
                agg["up_count"] += int(bool(row.up_flag))
                agg["limit_up_count"] += int(bool(row.lu_flag))

    # 汇总成每个板块的时序 + 排名
    result: Dict[str, Any] = {"as_of": as_of, "dates": dates, "source": "Tushare moneyflow × 益盟板块成分",
                              "boards": {}}
    day_rows: List[Dict[str, Any]] = []
    for bname, codes in board_members.items():
        series = []
        for d in dates:
            a = by_date[d].get(bname)
            if not a or a["stock_count"] < 5:
                continue
            series.append({
                "date": d,
                "net_amount": round(a["net_amount"], 2),
                "elg_net": round(a["elg_net"], 2),
                "lg_net": round(a["lg_net"], 2),
                "mf_net_amount": round(a["mf_net_amount"], 2),
                "red_ratio": round(a["up_count"] / a["stock_count"], 4),
                "limit_up_count": a["limit_up_count"],
                "stock_count": a["stock_count"],
            })
        if series:
            result["boards"][bname] = {"members": len(codes), "history": series}
            day_rows.append((bname, series[-1]["net_amount"]))
    # 按当日净流入排名
    day_rows.sort(key=lambda x: -x[1])
    rank_of = {b: i + 1 for i, (b, _) in enumerate(day_rows)}
    for bname in result["boards"]:
        for h in result["boards"][bname]["history"]:
            h["rank"] = rank_of.get(bname, 0)
    result["board_total"] = len(result["boards"])
    _write_json(FUND_DIR / f"{as_of}.json", result)
    return result


def _num_series(s: Any) -> Any:
    import pandas as pd
    return pd.to_numeric(s, errors="coerce").fillna(0.0)


def fetch_news(as_of: str, queries: Optional[List[str]] = None, size: int = 12) -> List[Dict[str, Any]]:
    """通过妙想检索全网政策/行业新闻，按 date 缓存。"""
    from src.data.mx_client import MXClient
    q = queries or [
        f"{as_of[:4]}年{int(as_of[4:6])}月{int(as_of[6:8])}日 A股行业板块政策与产业催化新闻",
        f"{as_of[:4]}年{int(as_of[4:6])}月{int(as_of[6:8])}日 主力资金净流入 行业板块 逆势主线",
    ]
    client = MXClient()
    out: List[Dict[str, Any]] = []
    seen = set()
    for query in q:
        try:
            data = client.call_tool("mx_finance_search_news", query)
        except Exception:
            continue
        for sheet in data.get("data") or []:
            cols = sheet.get("columns") or []
            for item in sheet.get("items") or []:
                row = dict(zip(cols, item))
                title = str(row.get("标题", ""))
                if not title or title in seen:
                    continue
                seen.add(title)
                out.append({
                    "title": title,
                    "summary": str(row.get("摘要", ""))[:3000],
                    "published": str(row.get("发布时间", "")),
                    "source": str(row.get("来源", "")),
                    "url": str(row.get("跳转链接", "")),
                    "authority": str(row.get("权威度", "")),
                })
    out = sorted(out, key=lambda x: x["published"], reverse=True)[:size * 3]
    _write_json(NEWS_DIR / f"{as_of}.json", {"as_of": as_of, "items": out,
                                             "source": "东方财富妙想 mx_finance_search_news"})
    return out


def _authority_rank(value: str) -> int:
    m = re.match(r"L(\d)", str(value or ""))
    return int(m.group(1)) if m else 9


def _match_evidence(board: str, news_items: List[Dict[str, Any]]) -> Tuple[str, str, List[Dict[str, str]]]:
    """匹配板块公开催化线索：仅在板块名上下文窗口内判定证据类型，避免跨段落误归因。"""
    key = _norm_board(board)
    if len(key) < 2:
        return "纯资金异动", "无板块公开催化", []
    hits: List[Dict[str, Any]] = []
    for item in news_items:
        title = str(item.get("title", ""))
        summary = str(item.get("summary", ""))
        text = f"{title} {summary}"
        pos = text.find(key)
        if pos < 0:
            continue
        window = text[max(0, pos - 140):min(len(text), pos + 200)]
        ctype, reason = classify_catalyst(window)
        hits.append({
            "type": ctype, "reason": reason, "title": title,
            "source": item.get("source", ""), "published": item.get("published", ""),
            "url": item.get("url", ""), "authority": item.get("authority", ""),
            "title_hit": key in title,
            "snippet": window,
        })
    if not hits:
        return "纯资金异动", "无公开催化线索", []
    priority = {"已经落地政策": 0, "公开行业催化": 1, "传闻": 2, "纯资金异动": 3}
    hits.sort(key=lambda x: (priority.get(x["type"], 9),
                             0 if x["title_hit"] else 1,
                             _authority_rank(x["authority"])))
    return hits[0]["type"], hits[0]["reason"], hits[:3]


def up_ratio_of(as_of: str) -> Optional[float]:
    """从本地日线缓存读取当日全 A 上涨家数占比（与 gain4_pick 口径一致）。"""
    import pandas as pd
    p = PROJECT_ROOT / "var" / "factor_cache" / "raw" / f"{as_of}.parquet"
    if not p.exists():
        return None
    df = pd.read_parquet(p, columns=["pct_chg"])
    if df.empty:
        return None
    return float((df["pct_chg"] > 0).mean())


def collect_candidates(as_of: str) -> List[str]:
    """归档候选股票代码（若无归档则取输出清单中的代码）。"""
    arc = PROJECT_ROOT / "var" / "pick_archive" / f"{as_of}.json"
    data = _read_json(arc, {}) or {}
    rows = data.get("results") or []
    if rows:
        return [str(r.get("code")) for r in rows if str(r.get("code", "")).isdigit()]
    return []


def profile_fund_stats(codes: List[str], as_of: str, lookback: int = 20) -> Dict[str, Dict[str, Any]]:
    """从 Tushare moneyflow 补算个股 5/15 日净流入与连续净流入天数。"""
    from src.factor.tushare_data import call_api, trade_dates
    dates = [d for d in trade_dates("20240101", as_of) if d <= as_of][-lookback:]
    need = set(codes)
    stats: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: {"net": [], "elg": [], "lg": []})
    fields = "ts_code,trade_date,buy_lg_amount,sell_lg_amount,buy_elg_amount,sell_elg_amount"
    for d in dates:
        df = call_api("moneyflow", {"trade_date": d}, fields, retries=3)
        if df.empty:
            continue
        df["code6"] = df["ts_code"].str.split(".").str[0]
        df = df[df["code6"].isin(need)]
        for row in df.itertuples(index=False):
            elg = float(row.buy_elg_amount or 0) - float(row.sell_elg_amount or 0)
            lg = float(row.buy_lg_amount or 0) - float(row.sell_lg_amount or 0)
            stats[row.code6]["net"].append(elg + lg)
            stats[row.code6]["elg"].append(elg)
            stats[row.code6]["lg"].append(lg)
    out: Dict[str, Dict[str, Any]] = {}
    for code in codes:
        seq = stats.get(code, {}).get("net", [])
        consec = 0
        for v in reversed(seq):
            if v > 0:
                consec += 1
            else:
                break
        out[code] = {
            "main_net": round(seq[-1], 2) if seq else None,
            "elg_net": round(stats[code]["elg"][-1], 2) if seq else None,
            "lg_net": round(stats[code]["lg"][-1], 2) if seq else None,
            "net_5d": round(sum(seq[-5:]), 2) if seq else None,
            "net_15d": round(sum(seq[-15:]), 2) if seq else None,
            "consecutive_days": consec if seq else None,
        }
    return out


def build_intel(as_of: str, with_fetch: bool = True,
                fund_data: Optional[Dict[str, Any]] = None,
                news_items: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """主线汇总：资金判定 × 公开催化 × 主线分级 × 大盘联动 + 避雷 + 档案校验。"""
    ratio = up_ratio_of(as_of)
    reg = intel_regime(ratio)
    funds = fund_data or (fetch_sector_funds(as_of) if with_fetch else
                          _read_json(FUND_DIR / f"{as_of}.json", {}))
    news = news_items if news_items is not None else (
        fetch_news(as_of) if with_fetch else
        (NEWS_DIR / f"{as_of}.json").exists() and _read_json(NEWS_DIR / f"{as_of}.json", {}).get("items", []) or []
    )
    boards = funds.get("boards") or {}
    total = funds.get("board_total") or len(boards)

    mainlines: List[Dict[str, Any]] = []
    pulse: List[Dict[str, Any]] = []
    counter_pool: List[Dict[str, Any]] = []
    for bname, info in boards.items():
        hist = info.get("history") or []
        if not hist:
            continue
        last = hist[-1]
        f = classify_fund_flow(hist, int(last.get("rank", total)), total,
                               float(last.get("red_ratio", 0)), reg["regime"])
        ctype, creason, evidence = _match_evidence(bname, news)
        grade_info = classify_mainline(f["fund_status"], ctype, reg["regime"], f["counter_trend"])
        allowed, usage = regime_allows(reg["regime"], grade_info["grade"], ctype)
        row = {
            "board": bname,
            "catalyst_type": ctype,
            "catalyst_reason": creason,
            "evidence": evidence,
            "fund_status": f["fund_status"],
            "fund_verdict": f["verdict"],
            "fund_detail": f,
            "net_amount": last.get("net_amount"),
            "elg_net": last.get("elg_net"),
            "lg_net": last.get("lg_net"),
            "red_ratio": last.get("red_ratio"),
            "limit_up_count": last.get("limit_up_count"),
            "grade": grade_info["grade"],
            "effective": grade_info["effective"],
            "note": grade_info["note"],
            "allowed": allowed,
            "usage": usage,
        }
        if f["counter_trend"] and grade_info["effective"]:
            counter_pool.append(row)
        if allowed and grade_info["effective"]:
            mainlines.append(row)
        elif not grade_info["effective"] or f["fund_status"] == "脉冲流入":
            pulse.append(row)

    mainlines.sort(key=lambda x: (0 if x["grade"].startswith("①") else 1,
                                  -(x["net_amount"] or 0)))
    counter_pool.sort(key=lambda x: -(x["net_amount"] or 0))
    pulse.sort(key=lambda x: (0 if x["fund_status"] == "资金回流" else
                              1 if x["fund_status"] == "脉冲流入" else 2,
                              -abs(x["net_amount"] or 0)))
    reversals = [x for x in pulse if x["fund_status"] == "资金回流"][:3]
    hotspots = [x for x in pulse if x["fund_status"] != "资金回流"][:8]
    pulse_watch = hotspots + reversals

    # 动态关键词缓存（替换静态关键词表）
    dyn = build_dynamic_keywords(news, list(boards.keys()), as_of)
    _write_json(KEYWORDS_PATH, dyn)

    # 个股避雷 & 收盘档案校验
    negatives = extract_negatives()
    candidates = collect_candidates(as_of)
    fstats = profile_fund_stats(candidates, as_of) if (with_fetch and candidates) else {}
    archive_check = verify_profile_fields(candidates, fund_stats=fstats)

    return {
        "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "regime": reg,
        "mainlines": mainlines,
        "counter_pool": counter_pool,
        "pulse_watch": pulse_watch,
        "negatives": negatives,
        "archive_check": archive_check,
        "news_count": len(news),
        "board_total": total,
        "sources": ["Tushare moneyflow", "益盟板块成分(996)", "东方财富妙想新闻",
                    "var/stock_news.json", "var/factor_cache/raw 日线面板"],
        "disclaimer": "以上为公开数据与规则化情报验证结果，仅作复盘与人工观察，不构成投资建议；"
                      "不自动送入 gain4_pick 主选股，不做隔日收益预测或买卖指令。",
    }


def render_fixed_output(intel: Dict[str, Any], open_prep: Optional[Dict[str, Any]] = None) -> str:
    """按约定固定格式渲染结构化清单 + 简短复盘文字。"""
    reg = intel["regime"]
    lines: List[str] = [f"【大盘档位】：{reg['regime_label']}（全A上涨占比 "
                        + (f"{reg['up_ratio']*100:.2f}%" if reg.get("up_ratio") is not None else "无数据")
                        + f"；联动规则：{reg['linkage']}）", ""]
    if open_prep is not None:
        lines.append("【开盘前置情报（仅开盘任务输出）】：")
        lines.append(f"- 竞价板块热度：{open_prep.get('auction_heat', '竞价数据未接入，沿用前一日复盘档位与新闻缓存')}")
        lines.append(f"- 竞价资金预判：{open_prep.get('auction_fund', '无竞价资金文件，不预判方向')}")
        lines.append(f"- 预加载待验证板块清单：{'、'.join(open_prep.get('watch_boards', [])[:8]) or '暂无'}")
        lines.append("")
    lines.append("【主线清单】：板块｜催化类型｜资金验证结果｜等级")
    if intel["mainlines"]:
        for r in intel["mainlines"]:
            src = f"{r['evidence'][0]['source']}《{r['evidence'][0]['title'][:36]}》" if r['evidence'] else "无公开来源"
            lines.append(f"- {r['board']}｜{r['catalyst_type']}｜{r['fund_verdict']}"
                         f"（净额{r['net_amount']:.0f}万、排名{r['fund_detail'].get('rank')}/{intel['board_total']}、"
                         f"红盘{r['red_ratio']*100:.0f}%）｜{r['grade']}｜证据：{src}")
    else:
        lines.append("- 无有效主线（当前档位下无同时满足持续资金流入 + 公开催化的板块）")
    shown = 0
    for r in intel.get("pulse_watch", []):
        if shown >= 7:
            break
        if r["fund_status"] == "资金回流":
            continue
        tag = "③一日游脉冲热点" if r["grade"].startswith("③") else r["grade"]
        src = f"{r['evidence'][0]['source']}" if r['evidence'] else "无公开来源"
        lines.append(f"- {r['board']}｜{r['catalyst_type']}｜{r['fund_verdict']}"
                     f"（净额{r['net_amount']:.0f}万、排名{r['fund_detail'].get('rank')}/{intel['board_total']}、"
                     f"红盘{r['red_ratio']*100:.0f}%）｜{tag}（{r['note']}）｜证据：{src}")
        shown += 1
    for r in [x for x in intel.get("pulse_watch", []) if x["fund_status"] == "资金回流"][:3]:
        lines.append(f"- [资金兑现风险] {r['board']}｜{r['catalyst_type']}｜{r['fund_verdict']}"
                     f"（净额{r['net_amount']:.0f}万、红盘{r['red_ratio']*100:.0f}%，不入主线清单）")
    lines.append("")
    if reg["regime"] in ("weak", "extreme_weak", "neutral"):
        lines.append("【逆势观察池（弱势才输出）】：板块｜催化")
        if intel["counter_pool"]:
            for r in intel["counter_pool"]:
                ev = r['evidence'][0]['source'] if r['evidence'] else '无公开催化'
                lines.append(f"- {r['board']}｜{r['catalyst_type']}（{r['fund_verdict']}、红盘{r['red_ratio']*100:.0f}%；来源：{ev}）")
        else:
            lines.append("- 无（未出现【逆势持续流入】+ 公开催化的板块）")
        lines.append("")
    lines.append("【个股避雷清单】：代码｜利空简述")
    if intel["negatives"]:
        for n in intel["negatives"][:20]:
            lines.append(f"- {n['code']} {n['name']}｜{n['level']} {n['summary'][:90]}（来源：{n['source']}，{n['report_date']}）")
    else:
        lines.append("- 无（stock_news 近 5 日报告未检出个股利空）")
    lines.append("")
    chk = intel["archive_check"]
    lines.append("【收盘档案校验结果】：正常 / 缺失标的 + 缺失字段")
    lines.append(f"- 正常：{'、'.join(chk['normal']) or '无'}")
    if chk["missing"]:
        for m in chk["missing"]:
            lines.append(f"- 缺失 {m['code']} {m['name']}：{'、'.join(m['missing'])}")
        lines.append(f"- 补采集提示：{chk['supplement_hint']}")
    else:
        lines.append("- 缺失：无")
    lines.append("")
    lines.append("【复盘小结】：")
    lines.append(f"- 当日主线逻辑：核对 {intel['board_total']} 个板块资金 + {intel['news_count']} 条公开新闻，"
                 f"有效主线 {len(intel['mainlines'])} 条、逆势观察 {len(intel['counter_pool'])} 条；"
                 f"主线清单仅用于事后校验主选股出票是否贴合主线，不自动推送出票。")
    lines.append("- 主线验证依据：板块资金来自 Tushare 个股超大单/大单聚合，催化来自妙想新闻检索，"
                 "每条附来源；纯资金偷袭与无持续资金脉冲已单列预警。")
    lines.append("- 风险点：政策常提前定价、新闻多为滞后归因；盘中竞价资金与 L2 主买净额、摘帽属性尚未接入，"
                 "缺失字段须补采集，不做隔日正向收益预测。")
    lines.append(f"- 免责声明：{intel['disclaimer']}")
    return "\n".join(lines)


def write_review(intel: Dict[str, Any], open_prep: Optional[Dict[str, Any]] = None,
                 prefix: str = "短线主线情报复盘",
                 intel_name: Optional[str] = None) -> Path:
    text = render_fixed_output(intel, open_prep)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    path = REVIEW_DIR / f"{prefix}_{intel['as_of']}.md"
    header = (f"# {prefix}（{intel['as_of']}）\n\n"
              f"> 生成时间：{intel['generated_at']}｜角色：短线主线情报验证智能体（只读情报层）\n"
              f"> 数据源：{'、'.join(intel['sources'])}\n\n")
    path.write_text(header + text + "\n", encoding="utf-8")
    _write_json(INTEL_DIR / (intel_name or f"intel_{intel['as_of']}.json"), intel)
    return path


def run_open_prep(as_of: str) -> Dict[str, Any]:
    """08:55 开盘前置情报：读取前一日复盘档位、预加载待验证板块与政策新闻缓存。"""
    prev = _read_json(PROJECT_ROOT / "var" / "market_reviews.json", [])
    prev_date = prev[0].get("date") if isinstance(prev, list) and prev else None
    ratio = up_ratio_of(as_of)
    reg = intel_regime(ratio)
    news = _read_json(NEWS_DIR / f"{as_of}.json", {}).get("items") or []
    dyn = _read_json(KEYWORDS_PATH, {}).get("board_hits", {})
    watch = [k for k, _ in sorted(dyn.items(), key=lambda x: -x[1])[:8]]
    return {
        "mode": "open", "as_of": as_of, "prev_review_date": prev_date,
        "regime": reg, "auction_heat": "集合竞价板块资金文件未接入；沿用前一日主线缓存 "
                        + ("、".join(watch[:5]) if watch else "（无）"),
        "auction_fund": "无集合竞价资金文件，不预判竞价净流入方向",
        "watch_boards": watch, "news_cached": len(news),
        "note": "开盘前置情报仅供盘前人工参考，不自动触发选股修改",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="短线主线情报验证智能体（只读情报层）")
    ap.add_argument("--mode", choices=["open", "close", "full"], default="full")
    ap.add_argument("--as-of", default="20261225", help="交易日 YYYYMMDD")
    ap.add_argument("--cached", action="store_true", help="只读取已缓存资金与新闻，不重新抓取")
    args = ap.parse_args()

    if args.mode == "open":
        prep = run_open_prep(args.as_of)
        intel = build_intel(args.as_of, with_fetch=False)
        text = render_fixed_output(intel, prep)
        print(text)
        write_review(intel, prep, prefix="开盘前置情报",
                     intel_name=f"intel_open_{args.as_of}.json")
        return

    intel = build_intel(args.as_of, with_fetch=not args.cached)
    text = render_fixed_output(intel)
    print(text)
    write_review(intel)


if __name__ == "__main__":
    main()
