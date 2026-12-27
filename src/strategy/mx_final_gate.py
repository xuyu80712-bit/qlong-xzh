"""妙想互查·推荐前最后一道关口（只读终审层，不改 gain4_pick.py 选股核心）。

定位：所有「推荐出口」在给出次日 4% 候选前，必须先经东方财富妙想互查；
只有沪深主板、行情身份一致、近 7 日无阻断级公告/新闻风险、本地利空库无命中的标的才放行。
板别白名单：仅沪市 600/601/603/605 与深市 000/001/002/003；排除创业板 300/301、
科创板 688/689 与北交所 4/8/920。任何未核实、数据冲突、妙想不可用，一律
fail-closed（拦截，不推荐）。

三层互查：
1. 行情/身份互查：mx_comprehensive_finance_data 批量核对收盘价、涨跌幅、换手率、
   流通市值、名称与主力净流入，与 Tushare 面板交叉验证（容差见常量）。
2. 公告/新闻风险互查：mx_finance_search_notice + mx_finance_search_news 批量查近
   7 日公告与个股新闻，严格按标的归属 + 时间窗 + 否定上下文过滤后命中风险词典；
   区分「阻断级」与「提示级」，提示级只展示不拦截。
3. 本地利空库交叉：var/stock_news.json 近 7 日 negatives 命中即拦截。

硬约束：不修改 gain4_pick.py 的打分、量价硬门槛、大盘档位闸门与原有排序；
本模块只在其输出之后做「剔除拦截项」的后置动作，放行项保持原相对顺序。
所有结论附证据来源与时点，只做风险拦截，不做隔日正向收益预测、不给买卖指令。
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.data.mx_client import MXClient, parse_number

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = PROJECT_ROOT / "output"
GATE_DIR = PROJECT_ROOT / "var" / "mx_final_gate"
STOCK_NEWS_PATH = PROJECT_ROOT / "var" / "stock_news.json"

# 板别硬约束（用户明确不要科创板、创业板、北交所；仅限沪深主板）
MAIN_BOARD_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")
CHINEXT_PREFIXES = ("300", "301")
STAR_PREFIXES = ("688", "689")
BSE_PREFIXES = ("4", "8", "920")
EXCLUDED_BOARD_PREFIXES = CHINEXT_PREFIXES + STAR_PREFIXES + BSE_PREFIXES

# 行情互查容差
PRICE_ABS_TOL = 0.02
PRICE_PCT_TOL = 0.005
PCT_CHG_TOL = 0.5          # 百分点
TURNOVER_TOL = 0.5         # 百分点
FLOAT_MV_REL_TOL = 0.05
MAIN_OUTFLOW_NOTE_WAN = -2000.0

# 风险时间窗（天）：as_of-7 ~ as_of+3（次日凌晨/盘后披露的公告在推荐时刻可见）
LOOKBACK_DAYS = 7
LOOKAHEAD_DAYS = 3

# 公告阻断级关键词（命中即拦截）
NOTICE_HARD_RISK = (
    "股票交易异常波动公告", "严重异常波动", "股票交易异常波动", "异常波动公告",
    "风险提示公告", "澄清公告", "核查公告", "停牌核查", "停牌公告",
    "立案调查", "被立案", "行政处罚", "退市风险警示", "终止上市", "强制退市",
    "问询函", "监管函", "关注函", "纪律处分", "公开谴责",
    "减持计划", "股东减持", "业绩预亏", "业绩预告修正", "重大诉讼",
    "重大仲裁", "司法冻结", "股份被冻结", "留置",
)
# 新闻阻断级关键词（比公告更严，避免板块/集锦类噪音误杀）
NEWS_HARD_RISK = (
    "立案调查", "被立案", "行政处罚", "退市风险警示", "终止上市", "强制退市",
    "停牌核查", "减持计划", "股东减持", "业绩预亏", "业绩预告修正",
    "司法冻结", "股份被冻结", "留置", "风险提示公告", "澄清公告",
    "问询函", "监管函", "纪律处分",
)
# 提示级关键词（只展示，不拦截）
SOFT_RISK = (
    "融资净偿还", "大宗交易", "限售解禁", "向特定对象发行", "更换签字会计师",
    "主力净流出", "机构龙虎榜净卖出",
)
# 否定上下文：风险词出现在这些词之后视为「否认/不存在」，不计命中
NEGATION_MARKERS = ("不存在", "未发现", "不涉及", "不属于", "未收到", "没有", "无应披露",
                    "不得参与", "未受到", "无立案", "无重大", "不构成")
# 集锦/汇总类文章标题（不对单一标的归属做硬判定）
DIGEST_MARKERS = ("盘后公告集锦", "周末", "雷来了", "一览", "汇总", "早报", "晚报", "集锦", "46股利空")

_CODE_RE = re.compile(r"\((\d{6})\.(?:SH|SZ|BJ)\)")
_DATE_RE = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})")
_FIND_RE = re.compile(r"\((\d{6})\.?(?:SH|SZ|BJ)?\)")

DISCLAIMER = (
    "以上互查结果基于公开数据与东方财富妙想交叉核验，仅供参考，不构成投资建议。"
    "互查为风险拦截而非收益保证，次日 4% 仅统计上约三成胜率。市场有风险，投资需谨慎。"
)


# ------------------------------------------------------------------ 纯函数：解析与判定
def board_of(code: str) -> str:
    """按 6 位代码前缀判定上市板别。"""
    s = str(code or "").strip()
    c = s.split(".")[0]
    if not (len(c) == 6 and c.isdigit()):
        return "未知板别"
    if c.startswith(CHINEXT_PREFIXES):
        return "创业板"
    if c.startswith(STAR_PREFIXES):
        return "科创板"
    if c.startswith(BSE_PREFIXES):
        return "北交所"
    if c.startswith(MAIN_BOARD_PREFIXES):
        return "沪深主板"
    return "非主板"


def check_board(code: str) -> Optional[str]:
    """非沪深主板一律阻断，返回阻断理由；主板返回 None。"""
    board = board_of(code)
    if board == "沪深主板":
        return None
    return (f"板别不符：{board}（{code}），仅放行沪深主板 "
            f"（600/601/603/605/000/001/002/003），不做创业板（300/301）、"
            "科创板（688/689）、北交所（4/8/920）")


def _safe_num(value: Any) -> Optional[float]:
    """兼容妙想数值与带单位字符串（元/%/亿元/万元）。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s in ("--", "None", "nan"):
        return None
    if s.endswith("%"):
        v = parse_number(s[:-1])
        return v
    return parse_number(s)


