"""尾盘资金主线 + N 字结构选股（13:30–14:57，14:30 集中出票，次日溢价，单日上限 3 只）。

规则来源：老板给定的七步尾盘选股法。实现原则：
- 前置总池过滤（价格 4~15 元、流通市值 <250 亿、仅沪深主板、剔除 ST/*ST/S、银行/证券/农业食品），
  摘帽标的优先加分（无稳定摘帽属性源时只用公告证据，缺失如实标注）；
- 候选范围硬限制：每日尾盘只允许在「30 日滚动活股池」当日核对清单
  （output/活股池资金覆盖核对清单_<YYYYMMDD>.md / var/active_stock_pool/checklist_<YYYYMMDD>.json）
  中标记【保留参与尾盘选股】的标的内筛选，池外及清单后置标的一律不选；清单缺失或保留为空时 fail-closed 不出票；
  板块龙一/龙二在盘面动态权衡中给予更高权重；核心打分、门槛与档位保持不变，只替换候选来源；
- 第一步板块主力资金判定优先级最高：主力净额、净额占板块成交比、连续净流入天数、排名；
  非主线板块直接过滤，除非个股主力资金单独极强 + 独立催化；
- 第二步个股资金（L2 兼容：有超大单/大单读 L2，否则用大单近似替代），剔除假流入与尾盘诱多；
- 第三步 N 字结构（MA5>MA20、拐头向上、回调 8%~25% / 3~15 日、回升 3%~10%、涨幅 2%~5% 最优，>8% 排除）；
- 第四步 KDJ/MACD 只做可选协同加分，不硬卡死；第五步量能回升放量/回调缩量/不异常爆量；
- 第六步风控与出场记账（持有 3~5 交易日、-5% 止损、+5% 减半仓 + 移动止盈），出票后回填个股档案；
- 第七步输出最多 3 只，不足少出，每日复盘记录成功溢价与资金好看但走坏的标的，每周更新资金阈值。

所有推荐出口仍须过 intraday_picks.run_intraday_gate（妙想互查最后一道关口，fail-closed），
严禁修改 gain4_pick.py 核心打分/门槛/档位/排序。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.data.mx_client import MXClient
from src.strategy.mx_final_gate import (
    DISCLAIMER,
    OUTPUT_DIR,
    STOCK_NEWS_PATH,
    _chunks,
    _format_date,
    check_board,
    check_local_negatives,
    parse_mx_quotes,
    parse_risk_items,
)
from src.strategy.intraday_picks import (
    ENDDAY_MODE,
    MODE_LABELS,
    PICK_ARCHIVE_DIR,
    _safe_float,
    run_intraday_gate,
)
from src.strategy import endday_judgement as ej

PROJECT_ROOT = OUTPUT_DIR.parent
ARCHIVE_DIR = PROJECT_ROOT / "var" / "endday_flow"
PANEL_DIR = PROJECT_ROOT / "var" / "factor_cache" / "raw"
SECTOR_FUND_DIR = PROJECT_ROOT / "var" / "mainline_intel" / "sector_funds"
BASIC_PATH = PROJECT_ROOT / "var" / "factor_cache" / "stock_basic.parquet"
QUOTE_CLAUSE = ("最新价、最高价、最低价、涨跌幅、换手率、流通市值、成交额、"
                "主力净流入资金、大单净流入资金、超大单净流入资金、小单净流入资金")

# 前置总池过滤
PRICE_MIN, PRICE_MAX = 4.0, 15.0
MAX_FLOAT_MV_YI = 250.0
EXCLUDED_NAME_KEYWORDS = ("ST", "退", "S")  # S = 未股改，仅匹配开头或独立标记
EXCLUDED_SECTOR_KEYWORDS = (
    "银行", "证券", "券商", "农业", "食品", "农牧", "养殖", "种植", "渔业",
    "林业", "饲料", "白酒", "饮料", "调味", "乳品", "肉制品", "农产品", "农林牧渔",
)
_BROAD_BOARD_KW = (
    "中证", "中盘", "小盘", "大盘", "低价", "中价", "高价", "昨日", "融资融券",
    "深股通", "沪股通", "QFII", "机构", "基金", "社保", "送转", "高送转", "ST",
    "AH股", "B股", "次新", "解禁", "预增", "预减", "扭亏", "增持", "回购", "分红",
    "高股息", "地区", "板块", "指数", "上证", "深证", "沪深", "北证", "H股",
    "证金", "央企", "国企改革", "创业", "科创", "成分股", "50", "180", "300",
    "500", "1000", "保险",
)

# 第一步：板块主力资金阈值（每周复盘可调，改阈值只改本模块常量，不改主选股）
SECTOR_TOP_RANK = 20
SECTOR_MIN_CONSEC = 2
SECTOR_MIN_NET_RATIO = 0.005          # 板块主力净额 / 板块成交额 >= 0.5%

# 第二步：个股资金阈值
MIN_MAIN_NET_RATIO = 0.02             # 个股主力净额 / 成交额 >= 2%，低于视为假流入
STRONG_STOCK_RATIO = 0.06             # 非主线板块豁免：个股单独极强净额占比
SMALL_OUTFLOW_LIMIT = 0.60            # 小单净流出 > 主力净额 60% 视为小单持续出逃

# 第三步：N 字结构阈值
CHG_BEST_MIN, CHG_BEST_MAX = 2.0, 5.0
CHG_CAUTION_MAX = 7.0
CHG_HARD_MAX = 8.0
PULLBACK_MIN, PULLBACK_MAX = 0.08, 0.25
PULLBACK_DAYS_MIN, PULLBACK_DAYS_MAX = 3, 15
REBOUND_MIN, REBOUND_MAX = 0.03, 0.10
MA_SUPPORT_TOL = 0.02                 # 有效跌破容差 2%

# 第五步：量能阈值
VOL_SPIKE_MAX = 3.0                   # 当日量 / 近 20 日均量上限
VOL_REBOUND_MIN = 1.05                # 回升段均量 / 回调段均量

# 第六步：风控与出场
HOLD_DAYS = 5
STOP_LOSS_PCT = -5.0
TAKE_PROFIT_1_PCT = 5.0
TRAILING_DRAWDOWN_PCT = 3.0

CANDIDATE_POOL = 18                   # 终审前候选数，终审后不硬凑、最多取 3 只
MAX_PICKS = 3
RISK_KEYWORDS = ("异动", "风险提示", "澄清", "立案", "减持", "停牌核查", "退市风险", "问询", "立案调查")
CATALYST_KEYWORDS = ("中标", "订单", "政策", "扩产", "涨价", "业绩预增", "合同", "获批", "落地", "合作")


def _num(v: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if v is None:
            return default
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _normalize_wan(v: Any) -> Optional[float]:
    """把妙想带单位资金字符串（亿元/万元）归一为万元；parse_mx_quotes 已做初次归一。"""
    x = _num(v)
    if x is None:
        return None
    return x / 1e4 if abs(x) > 1e5 else x


def _is_st_or_s(code: str, name: str) -> bool:
    up = str(name or "").strip().upper().replace(" ", "")
    return ("ST" in up or "退" in up or up.startswith("S")
            or any(k in up for k in ("*ST", "Ｓ")))


def check_pre_pool(code: str, name: str = "", sector: str = "",
                   price: Optional[float] = None,
                   float_mv_yi: Optional[float] = None) -> Tuple[bool, List[str]]:
    """前置总池过滤，返回 (是否合格, 剔除理由)。"""
    reasons: List[str] = []
    code = str(code or "").strip()
    board = check_board(code)
    if board:
        reasons.append(board)
    if _is_st_or_s(code, name):
        reasons.append("ST/*ST/S/退市标的剔除")
    if price is not None and not (PRICE_MIN <= price <= PRICE_MAX):
        reasons.append(f"价格 {price:.2f} 不在 {PRICE_MIN}~{PRICE_MAX} 元")
    if float_mv_yi is not None and float_mv_yi >= MAX_FLOAT_MV_YI:
        reasons.append(f"流通市值 {float_mv_yi:.1f} 亿 >= {MAX_FLOAT_MV_YI} 亿")
    text = f"{name or ''} {sector or ''}"
    for kw in EXCLUDED_SECTOR_KEYWORDS:
        if kw in text:
            reasons.append(f"剔除板块/行业：{kw}")
            break
    return (not reasons), reasons


def _parse_sector_table(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """解析 mx_stocks_screener 板块表 → [{code,name,main_net_wan,amount_wan,pct_chg,type}]。"""
    from src.strategy.mx_final_gate import _safe_num

    out: List[Dict[str, Any]] = []
    for sheet in (payload or {}).get("data", []) or []:
        cols = [str(c) for c in (sheet.get("columns") or [])]
        items = sheet.get("items") or []
        if not cols or not items:
            continue
        idx = {kw: next((i for i, c in enumerate(cols) if kw in c), None)
               for kw in ("板块代码", "板块名称", "主力净额", "主力净流入", "成交量", "成交额", "涨跌幅", "板块类型")}
        if idx["板块名称"] is None or idx["主力净额"] is None:
            continue
        for item in items:
            if not item or len(item) <= max(i for i in idx.values() if i is not None):
                continue

            def cell(key: str) -> Any:
                i = idx.get(key)
                return item[i] if i is not None and i < len(item) else None

            code = str(cell("板块代码") or "")
            name = str(cell("板块名称") or "").strip()
            net = _safe_num(cell("主力净额") if cell("主力净额") is not None else cell("主力净流入"))
            amount = _safe_num(cell("成交额") if cell("成交额") is not None else cell("成交量"))
            if not name or net is None:
                continue
            net_wan = net / 1e4 if abs(net) > 1e5 else net
            # 妙想板块表「成交量」列非成交额口径，只作存证，不用于净额占比分母
            out.append({
                "code": code, "name": name,
                "main_net_wan": round(net_wan, 2),
                "volume_field": amount,
                "amount_wan": None,
                "pct_chg": _safe_num(cell("涨跌幅")),
                "type": str(cell("板块类型") or ""),
            })
    return out


def load_sector_funds_cache(as_of: str) -> Optional[Dict[str, Any]]:
    """读取最近一期板块资金缓存（Tushare moneyflow × 益盟板块成分，含 20 日历史）。"""
    path = SECTOR_FUND_DIR / f"{as_of}.json"
    if path.exists():
        d = _read_json(path)
        if isinstance(d, dict) and d.get("boards"):
            return d
    files = sorted(SECTOR_FUND_DIR.glob("*.json"), reverse=True)
    for p in files:
        if p.stem <= str(as_of):
            d = _read_json(p)
            if isinstance(d, dict) and d.get("boards"):
                return d
    return None


def score_sector(main_net_wan: float, net_ratio: Optional[float],
                 consecutive_days: int, rank: int, total: int) -> Dict[str, Any]:
    """板块主力资金得分（0~100）：排名 40 + 净额占成交比 30 + 连续净流入 30。"""
    rank_score = max(0.0, 40.0 * (1.0 - (rank - 1) / max(1, total)))
    ratio_score = min(30.0, max(0.0, (net_ratio or 0.0) / 0.02 * 30.0))
    consec_score = min(30.0, max(0, consecutive_days) * 10.0)
    return {
        "score": round(rank_score + ratio_score + consec_score, 2),
        "rank_score": round(rank_score, 2),
        "ratio_score": round(ratio_score, 2),
        "consec_score": round(consec_score, 2),
        "rank": rank, "total": total,
        "main_net_wan": round(main_net_wan, 2),
        "net_ratio": round(net_ratio, 4) if net_ratio is not None else None,
        "consecutive_days": consecutive_days,
    }


def select_mainline_sectors(
    live_sectors: List[Dict[str, Any]],
    cached: Optional[Dict[str, Any]] = None,
    top_rank: int = SECTOR_TOP_RANK,
    min_consec: int = SECTOR_MIN_CONSEC,
    min_net_ratio: float = SECTOR_MIN_NET_RATIO,
    amount_by_board: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """第一步：用主力净额、净额占板块成交比、连续净流入天数判定主线板块。

    live_sectors 为当日妙想板块主力净额表；cached 为 Tushare 益盟板块资金历史（用于连续天数与分母）。
    两者口径不同，按板块名归并；缺失的分母与连续天数如实标注，不臆造。
    """
    cache_boards = (cached or {}).get("boards") or {}
    amount_by_board = amount_by_board or {}
    merged: Dict[str, Dict[str, Any]] = {}
    for row in live_sectors:
        name = str(row.get("name") or "").strip()
        if not name or any(k in name for k in _BROAD_BOARD_KW):
            continue
        merged[name] = {
            "name": name, "code": row.get("code", ""), "type": row.get("type", ""),
            "main_net_wan": _num(row.get("main_net_wan")),
            "amount_wan": _num(row.get("amount_wan")),
            "live": True,
            "history": (cache_boards.get(name) or {}).get("history") or [],
        }
    # 缓存板块补充（当日妙想未覆盖时按 T-1 口径，标注非实时）
    for name, info in cache_boards.items():
        if name in merged or any(k in name for k in _BROAD_BOARD_KW):
            continue
        hist = info.get("history") or []
        if not hist:
            continue
        merged[name] = {
            "name": name, "code": "", "type": "益盟板块",
            "main_net_wan": _num(hist[-1].get("net_amount")),
            "amount_wan": None, "live": False, "history": hist,
        }
    rows = [r for r in merged.values() if r["main_net_wan"] is not None]
    rows.sort(key=lambda x: -x["main_net_wan"])
    total = len(rows)
    mainlines: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for rank, row in enumerate(rows, start=1):
        net = float(row["main_net_wan"])
        hist = row["history"]
        # 连续净流入天数：盘中当日 + 历史尾部连续正净额天数
        consec_hist = 0
        for item in reversed(hist):
            if _num(item.get("net_amount"), 0) > 0:
                consec_hist += 1
            else:
                break
        consec = consec_hist + (1 if net > 0 else 0)
        # 兑现排除：历史最近一日为正、当日转负
        prev_net = _num(hist[-1].get("net_amount")) if hist else None
        outflow = prev_net is not None and prev_net > 0 and net < 0
        denom = amount_by_board.get(row["name"]) or row["amount_wan"]
        net_ratio = net / denom if denom and denom > 0 else None
        sc = score_sector(net, net_ratio, consec, rank, total)
        sc.update({
            "name": row["name"], "code": row["code"], "type": row["type"],
            "live": row["live"], "basis": "妙想实时板块主力净额" if row["live"] else "T-1 益盟/Tushare 聚合资金",
            "denom_basis": "板块成分日线成交额" if amount_by_board.get(row["name"]) else (
                "妙想板块成交额" if row["amount_wan"] else "成交额未覆盖"),
            "prev_net_wan": round(prev_net, 2) if prev_net is not None else None,
            "outflow_reversal": outflow,
        })
        ok = (net > 0 and rank <= top_rank and not outflow
              and (consec >= min_consec or (net_ratio is not None and net_ratio >= min_net_ratio)))
        if ok:
            mainlines.append(sc)
        else:
            sc["reject_reason"] = (
                "资金兑现（前日净流入、当日转负）" if outflow else
                "主力净额<=0" if net <= 0 else
                f"排名 {rank} 超出前 {top_rank}" if rank > top_rank else
                "连续净流入与净额占比均不足")
            excluded.append(sc)
    return {"mainlines": mainlines, "excluded": excluded, "board_total": total,
            "thresholds": {"top_rank": top_rank, "min_consec": min_consec,
                           "min_net_ratio": min_net_ratio},
            "live_count": sum(1 for r in rows if r["live"])}


def build_code_to_boards() -> Dict[str, List[str]]:
    """益盟 996 板块成分 → {6位代码: [板块名]}。"""
    from src.data.em_stock_codes import build_concept_membership
    mem = build_concept_membership()
    mapping: Dict[str, List[str]] = {}
    for cat in ("行业板块", "二级行业", "概念板块", "二级概念"):
        for name, codes in (mem.get(cat) or {}).items():
            if any(k in name for k in _BROAD_BOARD_KW) or len(codes) > 400:
                continue
            for c in codes:
                mapping.setdefault(str(c), []).append(name)
    return mapping


def _sector_amount_by_board(codes_by_board: Dict[str, List[str]]) -> Dict[str, float]:
    """用最近一日日线面板估算板块成交额（万元）：Tushare amount 单位千元，/10 得万元。"""
    files = sorted(PANEL_DIR.glob("*.parquet"), reverse=True)
    if not files:
        return {}
    try:
        import pandas as pd
        df = pd.read_parquet(files[0], columns=["ts_code", "amount"])
    except (OSError, ValueError, KeyError):
        return {}
    df["code6"] = df["ts_code"].astype(str).str.split(".").str[0]
    df["amount_wan"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0) / 10.0
    by_code = dict(zip(df["code6"], df["amount_wan"]))
    return {b: sum(by_code.get(c, 0.0) for c in cs) for b, cs in codes_by_board.items()}


def _industry_by_code() -> Dict[str, str]:
    try:
        import pandas as pd
        df = pd.read_parquet(BASIC_PATH, columns=["ts_code", "industry"])
        df["code6"] = df["ts_code"].astype(str).str.split(".").str[0]
        return dict(zip(df["code6"], df["industry"].fillna("")))
    except (OSError, ValueError, KeyError):
        return {}


def _load_history(code: str, end_date: str, days: int = 60) -> Tuple[List[float], List[float], List[float], List[float]]:
    """读取截至前一交易日的本地日线（收盘、最高、最低、成交量），不足返回空。"""
    files = sorted(PANEL_DIR.glob("*.parquet"), reverse=True)
    closes: List[float] = []
    highs: List[float] = []
    lows: List[float] = []
    vols: List[float] = []
    for p in files:
        if len(closes) >= days:
            break
        if p.stem >= str(end_date):
            continue
        try:
            import pandas as pd
            df = pd.read_parquet(p)
        except (OSError, ValueError):
            continue
        hit = df[df["ts_code"].astype(str).str.startswith(str(code) + ".")]
        if hit.empty:
            continue
        row = hit.iloc[0]
        c, h, l, v = (_num(row.get(k)) for k in ("close", "high", "low", "vol"))
        if c:
            closes.append(c)
            highs.append(h if h else c)
            lows.append(l if l else c)
            vols.append(v or 0.0)
    closes.reverse(); highs.reverse(); lows.reverse(); vols.reverse()
    return closes[-days:], highs[-days:], lows[-days:], vols[-days:]


def _ma(arr: Sequence[float], n: int) -> Optional[float]:
    if len(arr) < n:
        return None
    return sum(arr[-n:]) / n


def _kdj_macd_hint(closes: Sequence[float], highs: Sequence[float], lows: Sequence[float]) -> Dict[str, Any]:
    """KDJ(9,3,3) 与 MACD(12,26,9) 辅助形态：低位金叉/底背离/收敛蓄力，仅加分不硬卡。"""
    if len(closes) < 27:
        return {"hint": "历史不足，指标未判定", "bonus": 0.0}
    import pandas as pd
    s = pd.Series(closes, dtype=float)
    h = pd.Series(highs, dtype=float)
    l = pd.Series(lows, dtype=float)
    low9 = l.rolling(9).min()
    high9 = h.rolling(9).max()
    rsv = (s - low9) / (high9 - low9).replace(0, float("nan")) * 100
    k, d = 50.0, 50.0
    for val in rsv.dropna().tolist()[-20:]:
        k = 2 / 3 * k + 1 / 3 * val
        d = 2 / 3 * d + 1 / 3 * k
    ema12 = s.ewm(span=12, adjust=False).mean()
    ema26 = s.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_hist = (dif - dea) * 2
    bonus = 0.0
    hints: List[str] = []
    if k > d and k < 45:
        bonus += 4.0
        hints.append("KDJ 低位金叉")
    if len(dif) >= 2 and dif.iloc[-1] > dea.iloc[-1] and dif.iloc[-2] <= dea.iloc[-2]:
        bonus += 4.0
        hints.append("MACD 金叉")
    if s.iloc[-1] < s.iloc[-2] and macd_hist.iloc[-1] > macd_hist.iloc[-2] and macd_hist.iloc[-1] < 0:
        bonus += 2.0
        hints.append("MACD 绿柱收敛")
    return {"hint": "、".join(hints) or "无额外加分形态", "bonus": min(8.0, bonus),
            "kdj_k": round(k, 2), "kdj_d": round(d, 2),
            "macd_dif": round(float(dif.iloc[-1]), 4), "macd_dea": round(float(dea.iloc[-1]), 4)}


def compute_n_shape(
    closes: Sequence[float], highs: Sequence[float], lows: Sequence[float],
    volumes: Sequence[float], last_price: float, chang_pct: Optional[float],
    volume_ratio: Optional[float] = None,
) -> Dict[str, Any]:
    """第三步 + 第四/五步：N 字结构、均线支撑、量能与指标辅助评分（纯函数）。"""
    fails: List[str] = []
    if len(closes) < 21 or last_price is None or last_price <= 0:
        return {"passed": False, "fails": ["历史日线不足 21 日或当日价缺失"], "n_score": 0.0}
    arr = list(closes) + [last_price]
    ma5, ma10, ma20 = _ma(arr, 5), _ma(arr, 10), _ma(arr, 20)
    ma5_prev = sum(arr[-6:-1]) / 5 if len(arr) >= 6 else None
    ma5_gt_ma20 = bool(ma5 and ma20 and ma5 > ma20)
    trend_up = bool(ma5 and ma5_prev and ma5 > ma5_prev)
    if not ma5_gt_ma20:
        fails.append("MA5 未站上 MA20")
    if not trend_up:
        fails.append("MA5 未拐头向上")
    support_ok = bool(ma10 and ma20 and last_price >= ma10 * (1 - MA_SUPPORT_TOL)
                      and last_price >= ma20 * (1 - MA_SUPPORT_TOL))
    if not support_ok:
        fails.append("有效跌破关键均线支撑（MA10/MA20）")
    # 回调段：不含当日的最近 26 根收盘中找高点与其后低点
    window = arr[-27:-1]
    if len(window) < 10:
        return {"passed": False, "fails": ["回调窗口不足"], "n_score": 0.0}
    idx_h = max(range(len(window)), key=lambda i: window[i])
    tail = window[idx_h + 1:]
    if len(tail) < PULLBACK_DAYS_MIN:
        fails.append("回调后无足够交易日")
        pullback_pct = pullback_days = rebound_pct = None
        idx_l = None
    else:
        idx_l = idx_h + 1 + min(range(len(tail)), key=lambda i: tail[i])
        peak, trough = window[idx_h], window[idx_l]
        pullback_pct = (peak - trough) / peak if peak > 0 else 0.0
        pullback_days = idx_l - idx_h
        rebound_pct = (last_price - trough) / trough if trough > 0 else 0.0
        if not (PULLBACK_MIN <= pullback_pct <= PULLBACK_MAX):
            fails.append(f"回调幅度 {pullback_pct*100:.1f}% 不在 {PULLBACK_MIN*100:.0f}%~{PULLBACK_MAX*100:.0f}%")
        if not (PULLBACK_DAYS_MIN <= pullback_days <= PULLBACK_DAYS_MAX):
            fails.append(f"回调周期 {pullback_days} 日不在 {PULLBACK_DAYS_MIN}~{PULLBACK_DAYS_MAX} 日")
        if not (REBOUND_MIN <= rebound_pct <= REBOUND_MAX):
            fails.append(f"低点回升 {rebound_pct*100:.1f}% 不在 {REBOUND_MIN*100:.0f}%~{REBOUND_MAX*100:.0f}%")
    # 当日涨幅
    if chang_pct is not None:
        if chang_pct > CHG_HARD_MAX:
            fails.append(f"尾盘涨幅 {chang_pct:+.2f}% > {CHG_HARD_MAX}%，防范诱多直接排除")
        elif chang_pct > CHG_CAUTION_MAX:
            fails.append(f"尾盘涨幅 {chang_pct:+.2f}% > {CHG_CAUTION_MAX}%，谨慎剔除")
    # 量能：回升段放量、回调段缩量、不异常爆量
    vol_rebound_ratio = vol_pullback_ratio = vol_spike = None
    if len(volumes) >= 21 and idx_l is not None:
        pull_vols = volumes[max(0, idx_l - PULLBACK_DAYS_MAX + 1):idx_l + 1]
        reb_vols = volumes[idx_l + 1:]
        if pull_vols and reb_vols:
            avg_pull = sum(pull_vols) / len(pull_vols)
            avg_reb = sum(reb_vols) / len(reb_vols)
            vol_rebound_ratio = (avg_reb / avg_pull) if avg_pull > 0 else None
            if vol_rebound_ratio is not None and vol_rebound_ratio < VOL_REBOUND_MIN:
                fails.append(f"回升未放量（{vol_rebound_ratio:.2f}×）")
        avg20 = sum(volumes[-20:]) / 20
        if avg20 > 0:
            vol_spike = (volume_ratio * avg20 / avg20) if volume_ratio is not None else None
            if volume_ratio is not None and volume_ratio > VOL_SPIKE_MAX:
                fails.append(f"量比 {volume_ratio:.2f} 异常爆量")
    ind = _kdj_macd_hint(list(closes), list(highs), list(lows))
    n_score = 60.0 + ind["bonus"]
    if chang_pct is not None and CHG_BEST_MIN <= chang_pct <= CHG_BEST_MAX:
        n_score += 10.0
    if vol_rebound_ratio:
        n_score += min(10.0, max(0.0, (vol_rebound_ratio - 1.0) * 10))
    return {
        "passed": not fails, "fails": fails, "n_score": round(min(100.0, n_score), 2),
        "ma5": round(ma5, 3) if ma5 else None, "ma10": round(ma10, 3) if ma10 else None,
        "ma20": round(ma20, 3) if ma20 else None,
        "ma5_gt_ma20": ma5_gt_ma20, "trend_up": trend_up, "support_ok": support_ok,
        "pullback_pct": round(pullback_pct * 100, 2) if pullback_pct is not None else None,
        "pullback_days": pullback_days,
        "rebound_pct": round(rebound_pct * 100, 2) if rebound_pct is not None else None,
        "vol_rebound_ratio": round(vol_rebound_ratio, 2) if vol_rebound_ratio else None,
        "vol_spike": round(volume_ratio, 2) if volume_ratio is not None else None,
        "high20": round(max(list(highs[-20:]) + [last_price]), 3) if highs else None,
        "indicators": ind,
        "n_params": (f"回调 {pullback_pct*100:.1f}%/{pullback_days}日、回升 {rebound_pct*100:.1f}%、"
                     f"MA5{'>' if ma5_gt_ma20 else '<'}MA20、量能比 {vol_rebound_ratio or '-'}")
        if pullback_pct is not None and rebound_pct is not None else "回调参数不足",
    }


def evaluate_stock_fund(mx_rec: Dict[str, Any], amount_wan: Optional[float],
                        hist_main_nets: Sequence[float]) -> Dict[str, Any]:
    """第二步：个股主力资金、L2 兼容与假流入/尾盘诱多避坑。"""
    main = _normalize_wan(mx_rec.get("main_net_wan"))
    lg = _normalize_wan(mx_rec.get("lg_net_wan"))
    elg = _normalize_wan(mx_rec.get("elg_net_wan"))
    sm = _normalize_wan(mx_rec.get("sm_net_wan"))
    ml5 = _normalize_wan(mx_rec.get("main_net_5d_wan"))
    fails: List[str] = []
    notes: List[str] = []
    if main is None and lg is not None:
        main = lg
        notes.append("主力净额缺失，按大单近似替代")
    if main is None or main <= 0:
        fails.append("个股主力净额未净流入或数据缺失")
    l2 = elg is not None and lg is not None
    l2_mode = "L2 超大单+大单" if l2 else "大单近似替代（L2 字段未覆盖）"
    if l2:
        if elg > 0 and lg > 0:
            notes.append("超大单与大单同步净流入")
        elif elg <= 0 or lg <= 0:
            notes.append("超大单/大单未同步净流入，降权")
    ratio = (main / amount_wan) if (main is not None and amount_wan and amount_wan > 0) else None
    if ratio is not None and ratio < MIN_MAIN_NET_RATIO:
        fails.append(f"主力净额占成交额 {ratio*100:.2f}% < {MIN_MAIN_NET_RATIO*100:.0f}%，疑似假流入")
    if sm is not None and main and sm < -SMALL_OUTFLOW_LIMIT * main:
        notes.append("小单持续大幅出逃，谨慎")
    consec_hist = 0
    for v in reversed(list(hist_main_nets)):
        if _num(v, 0) > 0:
            consec_hist += 1
        else:
            break
    consec = consec_hist + (1 if main and main > 0 else 0)
    main_5d = sum(float(x) for x in hist_main_nets[-4:]) + (main or 0.0)
    if main_5d > 0:
        notes.append("5 日主力净流入为正")
    if consec >= 2:
        notes.append(f"连续净流入 {consec} 日")
    score = 0.0
    score += min(40.0, (ratio or 0.0) / 0.08 * 40.0)
    score += min(20.0, max(0, consec) * 7.0)
    if main_5d > 0:
        score += 15.0
    if ml5 is not None and ml5 > 0:
        score += 10.0
    if l2 and elg > 0 and lg > 0:
        score += 15.0
    return {
        "passed": not fails, "fails": fails, "notes": notes, "l2_mode": l2_mode,
        "main_net_wan": round(main, 2) if main is not None else None,
        "elg_net_wan": round(elg, 2) if elg is not None else None,
        "lg_net_wan": round(lg, 2) if lg is not None else None,
        "sm_net_wan": round(sm, 2) if sm is not None else None,
        "main_net_ratio": round(ratio, 4) if ratio is not None else None,
        "main_net_5d_wan": round(main_5d, 2),
        "consecutive_days": consec,
        "stock_fund_score": round(min(100.0, score), 2),
    }


def simulate_exit(entry: float, bars: Sequence[Dict[str, float]], hold_days: int = HOLD_DAYS,
                  stop_pct: float = STOP_LOSS_PCT, tp1_pct: float = TAKE_PROFIT_1_PCT,
                  trailing_pct: float = TRAILING_DRAWDOWN_PCT) -> Dict[str, Any]:
    """第六步风控记账：持有 3~5 日、-5% 无条件止损、+5% 减半仓、剩余移动止盈。"""
    if not bars or entry <= 0:
        return {"realized_pct": None, "exit_reason": "无后续行情"}
    stop_px = entry * (1 + stop_pct / 100.0)
    tp1_px = entry * (1 + tp1_pct / 100.0)
    half_sold = False
    peak = entry
    remain_pnl = 0.0
    exit_reason = f"持有满 {min(hold_days, len(bars))} 日"
    for i, bar in enumerate(bars[:hold_days]):
        low = float(bar.get("low", bar.get("close", entry)))
        high = float(bar.get("high", bar.get("close", entry)))
        close = float(bar.get("close", entry))
        if low <= stop_px:
            remain_pnl = (stop_px - entry) / entry * 100.0
            exit_reason = "触发 -5% 无条件止损"
            return {"realized_pct": round((remain_pnl * 0.5 if half_sold else remain_pnl), 2),
                    "exit_reason": exit_reason, "half_tp1": half_sold, "day": i + 1}
        peak = max(peak, high)
        if not half_sold and high >= tp1_px:
            half_sold = True
            remain_pnl = tp1_pct * 0.5
        if half_sold and close <= peak * (1 - trailing_pct / 100.0):
            trail_pct = (peak * (1 - trailing_pct / 100.0) - entry) / entry * 100.0
            remain_pnl += trail_pct * 0.5
            exit_reason = "第一档 +5% 减半仓后触发移动止盈"
            return {"realized_pct": round(remain_pnl, 2), "exit_reason": exit_reason,
                    "half_tp1": True, "day": i + 1}
        if i == min(hold_days, len(bars)) - 1:
            remain_pnl += (close - entry) / entry * 100.0 * (0.5 if half_sold else 1.0)
    return {"realized_pct": round(remain_pnl, 2), "exit_reason": exit_reason,
            "half_tp1": half_sold, "day": min(hold_days, len(bars))}


def _fetch_live_sectors(client: MXClient, date_str: str) -> List[Dict[str, Any]]:
    """妙想板块主力净额排名（实时/当日）。"""
    raw = client.call_tool(
        "mx_stocks_screener",
        f"{date_str} 主力净流入资金排名前50的行业板块",
    )
    return _parse_sector_table(raw)


def _fetch_stock_quotes(client: MXClient, date_str: str, codes: List[str]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for batch in _chunks(codes, 8):
        names = "、".join(batch)
        payload = client.call_tool(
            "mx_comprehensive_finance_data",
            f"{date_str} {names} {QUOTE_CLAUSE}",
        )
        out.update(parse_mx_quotes(payload))
    return out


def _fetch_hist_main_nets(code: str, end_date: str, lookback: int = 5) -> List[float]:
    """近 5 日个股主力净额（万元），优先 Tushare moneyflow；失败返回空列表。"""
    try:
        from src.factor.tushare_data import call_api, trade_dates
        dates = [d for d in trade_dates("20240101", end_date) if d <= end_date][-lookback:]
        out: List[float] = []
        for d in dates:
            df = call_api("moneyflow", {"trade_date": d, "ts_code": f"{code}.{'SH' if code.startswith('6') else 'SZ'}"},
                          "buy_lg_amount,sell_lg_amount,buy_elg_amount,sell_elg_amount", retries=2)
            if df.empty:
                continue
            r = df.iloc[0]
            lg = _num(r.get("buy_lg_amount"), 0) - _num(r.get("sell_lg_amount"), 0)
            elg = _num(r.get("buy_elg_amount"), 0) - _num(r.get("sell_elg_amount"), 0)
            out.append(lg + elg)
        return out
    except Exception:
        return []


def _detect_hat_bonus(code: str, name: str, as_of: str, client: MXClient) -> Tuple[float, str]:
    """摘帽加分：仅当妙想公告命中摘帽/撤销风险警示时加分，数据源未覆盖不加分。"""
    try:
        payload = client.call_tool(
            "mx_finance_search_notice",
            f"{code} {name} 撤销退市风险警示 摘帽 公告",
            extra={"size": 20},
        )
        for sheet in (payload or {}).get("data", []) or []:
            for item in sheet.get("items") or []:
                text = " ".join(str(x) for x in (item or []))
                if code in text and any(k in text for k in ("撤销退市风险警示", "摘帽", "撤销其他风险警示")):
                    return 5.0, "公告命中摘帽/撤销风险警示，优先加分"
    except Exception:
        pass
    return 0.0, ""


def _fetch_catalyst_hits(code: str, name: str, as_of: str, client: MXClient) -> List[str]:
    """实质催化证据（仅对拟包容小幅偏离的候选按需调用，命中风险词不计催化）。"""
    try:
        payload = client.call_tool(
            "mx_finance_search_news",
            f"{code} {name} 中标 订单 政策 扩产 获批 落地 业绩预增 催化",
            extra={"size": 10},
        )
        hits: List[str] = []
        for sheet in (payload or {}).get("data", []) or []:
            for item in sheet.get("items") or []:
                text = " ".join(str(x) for x in (item or []))
                if any(k in text for k in ej.RISK_TEXT_KEYWORDS):
                    continue
                for kw in ej.CATALYST_KEYWORDS:
                    if kw in text and kw not in hits:
                        hits.append(kw)
                        break
        return hits[:3]
    except Exception:
        return []


def pick_endday_flow(as_of: str, top_n: int = MAX_PICKS, client: Optional[MXClient] = None,
                     save_cache: bool = True) -> Dict[str, Any]:
    """13:30–14:57 尾盘资金主线 + N 字结构选股，14:30 集中出票，最多 3 只。"""
    from src.strategy.endday_picker import pick_endday_stocks

    as_of = str(as_of)
    top_n = max(1, min(int(top_n), MAX_PICKS))
    date_str = _format_date(as_of)
    mx_client = client or MXClient()
    result: Dict[str, Any] = {
        "mode": ENDDAY_MODE,
        "mode_label": MODE_LABELS[ENDDAY_MODE],
        "as_of": as_of,
        "window": "13:30–14:57（14:30 集中出票）",
        "target": "次日溢价，不强制当天封板；单日上限 3 只",
        "target_top_n": top_n,
        "thresholds": {
            "price": [PRICE_MIN, PRICE_MAX], "max_float_mv_yi": MAX_FLOAT_MV_YI,
            "sector_top_rank": SECTOR_TOP_RANK, "sector_min_consec": SECTOR_MIN_CONSEC,
            "min_main_net_ratio": MIN_MAIN_NET_RATIO, "chg_hard_max": CHG_HARD_MAX,
            "pullback_pct": [PULLBACK_MIN, PULLBACK_MAX], "pullback_days": [PULLBACK_DAYS_MIN, PULLBACK_DAYS_MAX],
            "rebound_pct": [REBOUND_MIN, REBOUND_MAX],
            "risk": {"hold_days": HOLD_DAYS, "stop_loss_pct": STOP_LOSS_PCT,
                     "take_profit_1_pct": TAKE_PROFIT_1_PCT,
                     "trailing_drawdown_pct": TRAILING_DRAWDOWN_PCT},
        },
        "data_gaps": [
            "板块与个股早盘/午后分时资金流、尾盘最后几分钟拉资金诱多无法从当前日线/快照判定，需分钟级 L2 资金源；已用连续净流入天数与净额占比代理并如实标注",
            "集合竞价与盘中 L2 主买净额未接入；超大单/大单缺失时按大单近似替代",
            "摘帽属性无稳定字段，仅当妙想公告命中撤销风险警示时加分",
        ],
        "sectors": {}, "market_context": {}, "pre_gate_results": [], "results": [],
        "decisions": [], "watchlist": [], "redline_blocks": [],
        "final_gate": None, "archive_path": "", "mx_calls": 0,
        "principle": "规则是工具，不是枷锁；基础门槛只筛入围候选，盘面动态权衡择优，红线绝不妥协",
    }
    if not mx_client.configured:
        result["final_gate"] = {"status": "mx_unavailable", "approved": [], "blocked": [], "mx_calls": 0,
                                "note": "妙想不可用，主线资金判定与最后一道关口均 fail-closed，不出票"}
        result["note"] = "妙想未配置，按纪律不出票"
        return result

    try:
        # 第一步：板块主力资金主线（优先级最高）
        live_sectors = _fetch_live_sectors(mx_client, date_str)
        result["mx_calls"] += 1
        cached = load_sector_funds_cache(as_of)
        code_to_boards = build_code_to_boards()
        codes_by_board: Dict[str, List[str]] = {}
        for c, bs in code_to_boards.items():
            for b in bs:
                codes_by_board.setdefault(b, []).append(c)
        amount_by_board = _sector_amount_by_board(codes_by_board)
        sec_res = select_mainline_sectors(live_sectors, cached, amount_by_board=amount_by_board)
        result["sectors"] = sec_res
        mainlines = {s["name"]: s for s in sec_res["mainlines"]}
        outflow_boards = {s["name"]: s for s in sec_res["excluded"] if s.get("outflow_reversal")}
        if sec_res["live_count"] == 0:
            result["data_gaps"].append("妙想实时板块资金未覆盖，主线使用 T-1 聚合资金口径，需人工复核")
        # 盘面动态权衡：大盘情绪档位（只读复用情报层）+ 主线广度/资金兑现
        try:
            from src.strategy.mainline_intel import intel_regime, up_ratio_of
            regime = intel_regime(up_ratio_of(as_of))
        except Exception:
            regime = {"regime": "unknown", "regime_label": "无数据", "up_ratio": None}
        ctx = ej.eval_market_context(regime, sec_res["mainlines"], sec_res["excluded"],
                                     sec_res["board_total"])
        result["market_context"] = ctx
        if ctx.get("up_ratio") is None:
            result["data_gaps"].append("盘中当日全A上涨占比无日线缓存，情绪档位以主线资金广度代理，需人工复核")
        # 30 日滚动活股池：尾盘选股唯一候选范围 = 当日核对清单标记【保留参与尾盘选股】的标的
        from src.strategy import active_pool_checklist as apc
        from src.strategy import active_stock_pool as asp
        chk = apc.load_checklist(as_of)
        pool = asp.load_pool(as_of)
        pool_codes = set(chk.get("retained_codes") or [])
        pool_profiles = {p.get("code"): p for p in (pool.get("profiles") or [])}
        leaders = chk.get("leaders") or {}
        leader_bonus = (asp.load_config().get("leader_rule") or {}).get("tail_bonus") or {}
        result["active_pool"] = {
            "as_of": pool.get("as_of"), "generated_at": pool.get("generated_at"),
            "checklist_as_of": chk.get("as_of"), "checklist_generated_at": chk.get("generated_at"),
            "source": pool.get("source"), "size": len(pool_codes),
            "checklist_size": chk.get("pool_size", 0), "retained_size": len(pool_codes),
            "success_limit_up_count": pool.get("success_limit_up_count", 0),
            "broken_try_count": pool.get("broken_try_count", 0),
            "scope_rule": "只允许在核对清单标记【保留参与尾盘选股】的标的内筛选，池外及清单后置标的一律不选",
        }
        if not pool_codes:
            result["final_gate"] = {"status": "active_pool_missing", "approved": [], "blocked": [],
                                    "mx_calls": 0,
                                    "note": "活股池核对清单缺失或保留标的为空，按纪律 fail-closed，不跑到池外选股"}
            result["note"] = "活股池核对清单缺失或保留标的为空，不出票"
            return result
        # 基础候选池：尾盘 7 条件选股器（涨幅 2%~5%、量比、换手、均线多头近似）
        try:
            picked = pick_endday_stocks(top_n=60)
        except Exception as exc:
            picked = {"provider": "unavailable", "degraded": True, "hard_match_total": 0,
                      "candidate_total": 0, "notes": [f"尾盘选股器异常：{str(exc)[:120]}"], "results": []}
        raw_rows = picked.get("results") or []
        industry = _industry_by_code()
        candidates: List[Dict[str, Any]] = []
        seen = set()
        outside_count = 0
        for r in raw_rows:
            code = str(r.get("code") or "")
            if not code or code in seen:
                continue
            seen.add(code)
            if code not in pool_codes:
                outside_count += 1
                continue
            name = str(r.get("name") or "")
            sector = str(r.get("sector") or industry.get(code, ""))
            price = _safe_float(r.get("price"))
            mv = _safe_float(r.get("float_mv"))
            chg = _safe_float(r.get("change"))
            ok, reasons = check_pre_pool(code, name, sector, price, mv)
            if not ok:
                continue
            prof = pool_profiles.get(code) or {}
            candidates.append({
                "code": code, "name": name, "price": price, "change": chg,
                "turnover": _safe_float(r.get("turnover")),
                "volume_ratio": _safe_float(r.get("volume_ratio")),
                "float_mv_yi": mv, "sector": sector,
                "boards": code_to_boards.get(code, []),
                "pre_pool_rejects": reasons,
                "active_tag": prof.get("primary_tag"), "tag_weight": prof.get("tag_weight"),
                "selector_source": "尾盘 7 条件选股器",
            })
        # 补充：当日盘中资金流快照中符合尾盘条件的池内标的（不增加上游调用）
        flow_path = PROJECT_ROOT / "var" / "intraday_flow" / f"watch_{as_of.replace('-', '')}.json"
        flow_data = _read_json(flow_path, {}) or {}
        for r in ((flow_data.get("all_rows") or []) if isinstance(flow_data, dict) else []):
            code = str(r.get("code") or "")
            if code not in pool_codes or code in seen:
                continue
            seen.add(code)
            price = _safe_float(r.get("price"))
            chg = _safe_float(r.get("chg_pct"))
            vr = _safe_float(r.get("vol_ratio"))
            hs = _safe_float(r.get("turnover_pct"))
            mv = _safe_float(r.get("float_mv_yi"))
            if price is None or chg is None or not (2.0 <= chg <= 5.0):
                continue
            if vr is not None and vr <= 1.5:
                continue
            if hs is not None and not (3.0 <= hs <= 15.0):
                continue
            name = str(r.get("name") or code)
            sector = str(r.get("sector") or industry.get(code, "") or pool_profiles.get(code, {}).get("sector") or "")
            ok, reasons = check_pre_pool(code, name, sector, price, mv)
            if not ok:
                continue
            prof = pool_profiles.get(code) or {}
            candidates.append({
                "code": code, "name": name, "price": price, "change": chg,
                "turnover": hs, "volume_ratio": vr, "float_mv_yi": mv, "sector": sector,
                "boards": code_to_boards.get(code, []),
                "pre_pool_rejects": reasons,
                "active_tag": prof.get("primary_tag"), "tag_weight": prof.get("tag_weight"),
                "selector_source": "盘中资金流快照（池内补充）",
            })
        # 补充：当日本地日线落地时，池内符合尾盘 7 条件近似（涨幅 2~5%、换手 3~15%、4~15 元）的标的
        kline_path = PROJECT_ROOT / "var" / "factor_cache" / "raw" / f"{as_of.replace('-', '')}.parquet"
        if kline_path.exists():
            try:
                import pandas as pd
                kdf = pd.read_parquet(kline_path, columns=["ts_code", "close", "pct_chg",
                                                           "turnover_rate", "circ_mv"])
                kdf["code"] = kdf["ts_code"].astype(str).str[:6]
                kdf = kdf[kdf["code"].isin(pool_codes)]
                kdf = kdf[(kdf["pct_chg"] >= 2.0) & (kdf["pct_chg"] <= 5.0)
                          & (kdf["close"] >= PRICE_MIN) & (kdf["close"] <= PRICE_MAX)
                          & (kdf["turnover_rate"] >= 3.0) & (kdf["turnover_rate"] <= 15.0)]
                for row in kdf.itertuples(index=False):
                    code = str(row.code)
                    if code in seen:
                        continue
                    seen.add(code)
                    price = _safe_float(row.close)
                    mv = _safe_float(row.circ_mv)
                    mv = mv / 1e4 if mv is not None else None
                    chg = _safe_float(row.pct_chg)
                    hs = _safe_float(row.turnover_rate)
                    name = str(pool_profiles.get(code, {}).get("name") or code)
                    sector = str(pool_profiles.get(code, {}).get("sector") or industry.get(code, ""))
                    ok, reasons = check_pre_pool(code, name, sector, price, mv)
                    if not ok:
                        continue
                    prof = pool_profiles.get(code) or {}
                    candidates.append({
                        "code": code, "name": name, "price": price, "change": chg,
                        "turnover": hs, "volume_ratio": None, "float_mv_yi": mv, "sector": sector,
                        "boards": code_to_boards.get(code, []),
                        "pre_pool_rejects": reasons,
                        "active_tag": prof.get("primary_tag"), "tag_weight": prof.get("tag_weight"),
                        "selector_source": "当日本地日线（池内补充）",
                    })
            except Exception as exc:  # noqa: BLE001
                result["data_gaps"].append(f"当日本地日线池内补充失败：{type(exc).__name__}")
        result["active_pool"]["selector_overlap"] = len(candidates)
        result["active_pool"]["selector_outside_excluded"] = outside_count
        result["selector"] = {k: picked.get(k) for k in
                              ("provider", "degraded", "quote_time", "hard_match_total",
                               "candidate_total", "notes")}
        result["pre_pool_size"] = len(candidates)
        if not candidates:
            result["final_gate"] = {"status": "no_candidate", "approved": [], "blocked": [], "mx_calls": 0,
                                    "note": "前置总池过滤后无候选，不出票"}
            result["note"] = "总池过滤后无合格标的，按纪律不硬凑"
            return result
        # 盘中资金与高低价
        quotes = _fetch_stock_quotes(mx_client, date_str, [c["code"] for c in candidates])
        result["mx_calls"] += max(1, (len(candidates) + 7) // 8)
        evaluated: List[Dict[str, Any]] = []
        reject_log: List[Dict[str, Any]] = []
        for c in candidates:
            code = c["code"]
            ldr = leaders.get(code) or {}
            c["leader_title"] = ldr.get("title") or "无"
            c["leader_rank"] = ldr.get("rank")
            c["leader_bonus"] = float(leader_bonus.get(c["leader_title"], 0.0))
            mx = quotes.get(code) or {}
            if mx.get("name"):
                c["name"] = mx["name"]
            # 前置价格/市值用盘中实时值复核
            live_price = _safe_float(mx.get("last") or mx.get("close")) or c["price"]
            live_mv = _safe_float(mx.get("float_mv_yi")) or c["float_mv_yi"]
            live_chg = _safe_float(mx.get("pct_chg"))
            if live_chg is not None:
                c["change"] = live_chg
            ok, reasons = check_pre_pool(code, c["name"], c["sector"], live_price, live_mv)
            if not ok:
                reject_log.append({"code": code, "name": c["name"], "stage": "前置总池",
                                   "reasons": reasons})
                continue
            c["price"] = live_price
            c["float_mv_yi"] = live_mv
            c["last"] = live_price
            c["open"] = _safe_float(mx.get("open"))
            c["high"] = _safe_float(mx.get("high"))
            c["low"] = _safe_float(mx.get("low"))
            c["amount_wan"] = _safe_float(mx.get("amount_wan"))
            c["main_net_wan"] = _safe_float(mx.get("main_net_wan"))
            c["lg_net_wan"] = _safe_float(mx.get("lg_net_wan"))
            c["elg_net_wan"] = _safe_float(mx.get("elg_net_wan"))
            c["sm_net_wan"] = _safe_float(mx.get("sm_net_wan"))
            # 板块归属与主线判定
            boards = c["boards"] or ([c["sector"]] if c["sector"] else [])
            hit_sectors = [mainlines[b] for b in boards if b in mainlines]
            hit_sectors.sort(key=lambda x: -x["score"])
            c["main_sector"] = hit_sectors[0]["name"] if hit_sectors else (boards[0] if boards else "未分类")
            c["sector_score"] = hit_sectors[0]["score"] if hit_sectors else None
            c["sector_flow"] = hit_sectors[0] if hit_sectors else None
            # 个股资金
            hist_nets = _fetch_hist_main_nets(code, as_of)
            fund = evaluate_stock_fund(mx, c.get("amount_wan"), hist_nets)
            c["fund"] = fund
            # 非主线豁免：个股主力资金单独极强 + 独立催化
            if not hit_sectors:
                strong = (fund["passed"] and fund["main_net_ratio"] is not None
                          and fund["main_net_ratio"] >= STRONG_STOCK_RATIO)
                catalyst = ""
                if strong:
                    try:
                        news = mx_client.call_tool(
                            "mx_finance_search_news",
                            f"{code} {c['name']} 中标 订单 政策 业绩预增 催化",
                            extra={"size": 10},
                        )
                        result["mx_calls"] += 1
                        for sheet in (news or {}).get("data", []) or []:
                            for item in sheet.get("items") or []:
                                text = " ".join(str(x) for x in (item or []))
                                for kw in CATALYST_KEYWORDS:
                                    if kw in text:
                                        catalyst = kw
                                        break
                                if catalyst:
                                    break
                    except Exception:
                        catalyst = ""
                if strong and catalyst:
                    c["sector_score"] = 0.0
                    c["sector_flow"] = {"name": c["main_sector"], "score": 0.0,
                                        "basis": "非主线豁免：个股资金极强 + 独立催化"}
                    c["exemption"] = f"个股主力占比 {fund['main_net_ratio']*100:.1f}% + 催化「{catalyst}」"
                else:
                    reason = "非资金确认主线板块，且不满足个股极强+独立催化豁免"
                    if any(b in outflow_boards for b in boards):
                        retreated = [b for b in boards if b in outflow_boards]
                        reason = (f"所属板块「{'、'.join(retreated[:2])}」资金兑现、主线退潮；"
                                  "个股达标但盘面环境不支持，留观察池不强行出票")
                        result["watchlist"].append({
                            "code": code, "name": c["name"], "main_sector": c["main_sector"],
                            "score": None, "reasons": [reason],
                        })
                    reject_log.append({"code": code, "name": c["name"], "stage": "第一步主线板块",
                                       "reasons": [reason]})
                    continue
            if not fund["passed"]:
                reject_log.append({"code": code, "name": c["name"], "stage": "第二步个股资金",
                                   "reasons": fund["fails"]})
                continue
            # 红线：明显诱多与假资金（无论盘面如何变化都不妥协）
            trap = ej.detect_tail_trap(c, None)
            fake = ej.detect_fake_fund(c, fund)
            if trap["hit"] or fake["hit"]:
                reasons = trap["reasons"] + fake["reasons"]
                result["redline_blocks"].append({"code": code, "name": c["name"], "reasons": reasons})
                reject_log.append({"code": code, "name": c["name"], "stage": "红线·诱多与假资金",
                                   "reasons": reasons})
                continue
            # N 字结构与量能；仅非核心参数小幅偏离可在最强主线+持续资金+实质催化下审慎包容
            closes, highs, lows, vols = _load_history(code, as_of)
            shape = compute_n_shape(closes, highs, lows, vols, live_price, c.get("change"),
                                    c.get("volume_ratio"))
            c["n_shape"] = shape
            catalyst_hits: List[str] = []
            if not shape["passed"]:
                catalyst_hits = _fetch_catalyst_hits(code, c["name"], as_of, mx_client)
                result["mx_calls"] += 1
                relax = ej.check_relaxable_deviation(shape, fund, c, ctx,
                                                     c.get("sector_flow"), catalyst_hits)
                if not relax["allowed"]:
                    reject_log.append({"code": code, "name": c["name"], "stage": "第三/五步 N 字与量能",
                                       "reasons": shape["fails"] + [relax["reason"]]})
                    continue
                c["dynamic_relax"] = relax
            quality = ej.assess_quality(c, c.get("sector_flow"), catalyst_hits)
            c["quality"] = quality
            hat_bonus, hat_note = _detect_hat_bonus(code, c["name"], as_of, mx_client)
            result["mx_calls"] += 1
            c["hat_bonus"] = hat_bonus
            c["risk_notes"] = list(dict.fromkeys(
                fund["notes"] + ([shape["indicators"]["hint"]] if shape["indicators"]["hint"] != "无额外加分形态" else [])
                + ([hat_note] if hat_note else [])
                + ([relax["reason"]] if c.get("dynamic_relax") else [])
                + ["尾盘最后几分钟资金流向需 14:57 前人工复核"]
            ))
            c["score"] = round((c["sector_score"] or 0.0) * 0.45
                               + fund["stock_fund_score"] * 0.35
                               + shape["n_score"] * 0.20 + hat_bonus
                               + quality["quality_score"] * 0.03
                               + c.get("leader_bonus", 0.0), 2)
            decision = ej.assess_candidate(c, ctx, trap=trap, fake=fake, quality=quality)
            c["decision"] = decision["decision"]
            c["decision_label"] = decision["label"]
            c["selection_reason"] = "；".join(decision["reasons"])
            c["deviations"] = decision["deviations"]
            result["decisions"].append({
                "code": code, "name": c["name"], "decision": decision["decision"],
                "label": decision["label"], "reasons": decision["reasons"],
                "deviations": decision["deviations"], "score": c["score"],
            })
            if decision["decision"] == ej.DECISION_WATCH:
                result["watchlist"].append({
                    "code": code, "name": c["name"], "main_sector": c.get("main_sector"),
                    "score": c["score"], "reasons": decision["reasons"],
                })
                reject_log.append({"code": code, "name": c["name"], "stage": "盘面动态权衡",
                                   "reasons": decision["reasons"]})
                continue
            evaluated.append(c)
        # 标准完全吻合优先，动态择优次之；同级保持原量化评分相对顺序
        evaluated.sort(key=lambda x: (0 if x["decision"] == ej.DECISION_STANDARD else 1,
                                      -x["score"], x["code"]))
        result["reject_log"] = reject_log
        effective_max = min(top_n, max(1, ctx["max_picks"])) if ctx["mood"] != "freeze" else 0
        if effective_max == 0:
            result["watchlist"].extend({
                "code": c["code"], "name": c["name"], "main_sector": c.get("main_sector"),
                "score": c["score"], "reasons": [ctx["mood_label"] + "，达标但不强行出票，留观察池"],
            } for c in evaluated)
            result["final_gate"] = {"status": "no_candidate", "approved": [], "blocked": [],
                                    "mx_calls": result["mx_calls"],
                                    "note": ctx["mood_label"] + "，不出票"}
            result["note"] = "情绪冻结，达标标的全部留观察池，不强行出票"
            if save_cache:
                _write_archive(result, {"blocked": [], "note": result["note"]})
            return result
        for c in evaluated[effective_max:]:
            result["watchlist"].append({
                "code": c["code"], "name": c["name"], "main_sector": c.get("main_sector"),
                "score": c["score"],
                "reasons": [f"盘面{ctx['mood_label']}、本日出票上限 {effective_max} 只，达标但留观察池不强行出票"],
            })
        result["pre_gate_results"] = evaluated[:min(CANDIDATE_POOL, effective_max)]
        if not result["pre_gate_results"]:
            result["final_gate"] = {"status": "no_candidate", "approved": [], "blocked": [],
                                    "mx_calls": result["mx_calls"],
                                    "note": "经总池/主线资金/个股资金/N 字结构与量能过滤后无合格候选，不出票"}
            result["note"] = "按纪律不足少出，不硬凑、不放宽阈值"
            return result
        gate = run_intraday_gate(result["pre_gate_results"], as_of, ENDDAY_MODE,
                                 mx_client, save_cache=False)
        result["mx_calls"] += gate.get("mx_calls", 0)
        result["final_gate"] = gate
        result["results"] = gate["approved"][:top_n]
        if len(result["results"]) < top_n:
            result["note"] = (f"条件与妙想终审后放行 {len(result['results'])} 只，"
                              f"不足 {top_n} 只，按纪律不硬凑、不放宽阈值")
        if save_cache:
            _write_archive(result, gate)
    except Exception as exc:
        result["final_gate"] = {
            "status": "mx_unavailable", "approved": [], "blocked": [],
            "mx_calls": result.get("mx_calls", 0),
            "note": f"尾盘资金链路异常（{str(exc)[:160]}），按最后一道关口纪律 fail-closed，不出票",
        }
        result["note"] = "数据或妙想异常，fail-closed"
    return result


def _write_archive(result: Dict[str, Any], gate: Dict[str, Any]) -> str:
    """第六步：出票后回填个股档案（板块主力数据、个股主力净额、占比、连续流入天数）。"""
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    path = ARCHIVE_DIR / f"archive_{result['as_of']}.json"
    rows = []
    for r in result.get("results") or []:
        sf = r.get("sector_flow") or {}
        fd = r.get("fund") or {}
        ns = r.get("n_shape") or {}
        rows.append({
            "code": r["code"], "name": r.get("name", ""),
            "price": r.get("price"), "change": r.get("change"),
            "main_sector": r.get("main_sector"), "sector_score": r.get("sector_score"),
            "leader_title": r.get("leader_title") or "无",
            "leader_bonus": r.get("leader_bonus", 0.0),
            "sector_main_net_wan": sf.get("main_net_wan"),
            "sector_net_ratio": sf.get("net_ratio"),
            "sector_consecutive_days": sf.get("consecutive_days"),
            "sector_rank": sf.get("rank"), "sector_basis": sf.get("basis"),
            "main_net_wan": fd.get("main_net_wan"), "main_net_ratio": fd.get("main_net_ratio"),
            "main_net_5d_wan": fd.get("main_net_5d_wan"),
            "consecutive_days": fd.get("consecutive_days"), "l2_mode": fd.get("l2_mode"),
            "n_shape": {k: ns.get(k) for k in ("ma5", "ma10", "ma20", "ma5_gt_ma20",
                                              "pullback_pct", "pullback_days", "rebound_pct",
                                              "vol_rebound_ratio", "n_params")},
            "risk_notes": r.get("risk_notes", []),
            "decision": r.get("decision", ej.DECISION_STANDARD),
            "decision_label": r.get("decision_label", ej.DECISION_LABELS[ej.DECISION_STANDARD]),
            "selection_reason": r.get("selection_reason", ""),
            "deviations": r.get("deviations", []),
            "quality": r.get("quality") or {},
            "risk_rules": {"hold_days": HOLD_DAYS, "stop_loss_pct": STOP_LOSS_PCT,
                           "take_profit_1_pct": TAKE_PROFIT_1_PCT,
                           "trailing_drawdown_pct": TRAILING_DRAWDOWN_PCT},
        })
    archive = {
        "as_of": result["as_of"], "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "picks": rows, "blocked": gate.get("blocked", []),
        "market_context": result.get("market_context") or {},
        "decisions": result.get("decisions") or [],
        "watchlist": result.get("watchlist") or [],
        "redline_blocks": result.get("redline_blocks") or [],
        "pre_gate_count": len(result.get("pre_gate_results") or []),
        "reject_log": result.get("reject_log", []),
        "sector_summary": {k: result["sectors"].get(k) for k in ("mainlines", "thresholds", "board_total", "live_count")},
        "mx_calls": result.get("mx_calls", 0),
        "data_gaps": result.get("data_gaps", []),
        "disclaimer": DISCLAIMER,
    }
    archive["judgement_review"] = ej.review_judgement(archive, {"rows": []})
    _write_json(path, archive)
    return str(path)


def _persist_run_artifacts(result: Dict[str, Any]) -> None:
    """零候选/异常早退时补齐 gate_endday 与 archive 留痕（不改变打分、门槛、档位与排序）。"""
    as_of = str(result.get("as_of", ""))
    gate = dict(result.get("final_gate") or {})
    gate.setdefault("gate_name", "妙想互查·盘中最后一道关口")
    gate.setdefault("mode", ENDDAY_MODE)
    gate.setdefault("mode_label", MODE_LABELS.get(ENDDAY_MODE, ENDDAY_MODE))
    gate.setdefault("as_of", as_of)
    gate.setdefault("checked_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    gate.setdefault("approved", [])
    gate.setdefault("blocked", [])
    gate.setdefault("mx_calls", int(result.get("mx_calls", 0)))
    gate.setdefault("disclaimer", DISCLAIMER)
    gate["pre_filter_rejects"] = result.get("reject_log") or []
    PICK_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    gate_path = PICK_ARCHIVE_DIR / f"gate_{ENDDAY_MODE}_{as_of}.json"
    if not gate_path.exists():
        _write_json(gate_path, gate)
    if not (ARCHIVE_DIR / f"archive_{as_of}.json").exists():
        result["archive_path"] = _write_archive(result, gate)


def render_report(result: Dict[str, Any]) -> str:
    """第七步：输出清单（标的、板块、板块资金得分、个股主力净额、N 字参数、风险备注）。"""
    gate = result.get("final_gate") or {}
    as_of = _format_date(result.get("as_of"))
    sectors = result.get("sectors") or {}
    lines = [
        f"# {result.get('mode_label', '尾盘选股推票')}（{as_of}）", "",
        f"- 适用时段：{result.get('window', '13:30–14:57（14:30 集中出票）')}｜目标：{result.get('target', '')}",
        f"- 目标出票：{result.get('target_top_n', 3)} 只｜实际放行：{len(result.get('results') or [])} 只（不足不硬凑）",
        f"- 最后一道关口：{gate.get('gate_name', '妙想互查终审')}｜板别仅沪深主板｜{gate.get('checked_at', '')}",
    ]
    mainlines = sectors.get("mainlines") or []
    lines += ["", "## 一、第一步：板块主力资金主线", ""]
    if mainlines:
        lines += ["| 排名 | 板块 | 主力净额(万元) | 净额占成交比 | 连续净流入 | 资金得分 | 口径 |",
                  "|---|---|---|---|---|---|---|"]
        for s in mainlines[:12]:
            ratio = f"{s['net_ratio']*100:.2f}%" if s.get("net_ratio") is not None else "未覆盖"
            lines.append(f"| {s['rank']} | {s['name']} | {s['main_net_wan']:+,.0f} | {ratio} | "
                         f"{s['consecutive_days']} 日 | {s['score']:.1f} | {s['basis']} |")
    else:
        lines.append("- 无资金确认的主线板块，按纪律不出票（非主线仅在个股主力极强 + 独立催化时豁免）")
    ap = result.get("active_pool") or {}
    lines += ["", "## 一·补、30 日滚动活股池与核对清单范围限制", ""]
    if ap.get("size"):
        lines.append(f"- 来源：{ap.get('source') or 'var/active_stock_pool/active_pool.json'}；"
                     f"池快照 {ap.get('as_of')}（生成 {ap.get('generated_at')}）；"
                     f"核对清单 {ap.get('checklist_as_of')}（生成 {ap.get('checklist_generated_at')}）。")
        lines.append(f"- 池规模 {ap.get('checklist_size', ap['size'])} 只，"
                     f"其中通过资金复核并标记【保留参与尾盘选股】{ap['size']} 只；"
                     "选股器结果中清单内重合 "
                     f"{ap.get('selector_overlap', 0)} 只，池外与清单后置剔除 {ap.get('selector_outside_excluded', 0)} 只。")
        lines.append("- 硬限制：尾盘只允许在核对清单标记【保留参与尾盘选股】的标的内筛选，池外及清单后置标的一律不选；"
                     "板块龙一/龙二给予更高权重，炸板试盘标的重点看承接，不直接当强势涨停。")
    else:
        lines.append("- 活股池核对清单缺失或保留标的为空，按纪律 fail-closed，不跑到池外选股。")
    lines += ["", "## 二、放行清单（最多 3 只）", ""]
    rows = result.get("results") or []
    if rows:
        lines += ["| 代码 | 名称 | 取舍分类 | 所属板块 | 板块资金得分 | 个股主力净额(万元)/占比 | N 字结构参数 | 风险备注 |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in rows:
            fd = r.get("fund") or {}
            ns = r.get("n_shape") or {}
            net = fd.get("main_net_wan")
            ratio = fd.get("main_net_ratio")
            net_s = f"{net:+,.0f} / {ratio*100:.2f}%" if (net is not None and ratio is not None) else "未覆盖"
            risk = "；".join((r.get("risk_notes") or [])[:3]) or "三层互查无阻断"
            label = r.get("decision_label") or ej.DECISION_LABELS[ej.DECISION_STANDARD]
            lines.append(f"| {r['code']} | {r.get('name', '')} | {label} | {r.get('main_sector', '')} | "
                         f"{r.get('sector_score') or 0:.1f} | {net_s} | {ns.get('n_params', '')} | {risk} |")
    else:
        lines.append("- 无放行标的（条件不足、fail-closed 或全部被拦截，按纪律不硬凑）")
    lines += ej.render_judgement_section(result)
    lines += ["", "## 四、拦截清单与证据", ""]
    blocked = gate.get("blocked") or []
    if blocked:
        lines += ["| 代码 | 名称 | 拦截依据 |", "|---|---|---|"]
        for b in blocked:
            lines.append(f"| {b['code']} | {b.get('name', '')} | {'；'.join(b.get('reasons') or [])} |")
    else:
        lines.append("- 妙想终审无拦截项")
    rejects = result.get("reject_log") or []
    if rejects:
        lines += ["", f"### 前置与资金/结构过滤（共 {len(rejects)} 只，节选前 12 只）", "",
                  "| 代码 | 名称 | 过滤阶段 | 原因 |", "|---|---|---|---|"]
        for r in rejects[:12]:
            lines.append(f"| {r['code']} | {r.get('name', '')} | {r['stage']} | {'；'.join(r['reasons'])} |")
    lines += ["", "## 五、风控与出场规则（记账/回测用，非买卖指令）", "",
              f"- 持有周期：{HOLD_DAYS} 个交易日（3~5 日）",
              f"- 止损：进场后亏损 {STOP_LOSS_PCT}% 无条件离场",
              f"- 止盈：第一档盈利 +{TAKE_PROFIT_1_PCT}% 减半仓，剩余仓位移动止盈（最高价回撤 {TRAILING_DRAWDOWN_PCT}%）",
              "- 出票后已回填个股档案 `var/endday_flow/archive_<YYYYMMDD>.json`，次日与 3~5 日验证复盘"]
    lines += ["", "## 六、数据缺口与纪律", ""]
    for gap in result.get("data_gaps") or []:
        lines.append(f"- {gap}")
    if result.get("note"):
        lines.append(f"- {result['note']}")
    lines.append(f"- 互查统计：{gate.get('note', '')}")
    lines.append("- 只做风险拦截、资金/结构证据留痕与记账，不给买卖指令，不做正向收益保证；所有结论附来源与时点。")
    lines += ["", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def render_tail_candidates(result: Dict[str, Any], pool: Optional[Dict[str, Any]] = None) -> str:
    """尾盘候选清单：池内标的 + 【成功涨停】/【炸板试盘】标记 + 五维打分 + 逻辑与风险点。"""
    from src.strategy import active_pool_checklist as apc
    from src.strategy import active_stock_pool as asp
    p = pool if pool is not None else asp.load_pool(result.get("as_of"))
    chk = apc.load_checklist(result.get("as_of"))
    leaders = chk.get("leaders") or {}
    profiles = {x.get("code"): x for x in (p.get("profiles") or [])}
    rows = result.get("results") or []
    gate = result.get("final_gate") or {}
    as_of = _format_date(result.get("as_of"))
    ml = (result.get("hot_mainline") or {})
    lines = [
        f"# 尾盘候选清单（{as_of}｜30 日滚动活股池核对清单内）", "",
        f"> **数据源与时点**：尾盘资金主线流程 {result.get('window', '14:30')} + "
        f"核对清单 {chk.get('as_of')}（生成 {chk.get('generated_at')}）+ 妙想互查终审 {gate.get('checked_at', '')}；"
        f"红涨绿跌。仅作候选留痕，不给买卖指令。",
        "",
        f"- 池规模：{chk.get('pool_size', len(p.get('codes') or []))} 只，通过资金复核并标记【保留参与尾盘选股】"
        f"{chk.get('retained_count', 0)} 只；尾盘仅允许在保留标的内筛选，池外及清单后置标的一律不选。",
        f"- 候选权重：【涨停标的】1.0、【炸板试盘标的】0.7（对应池内标记【成功涨停】/【炸板试盘】）；"
        f"炸板票重点看承接，不直接当强势涨停。",
        f"- 板块地位：按板块内部「涨停时间 > 连板高度 > 板块资金强度 > 封板质量」标龙一/龙二/龙三，"
        f"龙一 +5、龙二 +3、龙三 +1 加权；龙头只是相对地位，不等于一定强势。",
        f"- 五维打分（各 20 分，总分 100 后乘标记权重）：主线题材 + 板块资金 + 主力净额 + 量价 + 均线共振。",
        "",
        "## 一、终审放行候选（最多 3 只）", "",
    ]
    if rows:
        lines += ["| 代码 | 名称 | 标记 | 权重 | 板块地位 | 现价 | 涨幅 | 主力净额(万)/占比 | 板块资金分 | 五维总分 | 逻辑 | 风险点 |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            prof = profiles.get(r["code"]) or {}
            fund = r.get("fund") or {}
            ns = r.get("n_shape") or {}
            high, low = r.get("high"), r.get("low")
            close_pos = None
            if high and low and high > low and r.get("price"):
                close_pos = (r["price"] - low) / (high - low)
            quote = {
                "price": r.get("price"), "chg_pct": r.get("change"),
                "amount_wan": r.get("amount_wan"),
                "main_net_wan": r.get("main_net_wan") if r.get("main_net_wan") is not None else fund.get("main_net_wan"),
                "vol_ratio": r.get("volume_ratio"), "close_pos": close_pos,
                "ma_bull": bool(ns.get("ma5_gt_ma20")),
            }
            sig = asp.tail_signal(prof or {"code": r["code"], "name": r.get("name", ""),
                                           "primary_tag": r.get("active_tag") or "成功涨停"},
                                  quote, mainline=ml, sector_fund=r.get("sector_flow"))
            net = sig["main_net_wan"]
            ratio = sig["net_ratio_pct"]
            net_s = f"{net:+,.0f} / {ratio:.2f}%" if (net is not None and ratio is not None) else "未覆盖"
            leader_title = r.get("leader_title") or (leaders.get(r["code"]) or {}).get("title") or "无"
            logic = f"板块地位{leader_title}；" + str(sig["logic"]).replace("|", "／")
            risk = str(r.get("risk_notes") or [])[:1]
            risk = sig["risk"] if isinstance(risk, str) else (sig["risk"] + "；" + "；".join((r.get("risk_notes") or [])[:2]))
            lines.append(
                f"| {r['code']} | {r.get('name', '')} | {sig['tag']} | {sig['tag_weight']:.1f} | "
                f"{leader_title} | {r.get('price') or '—'} | {(f'{r['change']:+.2f}%' if r.get('change') is not None else '—')} | "
                f"{net_s} | {r.get('sector_score') or 0:.1f} | **{sig['total']:.2f}** | "
                f"{logic} | {risk.replace('|', '／')} |")
    else:
        lines.append("- 无放行标的（活股池为空、条件不足或妙想终审 fail-closed，按纪律不硬凑）")
    lines += ["", "## 二、数据缺口与纪律", ""]
    for gap in result.get("data_gaps") or []:
        lines.append(f"- {gap}")
    for gap in (p.get("data_gaps") or []):
        lines.append(f"- 活股池缺口：{gap}")
    lines.append("- 选股宝涨停原因接口 504 不可用，涨停原因以行业/主线题材/概念归因代理，不臆测原始公告原因。")
    lines.append(f"- 终审统计：{gate.get('note', '')}")
    lines += ["", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def verify_archive(as_of: str, save_cache: bool = True) -> Dict[str, Any]:
    """每日/次日验证：核对出票档案的次日溢价与 3~5 日风控模拟，标记资金好看但走坏的标的。"""
    from src.factor.tushare_data import build_panel

    as_of = str(as_of)
    path = ARCHIVE_DIR / f"archive_{as_of}.json"
    arch = _read_json(path)
    if not isinstance(arch, dict) or not arch.get("picks"):
        return {"as_of": as_of, "status": "no_archive", "rows": [], "note": "无当日出票档案"}
    dates = sorted(p.stem for p in PANEL_DIR.glob("*.parquet") if p.stem > as_of)
    if not dates:
        return {"as_of": as_of, "status": "no_future_data", "rows": [],
                "note": "尚无出票后交易日数据，无法验证"}
    panel = build_panel(dates[0], dates[min(4, len(dates) - 1)], verbose=False)
    rows: List[Dict[str, Any]] = []
    for pick in arch["picks"]:
        code = pick["code"]
        df = panel[panel["ts_code"].astype(str).str.startswith(code + ".")].sort_values("trade_date")
        bars = [{"open": _num(r.get("open"), 0), "high": _num(r.get("high"), 0),
                 "low": _num(r.get("low"), 0), "close": _num(r.get("close"), 0)}
                for _, r in df.iterrows()]
        nxt = (bars[0]["close"] - pick["price"]) / pick["price"] * 100.0 if bars and pick.get("price") else None
        sim = simulate_exit(float(pick["price"]), bars)
        rows.append({
            "code": code, "name": pick.get("name", ""), "main_sector": pick.get("main_sector"),
            "sector_score": pick.get("sector_score"), "main_net_wan": pick.get("main_net_wan"),
            "main_net_ratio": pick.get("main_net_ratio"),
            "next_day_pct": round(nxt, 2) if nxt is not None else None,
            "hit_premium": (nxt is not None and nxt > 0),
            "sim": sim,
            "verdict": ("资金好看但走坏" if (nxt is not None and nxt < 0
                                        and (pick.get("sector_score") or 0) >= 60) else
                        "次日实现溢价" if (nxt is not None and nxt > 0) else "次日未溢价"),
        })
    out = {"as_of": as_of, "status": "verified", "verify_dates": dates[:5], "rows": rows,
           "premium_rate": round(sum(1 for r in rows if r["hit_premium"]) / len(rows), 4) if rows else None,
           "bad_flow_rate": round(sum(1 for r in rows if r["verdict"] == "资金好看但走坏") / len(rows), 4) if rows else None,
           "thresholds_snapshot": arch.get("sector_summary", {}).get("thresholds"),
           "weekly_hint": "每周复盘统计次日溢价率与「资金好看但走坏」比例，据此调整本模块资金判定阈值"}
    # 观察池次日成绩：核对「达标但盘面环境不支持」的取舍是否正确
    watch = []
    for w in arch.get("watchlist") or []:
        df = panel[panel["ts_code"].astype(str).str.startswith(str(w["code"]) + ".")].sort_values("trade_date")
        nxt = None
        if not df.empty and w.get("price"):
            nxt = (_num(df.iloc[0].get("close")) - float(w["price"])) / float(w["price"]) * 100.0
        elif not df.empty and len(df) >= 2:
            nxt = (_num(df.iloc[0].get("pct_chg")))
        watch.append({**w, "next_day_pct": round(nxt, 2) if nxt is not None else None})
    out["watchlist"] = watch
    out["judgement_review"] = ej.review_judgement(arch, out)
    if save_cache:
        _write_json(ARCHIVE_DIR / f"verify_{as_of}.json", out)
        lines = [f"# 尾盘资金主线复盘（{as_of}）", "",
                 f"- 验证交易日：{', '.join(dates[:5])}｜档案出票 {len(rows)} 只｜"
                 f"次日溢价率 {out['premium_rate']*100:.1f}%｜资金好看但走坏 {out['bad_flow_rate']*100:.1f}%", "",
                 "| 代码 | 名称 | 取舍分类 | 所属板块 | 板块得分 | 主力净额(万)/占比 | 次日涨跌 | 风控模拟 | 结论 |",
                 "|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            net = f"{r['main_net_wan']:+,.0f} / {(r['main_net_ratio'] or 0)*100:.2f}%" if r["main_net_wan"] is not None else "未覆盖"
            pick = next((p for p in arch["picks"] if p["code"] == r["code"]), {})
            label = pick.get("decision_label") or ej.DECISION_LABELS[ej.DECISION_STANDARD]
            lines.append(f"| {r['code']} | {r['name']} | {label} | {r['main_sector']} | {r['sector_score'] or 0:.1f} | "
                         f"{net} | {r['next_day_pct']:+.2f}% | "
                         f"{r['sim']['realized_pct']:+.2f}%（{r['sim']['exit_reason']}） | {r['verdict']} |")
        jr = out["judgement_review"]
        std_rate = f"{jr['standard_premium_rate']*100:.1f}%" if jr["standard_premium_rate"] is not None else "待验证"
        rel_rate = f"{jr['relaxed_premium_rate']*100:.1f}%" if jr["relaxed_premium_rate"] is not None else "待验证"
        lines += ["", "## 取舍手感复盘（哪些地方没有死套规则、取舍是否正确）", "",
                  f"- 标准完全吻合 {jr['standard_count']} 只（次日溢价率 {std_rate}）｜"
                  f"动态权衡择优 {jr['relaxed_count']} 只（次日溢价率 {rel_rate}）｜"
                  f"观察池 {jr['watchlist_count']} 只｜红线剔除 {jr['redline_count']} 只"]
        for note in jr["flexible_notes"]:
            lines.append(f"- {note}")
        for hint in jr["hand_feel_hints"]:
            lines.append(f"- 手感改进：{hint}")
        lines += ["", f"- 阈值建议：{out['weekly_hint']}", "", f"> {DISCLAIMER}", ""]
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUTPUT_DIR / f"尾盘资金复盘_{as_of}.md").write_text("\n".join(lines), encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="尾盘资金主线 + N 字结构选股（14:30 集中出票，最多 3 只）")
    ap.add_argument("--as-of", required=True, help="交易日 YYYYMMDD")
    ap.add_argument("--top-n", type=int, default=MAX_PICKS)
    ap.add_argument("--verify", action="store_true", help="仅对历史出票档案做次日/3~5 日验证复盘")
    ap.add_argument("--no-cache", action="store_true")
    args = ap.parse_args()
    if args.verify:
        res = verify_archive(args.as_of, save_cache=not args.no_cache)
        print(f"尾盘档案验证｜{args.as_of}｜状态 {res['status']}｜溢价率 {res.get('premium_rate')}")
        return
    res = pick_endday_flow(args.as_of, args.top_n, save_cache=not args.no_cache)
    if not args.no_cache:
        _persist_run_artifacts(res)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"尾盘选股推票_{args.as_of}.md"
    (OUTPUT_DIR / fname).write_text(render_report(res), encoding="utf-8")
    from src.strategy import active_stock_pool as asp
    (OUTPUT_DIR / f"尾盘候选清单_{args.as_of}.md").write_text(
        render_tail_candidates(res, asp.load_pool(args.as_of)), encoding="utf-8")
    gate = res.get("final_gate") or {}
    print(f"尾盘资金主线选股｜{args.as_of}｜总池 {res.get('pre_pool_size', 0)}｜"
          f"终审前 {len(res.get('pre_gate_results') or [])}｜放行 {len(res.get('results') or [])}｜"
          f"拦截 {len(gate.get('blocked') or [])}｜妙想调用 {res.get('mx_calls', 0)} 次｜"
          f"报告 output/{fname}")


if __name__ == "__main__":
    main()
