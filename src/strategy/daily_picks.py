"""每日选股归档：把当日按大盘情绪、8 条件技术形态与尾盘选股选出的股票落盘并供 UI 展示。

落盘位置：var/daily_picks/<YYYY-MM-DD>.json（gitignored）。
口径：
- 选股来源为大盘情绪智能选股（emotion_picker）、8 条件技术形态选股（tech_picker）与尾盘选股（endday_picker）；
- 同一代码在多种方法同时命中时合并方法标签，去重保留更完整字段；
- 主力净额原始单位为元，展示字段统一折算为万元并显式标注；
- 所有记录保留 as_of、来源、价格区间、冷门排除与免责声明，不编造数据。
"""
import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

DAILY_DIR = os.path.join("var", "daily_picks")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DISCLAIMER = "本结果由量化规则自动生成，仅供研究参考，不构成投资建议；请以交易所实时行情与公告为准。"


def _read_json(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def _fmt_inflow_wan(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        return round(float(v) / 1e4, 2)
    except (TypeError, ValueError):
        return None


def _pick_reason(method: str, r: Dict[str, Any], context: Dict[str, Any]) -> str:
    inflow = _fmt_inflow_wan(r.get("net_inflow"))
    inflow_txt = f"主力净流入 {inflow:+.2f} 万" if inflow is not None else "主力净流入为正"
    if method == "smart":
        theme = r.get("theme") or "主线"
        label = context.get("regime_label") or "大盘情绪"
        score = context.get("market_score")
        score_txt = f"{score} 分" if score is not None else "—"
        return f"{label}（{score_txt}）· {theme}资金跟随 · {inflow_txt}"
    if method == "endday":
        summary = r.get("matched_summary") or "尾盘选股"
        return f"尾盘选股 {summary}"
    summary = r.get("matched_summary") or "8 条件技术形态"
    return f"8 条件技术形态 {summary} · {inflow_txt}"


def _merge_picks(smart: Dict[str, Any], tech: Dict[str, Any],
                 endday: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}

    def add(method: str, r: Dict[str, Any], context: Dict[str, Any]) -> None:
        code = str(r.get("code") or "").strip()
        if not code:
            return
        entry = merged.setdefault(code, {
            "code": code,
            "name": r.get("name") or "",
            "price": r.get("price"),
            "change": r.get("change"),
            "net_inflow_wan": _fmt_inflow_wan(r.get("net_inflow")),
            "turnover": r.get("turnover"),
            "volume_ratio": r.get("volume_ratio"),
            "float_mv": r.get("float_mv"),
            "volume": r.get("volume"),
            "sector": r.get("sector") or "",
            "theme": r.get("theme") or "",
            "matched_summary": r.get("matched_summary") or "",
            "price_volume_tag": r.get("price_volume_tag") or "",
            "methods": [],
            "reasons": [],
        })
        for k, v in r.items():
            if entry.get(k) in (None, "", []) and v not in (None, "", []):
                entry[k] = v
        if method not in entry["methods"]:
            entry["methods"].append(method)
        reason = _pick_reason(method, r, context)
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)

    for r in smart.get("results") or []:
        add("smart", r, smart)
    for r in tech.get("results") or []:
        add("tech", r, tech)
    for r in (endday or {}).get("results") or []:
        add("endday", r, endday or {})
    return list(merged.values())


def save_daily_picks(date: str, smart: Dict[str, Any], tech: Dict[str, Any],
                     endday: Optional[Dict[str, Any]] = None,
                     top_n: int = 3, price_min: float = 4.0,
                     price_max: float = 15.0) -> Dict[str, Any]:
    """把当日多种选股结果合并落盘；同日重复生成直接覆盖。"""
    if not _DATE_RE.match(str(date)):
        raise ValueError("日期格式须为 YYYY-MM-DD")
    payload = {
        "date": date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of": smart.get("as_of") or tech.get("as_of") or date,
        "price_range": [price_min, price_max],
        "top_n": top_n,
        "exclude_cold": True,
        "market": {
            "score": smart.get("market_score"),
            "status": smart.get("market_status"),
            "regime": smart.get("regime"),
            "regime_label": smart.get("regime_label"),
            "rule_note": smart.get("rule_note"),
            "themes": smart.get("themes") or [],
        },
        "method_summary": {
            "smart": {
                "label": "大盘情绪智能选股",
                "count": len(smart.get("results") or []),
                "candidate_total": smart.get("candidate_total"),
                "errors": smart.get("errors") or [],
            },
            "tech": {
                "label": "8 条件技术形态选股",
                "count": len(tech.get("results") or []),
                "hard_match_total": tech.get("hard_match_total"),
                "shape_match_total": tech.get("shape_match_total"),
                "strict_all_match_total": tech.get("strict_all_match_total"),
                "notes": tech.get("notes") or [],
            },
            "endday": {
                "label": "尾盘选股（14:30）",
                "count": len((endday or {}).get("results") or []),
                "hard_match_total": (endday or {}).get("hard_match_total"),
                "ma_match_total": (endday or {}).get("ma_match_total"),
                "candidate_total": (endday or {}).get("candidate_total"),
                "notes": (endday or {}).get("notes") or [],
                "errors": (endday or {}).get("errors") or [],
            },
        },
        "picks": _merge_picks(smart, tech, endday),
        "sources": ["通达信 tdx_screener", "本地 var/market_reviews.json",
                    "大盘情绪选股 src/strategy/emotion_picker.py",
                    "8 条件技术选股 src/strategy/tech_picker.py",
                    "尾盘选股 src/strategy/endday_picker.py"],
        "disclaimer": DISCLAIMER,
    }
    os.makedirs(DAILY_DIR, exist_ok=True)
    with open(os.path.join(DAILY_DIR, f"{date}.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return payload


def get_daily_picks(date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """读取指定交易日或最近一次每日选股归档。"""
    if date:
        if not _DATE_RE.match(str(date)):
            raise ValueError("日期格式须为 YYYY-MM-DD")
        return _read_json(os.path.join(DAILY_DIR, f"{date}.json"), None)
    dates = list_daily_picks()["dates"]
    if not dates:
        return None
    return _read_json(os.path.join(DAILY_DIR, f"{dates[0]['date']}.json"), None)


def list_daily_picks() -> Dict[str, Any]:
    """已归档交易日列表（新到旧），供 UI 日期切换。"""
    if not os.path.isdir(DAILY_DIR):
        return {"total": 0, "dates": []}
    out = []
    for fn in sorted(os.listdir(DAILY_DIR), reverse=True):
        if not fn.endswith(".json") or not _DATE_RE.match(fn[:-5]):
            continue
        p = _read_json(os.path.join(DAILY_DIR, fn), None)
        if isinstance(p, dict):
            out.append({
                "date": p.get("date") or fn[:-5],
                "generated_at": p.get("generated_at"),
                "as_of": p.get("as_of"),
                "count": len(p.get("picks") or []),
                "regime_label": (p.get("market") or {}).get("regime_label"),
                "market_score": (p.get("market") or {}).get("score"),
            })
    return {"total": len(out), "dates": out}


def generate_daily_picks(date: Optional[str] = None, top_n: int = 3,
                         price_min: float = 4.0, price_max: float = 15.0) -> Dict[str, Any]:
    """执行当日选股并落盘（大盘情绪 + 8 条件技术形态 + 尾盘选股，串行复用上游）。"""
    from src.strategy.emotion_picker import pick_stocks
    from src.strategy.tech_picker import pick_technical_stocks
    from src.strategy.endday_picker import pick_endday_stocks

    n = max(1, min(int(top_n), 20))
    smart = pick_stocks(top_n=n, price_min=price_min, price_max=price_max)
    tech = pick_technical_stocks(top_n=n, price_min=price_min, price_max=price_max)
    try:
        endday = pick_endday_stocks(top_n=n, price_min=price_min, price_max=price_max,
                                    use_active_pool=True)
    except Exception as e:
        # 尾盘选股为增量方法，失败不阻断整体每日选股
        endday = {"results": [], "errors": [f"{type(e).__name__}: {e}"],
                  "notes": [f"尾盘选股失败：{e}"]}
    day = date or smart.get("as_of") or tech.get("as_of") or datetime.now().strftime("%Y-%m-%d")
    return save_daily_picks(day, smart, tech, endday, top_n=n, price_min=price_min, price_max=price_max)