def _code_from_label(label: str) -> Tuple[Optional[str], Optional[str]]:
    """从 '梅雁吉祥(600868.SH)' 提取 (6位代码, 名称)。"""
    m = _CODE_RE.search(str(label or ""))
    if not m:
        return None, None
    name = str(label)[:m.start()].strip()
    return m.group(1), name or None


def _indicator_key(name: str) -> Optional[str]:
    s = str(name or "").strip()
    mapping = {
        "收盘价": "close", "收盘": "close",
        "开盘价": "open", "今开": "open",
        "昨收": "pre_close", "前收盘价": "pre_close",
        "最新价": "last", "现价": "last",
        "涨跌幅": "pct_chg", "涨跌幅(%)": "pct_chg",
        "换手率": "turnover", "换手率(%)": "turnover",
        "流通市值": "float_mv_yi",
        "(区间)主力净流入资金": "main_net_wan", "主力净流入资金": "main_net_wan",
        "主力净额": "main_net_wan",
        "大单净流入资金": "lg_net_wan", "超大单净流入资金": "elg_net_wan",
        "小单净流入资金": "sm_net_wan", "5日主力净流入资金": "main_net_5d_wan",
        "最高价": "high", "最低价": "low", "成交额": "amount_wan",
    }
    return mapping.get(s)


