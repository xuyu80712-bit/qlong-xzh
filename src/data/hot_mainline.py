"""热点主线数据引擎（移植自根目录 `热点主线.html`，与之共用口径与评分体系）。

上游数据源（按优先级与降级链路）：
  1. 选股宝涨停池 flash-api.xuangubao.com.cn：实时/历史涨停+炸板，含题材归因、
     涨停原因、几日几板、封单额与首次封板时间；不可用时降级到东财涨停池。
  2. 东财涨停池 push2ex.eastmoney.com/getTopicZTPool：含连板天数 lbc、封单 fund、
     首次封板 fbt、行业 hybk、换手 hs、价格 p、涨幅 zdp（支持历史日期）。
  3. 东财概念板块行情 push2delay2/push2/push2delay：f62 主力净额、f104/f105 涨跌家数、
     f128/f136 领涨股与涨幅（分页拉全，过滤「昨日」类板块）。
  4. 东财题材 emcfgdata.eastmoney.com/api/themeInvest/getThemeList：hotValue/hotRank、
     fex3 涨停家数、代表股（POST，只做热度富化，不替代主口径）。

主线评分沿用 HTML 中的 100 分体系（源自「主线.py」）：
  涨停梯队 25 + 资金持续性 20 + 抗跌独立性 15 + 赚钱广度 10 + 人工逻辑 0~30；
  ≥80 核心主线 / ≥70 主线候选 / ≥50 支线题材 / <50 脉冲一日游。
题材口径评分：涨停家数 55 + 龙头涨幅 25 + 热度值 20。

边界：只读数据层，只产出主线评分与题材归因快照，不干预 gain4_pick.py 与
14:30 `endday_flow` 核心打分/门槛；不编造任何未覆盖字段，缺口如实标注。
"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.data.trading_calendar import is_trading_day

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = ROOT / "var" / "hot_mainline"
DASHBOARD_PATH = ROOT / "热点主线.html"

HOST_PUSH = [
    "https://push2delay2.eastmoney.com",
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
]
U_XU = "https://flash-api.xuangubao.com.cn/api/pool/detail"
U_ZTPOOL = "https://push2ex.eastmoney.com/getTopicZTPool"
U_THEME = "https://emcfgdata.eastmoney.com/api/themeInvest/"
UT_ZT = "7eea3edcaed734bea9cbfc24409ed989"
F_BOARD = "m:90+t:3+f:!50"
F_IND = "m:90+t:2"
BOARD_FIELDS = "f12,f14,f2,f3,f62,f104,f105,f128,f136,f140"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
DEFAULT_HEADERS = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}

# 选股宝板块名 → 东财概念板块名别名（与 HTML attachEmToXu 保持一致）
ALIAS: Dict[str, List[str]] = {
    "光通信": ["光通信模块", "CPO概念", "光通信"],
    "国产芯片": ["国产芯片", "半导体概念", "芯片概念"],
    "PCB板": ["PCB", "PCB概念", "印制电路板"],
    "机器人": ["机器人概念", "虚拟机器人", "机器人"],
    "被动元件": ["被动元件概念", "被动元件"],
    "云计算数据中心": ["数据中心", "云计算"],
    "军工": ["军工", "航天航空", "国防军工"],
    "新能源汽车": ["新能源汽车", "汽车整车"],
    "锂电池": ["锂电池", "锂电"],
    "智能电网": ["智能电网", "特高压"],
    "大消费": ["新消费", "消费风格", "零售概念", "文娱消费"],
    "医药": ["医药医疗风格", "化学制药", "生物医药"],
    "大农业": ["农业种植", "生态农业", "农牧饲渔"],
    "房地产": ["金融地产风格", "房地产开发"],
    "网络安全": ["网络安全", "数据安全"],
    "风电": ["风能", "电网概念"],
    "人工智能大模型": ["人工智能", "AI智能体", "AIGC概念"],
    "液冷服务器": ["液冷服务器", "液冷概念"],
    "航天": ["航天航空", "商业航天"],
    "固态电池": ["固态电池"],
    "培育钻石": ["培育钻石"],
    "黄酒": ["酿酒概念", "白酒"],
    "大金融": ["券商概念", "参股券商", "参股银行", "互联网金融"],
}

# 进程内选股宝可用性缓存：实测 504 时避免每轮都空等超时
_XU_AVAILABLE: Optional[bool] = None


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _pad2(n: int) -> str:
    return f"{n:02d}"


def ymd(d: datetime) -> str:
    return f"{d.year}-{_pad2(d.month)}-{_pad2(d.day)}"


def ymd8(d: datetime) -> str:
    return f"{d.year}{_pad2(d.month)}{_pad2(d.day)}"


def recent_trading_days(end_date: str, n: int) -> List[str]:
    """向前取 n 个工作日（节假日由接口空数据自然跳过，与 HTML 一致）。"""
    out: List[str] = []
    d = datetime.strptime(end_date, "%Y-%m-%d")
    for _ in range(n * 2 + 8):
        if len(out) >= n:
            break
        if d.weekday() < 5:
            out.append(ymd(d))
        d -= timedelta(days=1)
    return out


def _get_json(url: str, timeout: float = 12.0) -> Any:
    r = httpx.get(url, timeout=timeout, headers=DEFAULT_HEADERS)
    r.raise_for_status()
    return r.json()


def _fmt_time(ts: Any) -> str:
    """东财 fbt 形如 92500 / 130512 → 09:25 / 13:05。"""
    s = str(int(_num(ts))) if ts is not None else ""
    if len(s) < 4:
        return ""
    s = s.zfill(6)
    return f"{s[:2]}:{s[2:4]}"


def _norm_xu_item(item: Dict[str, Any], date: str) -> Dict[str, Any]:
    code = str(item.get("symbol") or "")[:6]
    sr = item.get("surge_reason") or {}
    plates = sr.get("related_plates") or []
    boards = [str(p.get("plate_name") or "").strip() for p in plates]
    boards = [b for b in boards if b]
    return {
        "code": code,
        "name": str(item.get("stock_chi_name") or ""),
        "date": date,
        "change": _num(item.get("change_percent")) * 100.0,
        "lu_days": int(_num(item.get("limit_up_days"))),
        "mdBoards": int(_num(item.get("m_days_n_boards_boards"))),
        "firstLuStr": _fmt_time(item.get("first_limit_up")) if isinstance(item.get("first_limit_up"), (int, float)) else "",
        "lockAmount": f"{(_num(item.get('non_restricted_capital')) * _num(item.get('buy_lock_volume_ratio'))) / 1e8:.2f}",
        "turnover": _num(item.get("turnover_ratio")) * 100.0,
        "price": _num(item.get("price")),
        "boards": boards,
        "boardStr": "、".join(boards),
        "stockReason": str(sr.get("stock_reason") or ""),
        "plateReason": str((plates[0].get("plate_reason") or "") if plates else ""),
        "plateReasonsAll": "\n".join(
            f"【{p.get('plate_name') or ''}】{p.get('plate_reason') or '—'}" for p in plates
        ),
        "isBroken": int(_num(item.get("limit_up_days"))) == 0,
    }


def _fetch_xu_pool(date: Optional[str]) -> Optional[Dict[str, Any]]:
    """选股宝涨停池（含题材归因）；不可达返回 None 由调用方降级。"""
    global _XU_AVAILABLE
    if _XU_AVAILABLE is False:
        return None
    q = U_XU + "?pool_name=limit_up" + (f"&date={date}" if date else "")
    try:
        r = httpx.get(q, timeout=8.0, headers=DEFAULT_HEADERS)
        r.raise_for_status()
        j = r.json()
        if not isinstance(j.get("data"), list):
            raise ValueError("选股宝 data 非列表")
        _XU_AVAILABLE = True
        return j
    except Exception:
        _XU_AVAILABLE = False
        return None


def fetch_limitup_pool(date: str, use_xu: bool = True) -> Dict[str, Any]:
    """取某日涨停池；选股宝优先（题材归因更完整），失败自动降级东财涨停池。

    返回 {date, counts, stocks, raw, source, em_only}
    """
    live = date in ("live", "", None)
    if use_xu:
        xu = _fetch_xu_pool(None if live else date)
        if xu is not None:
            stocks: List[Dict[str, Any]] = []
            counts: Dict[str, int] = defaultdict(int)
            for kind, flag in (("limit_up", False), ("limit_up_broken", True)):
                if kind == "limit_up_broken":
                    q = U_XU + "?pool_name=limit_up_broken" + ("" if live else f"&date={date}")
                    try:
                        b = httpx.get(q, timeout=8.0, headers=DEFAULT_HEADERS).json()
                    except Exception:
                        b = None
                else:
                    b = xu
                for it in ((b or {}).get("data") or []):
                    code = str(it.get("symbol") or "")[:6]
                    name = str(it.get("stock_chi_name") or "")
                    if "ST" in name or not code or code[0] in ("4", "8", "9"):
                        continue
                    s = _norm_xu_item(it, date)
                    s["isBroken"] = s["isBroken"] or flag
                    stocks.append(s)
                    for bname in s["boards"]:
                        counts[bname] += 1
            if stocks:
                return {"date": date, "counts": dict(counts), "stocks": stocks,
                        "raw": len(xu.get("data") or []), "source": "选股宝涨停池", "em_only": False}

    dt = ymd8(datetime.now()) if live else str(date).replace("-", "")
    q = (f"{U_ZTPOOL}?ut={UT_ZT}&dpt=wz.ztzt&Pageindex=0&pagesize=800"
         f"&sort=fbt%3Aasc&date={dt}")
    j = _get_json(q, 15.0)
    pool = ((j.get("data") or {}).get("pool")) or []
    counts = defaultdict(int)
    stocks = []
    for it in pool:
        code = str(it.get("c") or "")
        name = str(it.get("n") or "")
        if "ST" in name or not code:
            continue
        bk = str(it.get("hybk") or "").strip()
        if not bk or bk == "其他":
            continue
        lb = int(_num(it.get("lbc")) or 1)
        stocks.append({
            "code": code, "name": name, "date": date,
            "change": _num(it.get("zdp")),
            "lu_days": lb, "mdBoards": lb,
            "firstLuStr": _fmt_time(it.get("fbt")),
            "lockAmount": f"{_num(it.get('fund')) / 1e8:.2f}" if it.get("fund") else "",
            "turnover": _num(it.get("hs")),
            "price": _num(it.get("p")) / 1000.0,
            "boards": [bk], "boardStr": bk,
            "stockReason": "", "plateReason": "", "plateReasonsAll": "",
            "isBroken": False, "em_only": True,
        })
        counts[bk] += 1
    return {"date": date, "counts": dict(counts), "stocks": stocks,
            "raw": len(pool), "source": "东财涨停池(push2ex)", "em_only": True}


def fetch_em_boards(fs: str = F_BOARD, kind: str = "concept") -> List[Dict[str, Any]]:
    """分页拉全东财概念/行业板块实时行情（f62 主力净额、涨跌家数、领涨股）。"""
    all_rows: List[Dict[str, Any]] = []
    pn, total = 1, 1
    last_err: Optional[Exception] = None
    while len(all_rows) < total and pn <= 8:
        q = (f"/api/qt/clist/get?pn={pn}&pz=100&po=1&np=1&fltt=2&invt=2"
             f"&fid=f3&fs={fs}&fields={BOARD_FIELDS}")
        j = None
        for base in HOST_PUSH:
            try:
                j = _get_json(base + q, 12.0)
                if j and j.get("data") is not None:
                    break
                j = None
            except Exception as e:  # noqa: BLE001
                last_err = e
        if not j:
            break
        diff = ((j.get("data") or {}).get("diff")) or []
        total = int(_num((j.get("data") or {}).get("total"))) or len(all_rows) + len(diff)
        all_rows.extend(diff)
        if not diff:
            break
        pn += 1
    if not all_rows and last_err is not None:
        raise last_err
    out: List[Dict[str, Any]] = []
    for d in all_rows:
        name = str(d.get("f14") or "")
        if not name or "昨日" in name:
            continue
        out.append({
            "code": str(d.get("f12") or ""), "name": name,
            "change": _num(d.get("f3")), "flow": _num(d.get("f62")),
            "up": int(_num(d.get("f104"))), "down": int(_num(d.get("f105"))),
            "lead": str(d.get("f128") or ""), "leadChg": _num(d.get("f136")),
            "leadCode": str(d.get("f140") or ""), "kind": kind,
        })
    return out


def fetch_all_boards() -> List[Dict[str, Any]]:
    """概念板块 + 行业板块合并（行业板块用于对齐东财涨停池 hybk 简称）。"""
    out: List[Dict[str, Any]] = []
    errors: List[str] = []
    for fs, kind in ((F_BOARD, "concept"), (F_IND, "industry")):
        try:
            out.extend(fetch_em_boards(fs, kind))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{kind}:{type(e).__name__}")
    if not out and errors:
        raise RuntimeError("；".join(errors))
    return out


def fetch_themes(page_size: int = 300) -> List[Dict[str, Any]]:
    """东财母版题材热度榜（POST，hotValue/hotRank/fex3 涨停家数）。"""
    body = {
        "args": {"pageSize": page_size, "pageNum": 1, "sort": -1},
        "client": "web", "clientVersion": "8.3", "clientType": "cfw",
        "randomCode": "QMvrYSV2BSS4uDmf", "timestamp": int(datetime.now().timestamp() * 1000),
    }
    r = httpx.post(U_THEME + "getThemeList", json=body, timeout=12.0,
                   headers={**DEFAULT_HEADERS, "Content-Type": "application/json;charset=UTF-8"})
    r.raise_for_status()
    j = r.json()
    raw = ((j.get("data") or {}).get("list")) or []
    out: List[Dict[str, Any]] = []
    seen = set()
    for t in raw:
        name = str(t.get("themeName") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({
            "src": "theme", "code": str(t.get("themeCode") or ""), "name": name,
            "change": _num(t.get("f3")), "hotValue": _num(t.get("hotValue")),
            "hotRank": int(_num(t.get("hotRank"))), "limitup": int(_num(t.get("fex3"))),
            "fex5": _num(t.get("fex5")), "lead": str(t.get("securityName") or ""),
            "leadCode": str(t.get("securityCode") or ""),
            "leadChg": _num(t.get("f3")),
        })
    return out


# ---------------------------------------------------------------- 纯函数评分体系
def calc_lianban(plate: str, daily: List[Dict[str, Any]]) -> int:
    codes = set()
    for d in daily:
        for s in d.get("stocks") or []:
            if plate in (s.get("boards") or []):
                b = s.get("mdBoards") or s.get("lu_days") or 0
                if b >= 2:
                    codes.add(s.get("code"))
    return len(codes)


def calc_max_board(plate: str, daily: List[Dict[str, Any]]) -> int:
    m = 0
    for d in daily:
        for s in d.get("stocks") or []:
            if plate in (s.get("boards") or []):
                b = s.get("mdBoards") or s.get("lu_days") or 0
                m = max(m, b)
    return m


def get_plate_reason(plate: str, daily: List[Dict[str, Any]]) -> str:
    for d in daily:
        for s in d.get("stocks") or []:
            if plate in (s.get("boards") or []) and str(s.get("plateReason") or "").strip():
                return str(s["plateReason"]).strip()
    return ""


def build_xu_plates(daily: List[Dict[str, Any]], board_counts: Dict[str, int],
                    ml_thr: int = 10, ml_mode: str = "all") -> List[Dict[str, Any]]:
    """按选股宝/东财涨停池口径构建题材板块排行与主线判定。"""
    n = len(daily)
    out: List[Dict[str, Any]] = []
    for name, total in board_counts.items():
        if not name or name.strip() in ("", "其他", "ST股"):
            continue
        counts = [int((d.get("counts") or {}).get(name) or 0) for d in daily]
        hit = sum(1 for c in counts if c >= ml_thr)
        mainline, near = False, False
        if n >= 2:
            if ml_mode == "all":
                mainline = all(c >= ml_thr for c in counts)
            elif ml_mode == "avg":
                mainline = (sum(counts) / n) >= ml_thr
            else:
                mainline = hit >= max(1, math.ceil(n * 0.6))
            near = not mainline and hit >= 1 and hit >= max(1, math.ceil(n * 0.4))
        out.append({
            "src": "radar", "name": name, "total": int(total), "counts": counts,
            "hit": hit, "mainline": mainline, "near": near,
            "lianban": calc_lianban(name, daily), "maxBoard": calc_max_board(name, daily),
            "reason": get_plate_reason(name, daily),
            "strength": 0, "rating": "—",
            "emCode": "", "emName": "", "change": 0.0, "flow": 0.0,
            "up": 0, "down": 0, "lead": "", "leadChg": 0.0,
        })
    out.sort(key=lambda x: -x["total"])
    return out


def score_board(b: Dict[str, Any], n_days: int, no_td: bool = False,
                logic: float = 0.0) -> Dict[str, Any]:
    """100 分板块强度：梯队 25 + 资金 20 + 独立性 15 + 广度 10 + 逻辑 30。"""
    n = max(1, n_days)
    td = 2
    if not no_td:
        lu_cnt = round(_num(b.get("total")) / n)
        if lu_cnt >= 8:
            td = 25
        elif lu_cnt >= 4:
            td = 16
        elif lu_cnt >= 1:
            td = 7
    flow = _num(b.get("flow"))
    fund = 20 if flow > 3e8 else (15 if flow > 1e8 else (10 if flow > 0 else (4 if flow > -1e8 else 1)))
    chg = _num(b.get("change"))
    indep = 15 if chg >= 4 else (11 if chg >= 2 else (8 if chg > 0 else 3))
    tot = _num(b.get("up")) + _num(b.get("down"))
    ratio = _num(b.get("up")) / tot if tot > 0 else 0.0
    breadth = 10 if ratio > 0.6 else (6 if ratio >= 0.4 else 2)
    logic = max(0.0, min(30.0, _num(logic)))
    total = (round((fund + indep + breadth) / 45 * 70) + logic if no_td
             else td + fund + indep + breadth + logic)
    total = max(0, min(100, int(total)))
    rating = "【核心主线】" if total >= 80 else (
        "【主线候选】" if total >= 70 else ("【支线题材】" if total >= 50 else "【脉冲一日游】"))
    return {"total": total, "rating": rating,
            "parts": {"td": "—" if no_td else td, "fund": fund,
                      "indep": indep, "breadth": breadth, "logic": logic}}


def score_theme(t: Dict[str, Any], max_hot: float, em_dict: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """题材口径评分：涨停家数 55 + 龙头涨幅 25 + 热度值 20。"""
    lu = min(_num(t.get("limitup")), 20)
    ch = min(max(_num(t.get("change")), 0.0), 20)
    hot = min(_num(t.get("hotValue")), max_hot) if max_hot > 0 else 0.0
    s = int(round(lu / 20 * 55 + ch / 20 * 25 + (hot / max_hot * 20 if max_hot > 0 else 0)))
    s = max(0, min(100, s))
    em = em_dict.get(t.get("name") or "")
    return {
        "strength": s,
        "rating": "核心主线" if s >= 80 else ("主线候选" if s >= 70 else
                                         ("支线题材" if s >= 50 else "脉冲一日游")),
        "emCode": em.get("code") if em else "", "emName": em.get("name") if em else "",
        "flow": em.get("flow", 0.0) if em else 0.0,
        "up": em.get("up", 0) if em else 0, "down": em.get("down", 0) if em else 0,
    }


def match_em_board(name: str, boards: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """把涨停池板块名（含东财 hybk 简称）对齐到东财概念/行业行情。

    优先级：精确 > ALIAS > 子串包含（排除「其他」前缀）> 短简称前缀近似（长度差 ≤2）。
    """
    if not name or not boards:
        return None
    by_name = {b["name"]: b for b in boards}
    if name in by_name:
        return by_name[name]
    for a in ALIAS.get(name, []):
        if a in by_name:
            return by_name[a]
    cands = [b for b in boards
             if (name in b["name"] or b["name"] in name) and not b["name"].startswith("其他")]
    if cands:
        return sorted(cands, key=lambda x: len(x["name"]))[0]
    for b in boards:
        if b["name"].startswith("其他"):
            continue
        common = 0
        for c1, c2 in zip(name, b["name"]):
            if c1 != c2:
                break
            common += 1
        if common >= 3 and abs(len(name) - len(b["name"])) <= 2:
            return b
    return None


def attach_em_to_xu(xu_plates: List[Dict[str, Any]], boards: List[Dict[str, Any]],
                    n_days: int, logic_map: Optional[Dict[str, float]] = None) -> None:
    """把东财概念/行业行情挂到涨停池板块上并计算强度（原地更新，口径不变）。"""
    if not boards or not xu_plates:
        for p in xu_plates:
            sc = score_board(p, n_days, no_td=True,
                             logic=(logic_map or {}).get(p["name"], 0.0))
            p.update({"strength": sc["total"], "rating": sc["rating"], "parts": sc["parts"]})
        return
    for p in xu_plates:
        m = match_em_board(p["name"], boards)
        if m:
            for k in ("code", "name", "change", "flow", "up", "down", "lead", "leadChg"):
                p["emCode" if k == "code" else ("emName" if k == "name" else k)] = m[k]
        sc = score_board(p, n_days, no_td=False,
                         logic=(logic_map or {}).get(p["name"], 0.0))
        p.update({"strength": sc["total"], "rating": sc["rating"], "parts": sc["parts"]})


def build_em_plates(boards: List[Dict[str, Any]], xu_plates: List[Dict[str, Any]],
                    n_days: int) -> List[Dict[str, Any]]:
    by_code = {p["emCode"]: p for p in xu_plates if p.get("emCode")}
    out = []
    for b in boards:
        o = dict(b)
        x = by_code.get(b["code"])
        if x:
            o.update({"xuName": x["name"], "total": x["total"], "counts": x["counts"],
                      "hit": x["hit"], "mainline": x["mainline"], "near": x["near"],
                      "lianban": x["lianban"], "maxBoard": x["maxBoard"],
                      "reason": x["reason"], "noTd": False})
            sc = score_board(o, n_days, no_td=False)
        else:
            o.update({"xuName": "", "total": 0, "counts": [], "hit": 0,
                      "mainline": False, "near": False, "lianban": 0,
                      "maxBoard": 0, "reason": "", "noTd": True})
            sc = score_board(o, n_days, no_td=True)
        o.update({"strength": sc["total"], "rating": sc["rating"], "parts": sc["parts"]})
        out.append(o)
    return out


def _build_stock_mainline(daily: List[Dict[str, Any]], xu_plates: List[Dict[str, Any]],
                          themes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """个股代码 → 归属题材/板块 + 主线强度 + 热度值，供 09:30 三选接入。"""
    plate_by_name = {p["name"]: p for p in xu_plates}
    theme_by_name = {t["name"]: t for t in themes}
    stock_map: Dict[str, Dict[str, Any]] = {}
    for d in daily:
        for s in d.get("stocks") or []:
            code = s.get("code")
            if not code:
                continue
            entry = stock_map.setdefault(code, {
                "code": code, "name": s.get("name") or "", "boards": [],
                "plates": [], "best_strength": 0, "best_rating": "—",
                "mainline": False, "hot_value": 0.0, "hot_rank": 0,
                "stockReason": "", "plateReason": "", "lu_days": s.get("lu_days"),
            })
            for b in s.get("boards") or []:
                if b and b not in entry["boards"]:
                    entry["boards"].append(b)
                p = plate_by_name.get(b)
                if p and b not in [x["name"] for x in entry["plates"]]:
                    entry["plates"].append({
                        "name": b, "strength": p["strength"], "rating": p["rating"],
                        "mainline": p["mainline"], "total": p["total"],
                        "emCode": p.get("emCode", ""),
                    })
                t = theme_by_name.get(b)
                if t:
                    entry["hot_value"] = max(entry["hot_value"], t.get("hotValue") or 0.0)
                    entry["hot_rank"] = min(entry["hot_rank"] or 99999, t.get("hotRank") or 99999)
            if not entry["stockReason"] and s.get("stockReason"):
                entry["stockReason"] = s["stockReason"]
            if not entry["plateReason"] and s.get("plateReason"):
                entry["plateReason"] = s["plateReason"]
    for entry in stock_map.values():
        best = max((p["strength"] for p in entry["plates"]), default=0)
        entry["best_strength"] = best
        entry["best_rating"] = next((p["rating"] for p in entry["plates"]
                                     if p["strength"] == best), "—")
        entry["mainline"] = bool(best >= 70 or any(p["mainline"] for p in entry["plates"]))
        if entry["hot_rank"] == 99999:
            entry["hot_rank"] = 0
    return stock_map


def build_snapshot(as_of: Optional[str] = None, n_days: int = 5,
                   ml_thr: int = 10, ml_mode: str = "all",
                   use_xu: bool = True, save: bool = True) -> Dict[str, Any]:
    """抓取近 N 个交易日并生成完整热点主线快照。"""
    now = datetime.now()
    day = str(as_of or ymd(now))
    trading = is_trading_day(day.replace("-", ""))
    if trading is False:
        return {"status": "not_trading_day", "date": day}
    days = recent_trading_days(day, n_days + 2)
    daily: List[Dict[str, Any]] = []
    gaps: List[str] = []
    xu_hits = 0
    for d in days:
        if len(daily) >= n_days:
            break
        try:
            one = fetch_limitup_pool(d, use_xu=use_xu)
            if one["raw"] > 0 or one["stocks"]:
                one["date"] = d
                for s in one["stocks"]:
                    s["date"] = d
                daily.append(one)
                xu_hits += 0 if one["em_only"] else 1
        except Exception as e:  # noqa: BLE001
            gaps.append(f"{d} 涨停池取数失败：{type(e).__name__}")
    if not daily:
        return {"status": "empty", "date": day, "gaps": gaps,
                "note": "近 N 日涨停池均无数据，未生成主线快照"}
    if xu_hits == 0:
        gaps.append("选股宝涨停池不可用，已降级东财 push2ex（行业板块口径，无题材归因与涨停原因）")

    board_counts: Dict[str, int] = defaultdict(int)
    for d in daily:
        for k, v in (d.get("counts") or {}).items():
            board_counts[k] += int(v)

    boards: List[Dict[str, Any]] = []
    try:
        boards = fetch_all_boards()
    except Exception as e:  # noqa: BLE001
        gaps.append(f"东财板块行情失败：{type(e).__name__}（主线评分降级为无资金/广度口径）")
    themes: List[Dict[str, Any]] = []
    try:
        themes = fetch_themes()
    except Exception as e:  # noqa: BLE001
        gaps.append(f"东财题材热度接口失败：{type(e).__name__}（题材热度记 0）")

    xu_plates = build_xu_plates(daily, board_counts, ml_thr=ml_thr, ml_mode=ml_mode)
    attach_em_to_xu(xu_plates, boards, len(daily))
    em_plates = build_em_plates([b for b in boards if b.get("kind") != "industry"],
                                xu_plates, len(daily))
    max_hot = max((t.get("hotValue") or 0.0 for t in themes), default=0.0)
    em_dict = {b["name"]: b for b in boards}
    for t in themes:
        sc = score_theme(t, max_hot, em_dict)
        t.update(sc)
    stock_mainline = _build_stock_mainline(daily, xu_plates, themes)

    snapshot = {
        "status": "ok", "version": "v1.0", "date": day,
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "trading_day_verified": trading is True,
        "n_days": len(daily), "ml_thr": ml_thr, "ml_mode": ml_mode,
        "source": {
            "limitup": "选股宝涨停池" if xu_hits else "东财涨停池(push2ex)",
            "boards": "东财概念板块(push2delay2/push2)",
            "themes": "东财题材热度(emcfgdata getThemeList)",
            "scoring": "热点主线.html 100 分体系（梯队25+资金20+独立性15+广度10+逻辑30）",
            "dashboard": str(DASHBOARD_PATH),
        },
        "data_gaps": gaps,
        "daily": daily, "board_counts": dict(board_counts),
        "xu_plates": xu_plates, "em_plates": em_plates, "themes": themes,
        "mainline_count": sum(1 for p in xu_plates if p["strength"] >= 70),
        "stock_mainline": stock_mainline,
    }
    if save:
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        compact = day.replace("-", "")
        path = SNAPSHOT_DIR / f"hot_mainline_{compact}.json"
        path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str),
                        encoding="utf-8")
        (SNAPSHOT_DIR / "latest.json").write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        snapshot["snapshot_path"] = str(path)
    return snapshot


def load_snapshot(as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if as_of:
        p = SNAPSHOT_DIR / f"hot_mainline_{str(as_of).replace('-', '')}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    p = SNAPSHOT_DIR / "latest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def mainline_heat_for(codes: List[str], snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """按股票代码取主线热度上下文；未覆盖的代码返回空 dict。"""
    sn = snapshot or load_snapshot()
    if not sn:
        return {}
    sm = sn.get("stock_mainline") or {}
    return {c: sm[c] for c in codes if c in sm}


def main() -> None:
    ap = argparse.ArgumentParser(description="热点主线数据引擎（接入 热点主线.html 口径）")
    ap.add_argument("--as-of", default=None, help="交易日 YYYY-MM-DD（默认今天）")
    ap.add_argument("--days", type=int, default=5, help="回溯交易日数，默认 5")
    ap.add_argument("--ml-thr", type=int, default=10, help="主线涨停家数阈值，默认 10")
    ap.add_argument("--no-xu", action="store_true", help="跳过选股宝，直接用东财涨停池")
    ap.add_argument("--no-save", action="store_true", help="不落盘")
    args = ap.parse_args()
    res = build_snapshot(args.as_of, n_days=args.days, ml_thr=args.ml_thr,
                         use_xu=not args.no_xu, save=not args.no_save)
    if res.get("status") != "ok":
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    print(json.dumps({
        "status": "ok", "date": res["date"], "generated_at": res["generated_at"],
        "n_days": res["n_days"], "source": res["source"],
        "mainline_count": res["mainline_count"],
        "daily_limitup": [{"date": d["date"], "count": len(d["stocks"]), "source": d["source"]}
                          for d in res["daily"]],
        "top_plates": [{"name": p["name"], "strength": p["strength"], "rating": p["rating"],
                        "total": p["total"], "flow_yi": round(p["flow"] / 1e8, 2)}
                       for p in sorted(res["xu_plates"], key=lambda x: -x["strength"])[:10]],
        "top_themes": [{"name": t["name"], "strength": t["strength"],
                        "hotValue": t["hotValue"], "limitup": t["limitup"]}
                       for t in sorted(res["themes"], key=lambda x: -x["strength"])[:8]],
        "data_gaps": res["data_gaps"], "snapshot_path": res.get("snapshot_path"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