def parse_mx_quotes(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """解析 mx_comprehensive_finance_data 批量/单只两种 sheet 结构 → {6位代码: 指标字典}。"""
    out: Dict[str, Dict[str, Any]] = {}
    for sheet in (payload or {}).get("data", []) or []:
        columns = sheet.get("columns", []) or []
        items = sheet.get("items", []) or []
        if not columns or not items:
            continue
        # 结构 A（批量）：columns[0] 为指标名，items 每行为 [股票名(代码), 值, ...]
        first_key = _indicator_key(columns[0])
        if first_key:
            for item in items:
                if not item or len(item) < 2:
                    continue
                code, name = _code_from_label(item[0])
                if not code:
                    continue
                val = _safe_num(item[1])
                if val is None:
                    continue
                rec = out.setdefault(code, {"code": code, "name": name})
                if name and not rec.get("name"):
                    rec["name"] = name
                rec[first_key] = val
            continue
        # 结构 C（批量横向行情表）：columns[0] 为日期，后续列为股票名(代码)，
        # items 每行为 [指标名, 值1, 值2, ...]
        col_codes = [_code_from_label(c) for c in columns[1:]]
        if _DATE_RE.search(str(columns[0])) and any(c for c, _ in col_codes):
            for item in items:
                if not item or len(item) < 2:
                    continue
                key = _indicator_key(item[0])
                if not key:
                    continue
                for idx, (code, name) in enumerate(col_codes, start=1):
                    if not code or idx >= len(item):
                        continue
                    val = _safe_num(item[idx])
                    if val is None:
                        continue
                    rec = out.setdefault(code, {"code": code, "name": name})
                    if name and not rec.get("name"):
                        rec["name"] = name
                    rec[key] = val
            continue
        # 结构 B（单只，横向日期列）：columns[0] 为本只股票名(代码)，items 为 [指标, 值...]
        code, name = _code_from_label(columns[0])
        if not code:
            continue
        rec = out.setdefault(code, {"code": code, "name": name})
        if name and not rec.get("name"):
            rec["name"] = name
        for item in items:
            if not item or len(item) < 2:
                continue
            key = _indicator_key(item[0])
            if key:
                val = _safe_num(item[1])
                if val is not None:
                    rec[key] = val
    # 单位归一：parse_number 把「亿」解析为 1e8、「万」解析为 1e4
    # 流通市值统一为亿元，主力净流入统一为万元
    for rec in out.values():
        mv = rec.get("float_mv_yi")
        if mv is not None and mv > 10000:
            rec["float_mv_yi"] = mv / 1e8
        for key in ("main_net_wan", "lg_net_wan", "elg_net_wan", "sm_net_wan",
                    "main_net_5d_wan", "amount_wan"):
            val = rec.get(key)
            if val is not None and abs(val) > 1e5:
                rec[key] = val / 1e4
    return out


def check_quote_consistency(row: Dict[str, Any], mx: Optional[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """行情/身份互查：返回 (阻断理由列表, 提示说明列表)。"""
    blocks: List[str] = []
    notes: List[str] = []
    if not mx:
        return ["妙想行情未覆盖，无法互查（最后一道关口不推荐未核实标的）"], notes
    local_name = str(row.get("name") or "").strip()
    mx_name = str(mx.get("name") or "").strip()
    if local_name and mx_name and local_name.replace(" ", "") != mx_name.replace(" ", ""):
        blocks.append(f"股票名称不一致：本地{local_name}／妙想{mx_name}")

    local_close = float(row.get("close") or 0)
    mx_close = mx.get("close")
    if mx_close is None:
        blocks.append("妙想收盘价缺失，无法完成价格互查")
    elif abs(mx_close - local_close) > max(PRICE_ABS_TOL, local_close * PRICE_PCT_TOL):
        blocks.append(f"收盘价冲突：本地{local_close:.2f}／妙想{mx_close:.2f}")

    local_pct = float(row.get("pct_chg") or 0)
    mx_pct = mx.get("pct_chg")
    if mx_pct is None:
        blocks.append("妙想涨跌幅缺失，无法验证涨停口径")
    elif abs(mx_pct - local_pct) > PCT_CHG_TOL:
        blocks.append(f"涨跌幅冲突：本地{local_pct:+.2f}%／妙想{mx_pct:+.2f}%（妙想不认涨停）")
    elif row.get("limit_kind") == "10%板" and mx_pct is not None and mx_pct < 9.9:
        blocks.append(f"涨停口径冲突：本地判 10% 板，妙想涨跌幅仅 {mx_pct:+.2f}%")

    local_turn = float(row.get("turnover") or 0)
    mx_turn = mx.get("turnover")
    if mx_turn is not None and abs(mx_turn - local_turn) > TURNOVER_TOL:
        blocks.append(f"换手率冲突：本地{local_turn:.2f}%／妙想{mx_turn:.2f}%")

    local_mv = float(row.get("float_mv_yi") or 0)
    mx_mv = mx.get("float_mv_yi")
    if mx_mv is not None and local_mv > 0 and abs(mx_mv - local_mv) / local_mv > FLOAT_MV_REL_TOL:
        blocks.append(f"流通市值冲突：本地{local_mv:.1f}亿／妙想{mx_mv:.1f}亿")

    main_net = mx.get("main_net_wan")
    if main_net is not None:
        if main_net < MAIN_OUTFLOW_NOTE_WAN:
            notes.append(f"妙想主力净流出 {abs(main_net)/1e4:.2f} 亿元，需留意承接")
        else:
            notes.append(f"妙想主力净流入 {main_net/1e4:+.2f} 亿元")
    return blocks, notes


def _parse_published(value: Any) -> Optional[datetime]:
    s = str(value or "").strip()
    m = _DATE_RE.match(s)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _in_window(published: Optional[datetime], as_of: str) -> bool:
    if published is None:
        return True  # 无时间戳时不因时间过滤而漏掉风险，宁严勿纵
    try:
        base = datetime.strptime(as_of, "%Y%m%d")
    except ValueError:
        return True
    return (base - timedelta(days=LOOKBACK_DAYS)) <= published <= (base + timedelta(days=LOOKAHEAD_DAYS))


def _sentences(text: Any) -> List[str]:
    return [s.strip() for s in re.split(r"[。；;\n]", str(text or "")) if s.strip()]


def _belongs_to(item: List[Any], name: str, code: str, strict: bool = False) -> bool:
    """严格判定公告/新闻归属，避免把集锦、标签堆砌或邻段风险误挂到候选股。"""
    title = str(item[0] or "") if len(item) > 0 else ""
    summary = str(item[1] or "") if len(item) > 1 else ""
    item_code = str(item[5] or "") if len(item) > 5 else ""
    if not name:
        return False
    # 公告：标题以「公司简称:」开头最可靠；代码字段直接命中亦可
    if not strict:
        if item_code and code in item_code:
            return True
        if any(k in title for k in DIGEST_MARKERS):
            return False
        return title.startswith(name + ":") or title.startswith(name + "：")
    # 新闻：排除集锦与索赔律师营销文
    if any(k in title for k in DIGEST_MARKERS) or "索赔" in title or "亏损股民" in title:
        return False
    main_title = re.split(r"[|_]", title, maxsplit=1)[0]
    if name in main_title[:40] or code in main_title[:40]:
        return True
    head = summary[:200]
    return ((name in head or code in head)
            and any(k in head for k in NEWS_HARD_RISK))


def _hit_keywords(text: str, keywords: Iterable[str], negation_filter: bool = True) -> List[str]:
    """按句判定风险词；句子含否认/合规声明措辞时整句不计命中，防套话误杀。"""
    hits: List[str] = []
    for sent in _sentences(text):
        if negation_filter and any(neg in sent for neg in NEGATION_MARKERS):
            continue
        for kw in keywords:
            if kw in sent and kw not in hits:
                hits.append(kw)
    return hits


def parse_risk_items(
    payload: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    as_of: str,
    source: str,
    kind: str,
) -> List[Dict[str, Any]]:
    """从妙想公告/新闻 payload 中抽取属于候选股、落在时间窗内的风险证据。"""
    hard_words = NOTICE_HARD_RISK if kind == "notice" else NEWS_HARD_RISK
    out: List[Dict[str, Any]] = []
    seen: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_name = {str(r.get("name") or ""): str(r.get("code") or "") for r in candidates}
    for sheet in (payload or {}).get("data", []) or []:
        for item in sheet.get("items", []) or []:
            if not isinstance(item, list) or len(item) < 3:
                continue
            title = str(item[0] or "")
            summary = str(item[1] or "") if len(item) > 1 else ""
            published = str(item[2] or "")
            pub_dt = _parse_published(published)
            if not _in_window(pub_dt, as_of):
                continue
            url = str(item[4] or "") if len(item) > 4 else ""
            for name, code in by_name.items():
                if not name or not _belongs_to(item, name, code, strict=(kind == "news")):
                    continue
                if kind == "notice":
                    # 公告：只按标题判定性质，摘要中的合规声明/套话不作为阻断依据
                    hits = _hit_keywords(title, hard_words, negation_filter=True)
                    soft = _hit_keywords(title, SOFT_RISK, negation_filter=True)
                else:
                    # 新闻：风险词必须与标的同句，避免邻段/标签误归因
                    hits = []
                    for sent in _sentences(title + " " + summary):
                        if name not in sent and code not in sent:
                            continue
                        for kw in _hit_keywords(sent, hard_words, negation_filter=True):
                            if kw not in hits:
                                hits.append(kw)
                    soft = _hit_keywords(title + " " + summary[:400], SOFT_RISK, negation_filter=True)
                level = "BLOCK" if hits else ("NOTE" if soft else "INFO")
                key = (code, title)
                rec = {"code": code, "name": name, "source": source, "kind": kind,
                       "title": title, "published": published, "url": url,
                       "hard_hits": hits, "soft_hits": soft, "level": level}
                prev = seen.get(key)
                if prev is None or (level == "BLOCK" and prev["level"] != "BLOCK"):
                    seen[key] = rec
    return list(seen.values())


def check_local_negatives(candidates: List[Dict[str, Any]], as_of: str,
                          news_path: Path = STOCK_NEWS_PATH) -> List[Dict[str, Any]]:
    """读取 stock_news.json 近 7 日个股利空，返回命中候选的清单。"""
    try:
        data = json.loads(news_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    try:
        base = datetime.strptime(as_of, "%Y%m%d")
    except ValueError:
        base = None
    codes = {str(r.get("code")): str(r.get("name") or "") for r in candidates}
    names = {v: k for k, v in codes.items()}
    out: List[Dict[str, Any]] = []
    for day in data:
        d = str(day.get("date") or "")
        if base:
            dt = _parse_published(d)
            if dt and not (base - timedelta(days=LOOKBACK_DAYS)) <= dt <= base + timedelta(days=LOOKAHEAD_DAYS):
                continue
        for neg in (day.get("negatives") or []):
            if not isinstance(neg, dict):
                continue
            text = json.dumps(neg, ensure_ascii=False)
            hit_code = next((c for c in codes if c in text), None)
            if not hit_code:
                hit_code = next((c for n, c in names.items() if n and n in text), None)
            if hit_code:
                out.append({
                    "code": hit_code, "name": codes[hit_code],
                    "source": "stock_news", "date": d,
                    "level": "BLOCK", "detail": (neg.get("标题") or neg.get("title")
                                                 or neg.get("summary") or str(neg))[:220],
                })
    return out


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _chunks(seq: List[Any], size: int) -> Iterable[List[Any]]:
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _format_date(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d


# ------------------------------------------------------------------ 主入口
def run_final_gate(
    pick_result: Dict[str, Any],
    as_of: Optional[str] = None,
    client: Optional[MXClient] = None,
    with_mx: bool = True,
    save_cache: bool = True,
) -> Dict[str, Any]:
    """对 pick_gain4_stocks() 结果执行妙想互查终审，返回带 final_gate 的结果。

    fail-closed：妙想不可用或任一互查失败时，approved 为空，不给出推荐。
    """
    as_of = str(as_of or pick_result.get("as_of") or "")
    candidates = list(pick_result.get("results") or [])
    result = dict(pick_result)
    result["pre_gate_total"] = len(candidates)
    result["pre_gate_results"] = candidates

    gate: Dict[str, Any] = {
        "gate_name": "妙想互查·最后一道关口",
        "as_of": as_of,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "东方财富妙想（mx_comprehensive_finance_data / mx_finance_search_notice / mx_finance_search_news）",
        "board_policy": ("仅沪深主板（600/601/603/605/000/001/002/003），"
                         "排除创业板（300/301）、科创板（688/689）、北交所（4/8/920）"),
        "mx_calls": 0,
        "approved": [], "blocked": [],
        "status": "passed", "note": "", "disclaimer": DISCLAIMER,
    }
    if not with_mx:
        # 研究/回测对照同样不得放行非主板（板别约束优先于研究开关）
        approved_only = [r for r in candidates if not check_board(r["code"])]
        board_blocked = [{"code": r["code"], "name": r["name"],
                          "reasons": [check_board(r["code"])], "evidence": []}
                         for r in candidates if check_board(r["code"])]
        gate.update({"status": "disabled", "approved": approved_only,
                     "blocked": board_blocked,
                     "note": "仅供研究/回测对照，推荐出口禁止关闭互查；板别白名单仍生效"})
        result.update({"results": approved_only, "pick_total": len(approved_only),
                       "final_gate": gate})
        return result

    if not candidates:
        gate["note"] = "无候选标的，无需互查"
        result["final_gate"] = gate
        return result

    mx_client = client or MXClient()
    if not mx_client.configured:
        gate.update({"status": "mx_unavailable",
                     "note": "妙想 API Key 未配置，按最后一道关口纪律 fail-closed：暂不推荐任何标的",
                     "blocked": [{"code": r["code"], "name": r["name"],
                                  "reasons": ["妙想互查不可用，未核实不推荐"], "evidence": []}
                                 for r in candidates]})
        result.update({"results": [], "pick_total": 0, "final_gate": gate})
        return result

    date_str = _format_date(as_of)
    quotes: Dict[str, Dict[str, Any]] = {}
    risk_evidence: List[Dict[str, Any]] = []
    try:
        for batch in _chunks(candidates, 16):
            codes = "、".join(r["code"] for r in batch)
            q = f"{date_str} {codes} 收盘价、涨跌幅、换手率、流通市值、主力净流入资金"
            quotes.update(parse_mx_quotes(mx_client.call_tool("mx_comprehensive_finance_data", q)))
            gate["mx_calls"] += 1
        # 公告逐只查询：妙想单次最多返回 50 条，多只合并会被截断导致异动公告漏报（假阴性）
        for row in candidates:
            q_notice = f"{row['code']} {row['name']} 最新公告 风险提示"
            risk_evidence.extend(parse_risk_items(
                mx_client.call_tool("mx_finance_search_notice", q_notice, extra={"size": 50}),
                [row], as_of, "东方财富公告", "notice"))
            gate["mx_calls"] += 1
        for batch in _chunks(candidates, 4):
            names = " ".join(f"{r['code']} {r['name']}" for r in batch)
            q_news = f"{names} 最新新闻 风险提示 减持 立案"
            risk_evidence.extend(parse_risk_items(
                mx_client.call_tool("mx_finance_search_news", q_news, extra={"size": 50}),
                batch, as_of, "东方财富资讯", "news"))
            gate["mx_calls"] += 1
    except Exception as exc:  # 妙想异常一律 fail-closed
        gate.update({"status": "mx_unavailable",
                     "note": f"妙想互查异常（{str(exc)[:160]}），按最后一道关口纪律 fail-closed：暂不推荐任何标的",
                     "blocked": [{"code": r["code"], "name": r["name"],
                                  "reasons": ["妙想互查调用失败，未核实不推荐"], "evidence": []}
                                 for r in candidates]})
        result.update({"results": [], "pick_total": 0, "final_gate": gate})
        return result

    local_neg = check_local_negatives(candidates, as_of)
    risk_by_code: Dict[str, List[Dict[str, Any]]] = {}
    for ev in risk_evidence:
        risk_by_code.setdefault(ev["code"], []).append(ev)
    neg_by_code: Dict[str, List[Dict[str, Any]]] = {}
    for ev in local_neg:
        neg_by_code.setdefault(ev["code"], []).append(ev)

    approved: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    for row in candidates:
        code = row["code"]
        reasons, notes = check_quote_consistency(row, quotes.get(code))
        board_reason = check_board(code)
        if board_reason:
            reasons.insert(0, board_reason)
        evidences: List[Dict[str, Any]] = []
        for ev in risk_by_code.get(code, []):
            if ev["level"] == "BLOCK":
                reasons.append(f"{ev['source']}《{ev['title'][:44]}》命中风险词：{'、'.join(ev['hard_hits'][:3])}（{ev['published'][:10]}）")
                evidences.append(ev)
            elif ev["soft_hits"]:
                notes.append(f"{ev['source']}《{ev['title'][:36]}》提示：{'、'.join(ev['soft_hits'][:2])}")
        for ev in neg_by_code.get(code, []):
            reasons.append(f"stock_news {ev['date']} 利空：{ev['detail'][:80]}")
            evidences.append(ev)
        item = dict(row)
        item["gate_notes"] = notes
        if reasons:
            blocked.append({"code": code, "name": row["name"], "reasons": reasons, "evidence": evidences})
        else:
            approved.append(item)

    block_ev_count = sum(1 for ev in risk_evidence if ev.get("level") == "BLOCK")
    gate.update({
        "status": "passed" if approved else "blocked_all",
        "approved": approved, "blocked": blocked,
        "quote_checked": len(quotes), "risk_evidence_count": len(risk_evidence),
        "blocking_evidence_count": block_ev_count,
        "board_rejected": sum(1 for b in blocked if b["reasons"] and b["reasons"][0].startswith("板别不符")),
        "note": (f"板别白名单仅沪深主板；妙想互查 {gate['mx_calls']} 次：行情核对 {len(quotes)}/{len(candidates)} 只，"
                 f"归属公告/资讯 {len(risk_evidence)} 条（阻断级 {block_ev_count} 条），"
                 f"放行 {len(approved)} 只、拦截 {len(blocked)} 只；"
                 "只做风险拦截与证据留痕，不改 gain4_pick 原排序与打分"),
    })
    result.update({"results": approved, "pick_total": len(approved), "final_gate": gate})
    if save_cache:
        GATE_DIR.mkdir(parents=True, exist_ok=True)
        (GATE_DIR / f"gate_{as_of}.json").write_text(
            json.dumps(gate, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return result


def render_review(result: Dict[str, Any]) -> str:
    """生成固定格式终审清单。"""
    gate = result.get("final_gate") or {}
    as_of = gate.get("as_of") or result.get("as_of") or ""
    lines = [
        f"# 次日 4% 候选·妙想互查终审清单（{_format_date(as_of)}）", "",
        f"- 终审时间：{gate.get('checked_at', '')}｜角色：最后一道关口（只读终审层）",
        f"- 互查来源：{gate.get('source', '')}",
        f"- 核心规则未改动：{result.get('rule_name', '次日4%候选')}；"
        f"硬门槛前 {result.get('pre_gate_total', 0)} 只 → 终审放行 **{len(gate.get('approved') or [])} 只**、"
        f"拦截 **{len(gate.get('blocked') or [])} 只**；大盘档位："
        f"{(result.get('market_regime') or {}).get('regime_label', '未知')}",
        f"- 板别白名单：{gate.get('board_policy', '仅沪深主板，排除创业板（300/301）、科创板（688/689）、北交所（4/8/920）')}",
        f"- 结论：{gate.get('note', '')}", "",
        "## 一、放行清单（妙想互查无阻断问题，保持原排序）", "",
        "| 排名 | 代码 | 名称 | 收盘 | 涨幅 | 换手% | 市值(亿) | 封板评级 | 妙想提示 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(gate.get("approved") or [], 1):
        notes = "；".join(r.get("gate_notes") or []) or "无"
        lines.append(f"| {i} | {r['code']} | {r['name']} | {r['close']} | {r['pct_chg']:+.2f}% | "
                     f"{r['turnover']} | {r['float_mv_yi']} | {r.get('seal_grade', '')} | {notes} |")
    lines += ["", "## 二、拦截清单（不推荐，附证据来源）", ""]
    if gate.get("blocked"):
        for b in gate["blocked"]:
            lines.append(f"- **{b['code']} {b['name']}**")
            for reason in b["reasons"]:
                lines.append(f"  - 拦截依据：{reason}")
            for ev in b.get("evidence") or []:
                url = ev.get("url") or ""
                lines.append(f"  - 证据：{ev.get('source', '')}｜{ev.get('published') or ev.get('date', '')}｜"
                             f"《{ev.get('title') or ev.get('detail', '')[:90]}》"
                             + (f"｜{url}" if url else ""))
    else:
        lines.append("- 无")
    lines += ["", "## 三、纪律说明", "",
              "- 板别硬排除：仅沪深主板（600/601/603/605/000/001/002/003），创业板（300/301）、"
              "科创板（688/689）与北交所（4/8/920）一律拦截，不因其他条件满足而放行。",
              "- 本关口只做风险拦截与证据留痕：不修改选股打分、量价硬门槛、大盘档位闸门与原排序，"
              "不给买卖指令，不做隔日正向收益预测。",
              "- 妙想不可用、行情不一致、名称不符、近 7 日公告/新闻命中阻断级风险或本地利空库命中时，"
              "一律拦截，绝不「先推荐再补查」。",
              "- 提示级信息（融资净偿还、大宗交易、定增等）仅展示，不单独作为拦截依据。", "",
              "## 四、免责声明", "",
              "> " + DISCLAIMER, ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="妙想互查·推荐前最后一道关口")
    ap.add_argument("--as-of", default=None, help="交易日 YYYYMMDD，默认最新")
    ap.add_argument("--top-n", type=int, default=30, help="互查候选数，默认 30（覆盖完整可买进清单）")
    ap.add_argument("--no-mx", action="store_true", help="仅研究对照，关闭互查（推荐出口禁止）")
    args = ap.parse_args()
    from src.strategy.gain4_pick import pick_gain4_stocks
    raw = pick_gain4_stocks(as_of=args.as_of, top_n=args.top_n)
    res = run_final_gate(raw, as_of=args.as_of, with_mx=not args.no_mx)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"次日4%互查终审_{res['as_of']}.md"
    path.write_text(render_review(res), encoding="utf-8")
    gate = res["final_gate"]
    print(path)
    print(f"互查前 {res['pre_gate_total']}｜放行 {len(gate.get('approved') or [])}｜"
          f"拦截 {len(gate.get('blocked') or [])}｜妙想调用 {gate.get('mx_calls')} 次｜状态 {gate.get('status')}")
    for b in gate.get("blocked") or []:
        print(f"  [拦截] {b['code']} {b['name']}: {b['reasons'][0]}")


if __name__ == "__main__":
    main()
