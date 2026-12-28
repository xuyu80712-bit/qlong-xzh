"""30 日滚动活股池｜板块龙头判定与每日《活股池资金覆盖核对清单》。

固定模板与过滤标准来自老板口径：
1. 仅对池内标的逐项校验，13 个字段齐全，表格严格对齐；
2. 板块内部按「涨停时间先后 > 连板高度 > 板块资金流入强度 > 封板质量」排龙一/龙二/龙三，
   不足 3 只有几只标几只，跨板块不混排，无板块地位填「无」，炸板参与排序但备注烂板风险抬高；
3. 5 日净流入与连续流入天数来自 Tushare moneyflow 近 5 个交易日全市场大单+超大单净额（万元，
   与东财 f62 口径交叉一致），量能健康来自本地日线成交额/换手率，主线匹配来自热点主线快照与板块资金；
4. 只有标记【是】的标的才允许进入当日尾盘选股，清单 JSON 同步落盘供 endday_flow 硬限制读取；
5. 所有判断基于公开数据，缺口如实标注，不承诺上涨、不给买卖指令。
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.strategy import active_stock_pool as asp

POOL_DIR = asp.POOL_DIR
OUTPUT_DIR = asp.OUTPUT_DIR
HOT_MAINLINE_DIR = asp.HOT_MAINLINE_DIR
RAW_KLINE_DIR = asp.RAW_KLINE_DIR
DISCLAIMER = asp.DISCLAIMER
TITLES = ("龙一", "龙二", "龙三")

COLUMNS = ["代码", "名称", "类型(涨停/炸板)", "所属板块", "板块地位", "主力净额", "净额占比",
           "5日净流入", "连续流入天数", "量能是否健康", "主线匹配", "风险备注", "是否保留参与尾盘选股"]


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _num(v: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if v is None or v == "" or v == "-":
            return default
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _fmt_wan(v: Optional[float], signed: bool = True) -> str:
    if v is None:
        return "未覆盖"
    return f"{v:+,.1f}" if signed else f"{v:,.1f}"


def _fmt_pct(v: Optional[float]) -> str:
    return "未覆盖" if v is None else f"{v:+.2f}%"


def fetch_main_net_5d(as_of: str, days: int = 5,
                      cache_dir: Optional[Path] = None) -> Tuple[Dict[str, Dict[str, float]], List[str]]:
    """按交易日拉 Tushare moneyflow 全市场大单+超大单净额（万元）→ {code: {date: net_wan}}。"""
    base = Path(cache_dir or POOL_DIR)
    compact = asp.compact_day(as_of)
    cache_path = base / f"main_net_5d_{compact}.json"
    cached = _read_json(cache_path)
    if isinstance(cached, dict) and cached.get("by_code"):
        return cached["by_code"], list(cached.get("data_gaps") or [])

    tdays = asp.trading_days_upto(as_of, days)
    by_code: Dict[str, Dict[str, float]] = defaultdict(dict)
    gaps: List[str] = []
    try:
        from src.factor.tushare_data import call_api
    except Exception as exc:  # noqa: BLE001
        return {}, [f"Tushare moneyflow 模块不可用：{type(exc).__name__}"]

    for day in tdays:
        try:
            df = call_api("moneyflow", {"trade_date": day.replace("-", "")},
                          "ts_code,trade_date,buy_lg_amount,sell_lg_amount,buy_elg_amount,sell_elg_amount",
                          retries=1)
        except Exception as exc:  # noqa: BLE001
            gaps.append(f"Tushare moneyflow {day} 失败：{type(exc).__name__}")
            continue
        if df is None or df.empty:
            gaps.append(f"Tushare moneyflow {day} 返回空")
            continue
        for row in df.itertuples(index=False):
            code = str(row.ts_code).split(".")[0].zfill(6)
            lg = (_num(row.buy_lg_amount, 0.0) or 0.0) - (_num(row.sell_lg_amount, 0.0) or 0.0)
            elg = (_num(row.buy_elg_amount, 0.0) or 0.0) - (_num(row.sell_elg_amount, 0.0) or 0.0)
            by_code[code][day] = round(lg + elg, 2)
    out = dict(by_code)
    try:
        base.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(
            {"as_of": asp.day_str(as_of), "dates": tdays, "by_code": out, "data_gaps": gaps},
            ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return out, gaps


def load_sector_funds(ml: Dict[str, Any], top_n: int = 20) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """从热点主线快照 em_plates 提取板块资金流（元→万元）并做简称对齐。"""
    exact: Dict[str, Dict[str, Any]] = {}
    rows: List[Dict[str, Any]] = []
    for p in (ml.get("em_plates") or []):
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        flow = _num(p.get("flow"))
        if not name or flow is None:
            continue
        rec = {"name": name, "flow_wan": round(flow / 1e4, 2),
               "change": _num(p.get("change")), "kind": str(p.get("kind") or "")}
        rows.append(rec)
        exact[name] = rec
    rows.sort(key=lambda x: -x["flow_wan"])
    for rank, r in enumerate(rows, start=1):
        r["rank"] = rank
        r["top"] = bool(rank <= top_n and r["flow_wan"] > 0)
        r["strength"] = round(max(0.0, 100.0 * (1.0 - (rank - 1) / max(1, top_n))), 2) if r["top"] else 0.0
    prefix: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        key = r["name"][:4]
        if key not in prefix or r["flow_wan"] > prefix[key]["flow_wan"]:
            prefix[key] = r
    lookup: Dict[str, Dict[str, Any]] = dict(exact)
    lookup.update(prefix)
    top_names = [r["name"] for r in rows if r["top"]]
    return lookup, top_names


def sector_of(sector: str, lookup: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """行业简称对齐：先精确匹配，再允许长度差 ≤2 的同前缀截断名（如「房地产开」→「房地产开发」）。"""
    s = str(sector or "").strip()
    if not s or s == "未分类":
        return None
    if s in lookup:
        return lookup[s]
    best: Optional[Dict[str, Any]] = None
    best_common = 0
    for key, val in lookup.items():
        if len(s) < 4 or len(key) < 4 or abs(len(s) - len(key)) > 2:
            continue
        common = min(len(s), len(key))
        if s[:common] != key[:common]:
            continue
        if common > best_common or (common == best_common and best is not None
                                    and float(val.get("flow_wan") or 0) > float(best.get("flow_wan") or 0)):
            best, best_common = val, common
    return best


def streak_height(profile: Dict[str, Any], tdays: Sequence[str]) -> int:
    """由涨停日期序列推算最大连板高度（连续交易日收盘封板数）。"""
    lu = sorted(set(profile.get("limit_up_dates") or []))
    if not lu:
        return 0
    idx = {d: i for i, d in enumerate(tdays)}
    best = cur = 1
    for prev, nxt in zip(lu, lu[1:]):
        if prev in idx and nxt in idx and idx[nxt] - idx[prev] == 1:
            cur += 1
        else:
            cur = 1
        best = max(best, cur)
    return best


def _row_kind(profile: Dict[str, Any], as_of: str) -> str:
    """当日事件优先：当日炸板直接标炸板；其余按主标签归类。"""
    for ev in reversed(profile.get("events") or []):
        if ev.get("date") == as_of:
            return "炸板" if ev.get("kind") == "broken" else "涨停"
    return "炸板" if profile.get("primary_tag") == "炸板试盘" else "涨停"


def load_code_boards() -> Dict[str, List[str]]:
    """益盟成分映射：6 位代码 → 所属行业/概念板块（与 endday_flow 同源，客观可追溯）。"""
    try:
        from src.data.em_stock_codes import build_concept_membership
        mem = build_concept_membership()
    except Exception:  # noqa: BLE001
        return {}
    mapping: Dict[str, List[str]] = {}
    for cat in ("行业板块", "二级行业", "概念板块", "二级概念"):
        for name, codes in (mem.get(cat) or {}).items():
            if not name or len(codes) > 400:
                continue
            for c in codes:
                mapping.setdefault(str(c), []).append(name)
    return mapping


def assign_leaders(profiles: Sequence[Dict[str, Any]], as_of: str,
                   sector_lookup: Dict[str, Dict[str, Any]],
                   tdays: Sequence[str],
                   code_boards: Optional[Dict[str, List[str]]] = None) -> Dict[str, Dict[str, Any]]:
    """板块内部按「涨停时间 > 连板高度 > 板块资金强度 > 封板质量」排龙一/龙二/龙三。"""
    by_sector: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in profiles:
        by_sector[str(p.get("sector") or "未分类")].append(p)
    out: Dict[str, Dict[str, Any]] = {}
    for sector, members in sorted(by_sector.items()):
        sf = sector_of(sector, sector_lookup) or {}
        scored: List[Tuple[Tuple[Any, ...], Dict[str, Any]]] = []
        for p in members:
            board_strength = float(sf.get("strength") or 0.0)
            for b in (code_boards or {}).get(p["code"], []):
                rec = sector_of(b, sector_lookup)
                if rec and float(rec.get("strength") or 0.0) > board_strength:
                    board_strength = float(rec.get("strength") or 0.0)
            kind = _row_kind(p, as_of)
            today_lu = next((e for e in reversed(p.get("events") or [])
                             if e.get("date") == as_of and e.get("kind") == "limit_up"), None)
            today_zb = next((e for e in reversed(p.get("events") or [])
                             if e.get("date") == as_of and e.get("kind") == "broken"), None)
            seal_t = (today_lu or {}).get("first_seal_time") or ""
            # 第一优先级：当日明确首封时间 > 当日涨停无时间 > 当日炸板 > 历史活跃
            if seal_t:
                group, tkey = 0, seal_t
            elif today_lu:
                group, tkey = 1, str(today_lu.get("date") or "")
            elif today_zb:
                group, tkey = 2, str(today_zb.get("date") or "")
            else:
                group, tkey = 3, str(p.get("last_active_date") or "")
            streak = streak_height(p, tdays)
            seal_amt = float((today_lu or {}).get("seal_amount_yi") or 0.0)
            broken_times = (today_zb or {}).get("broken_times")
            if broken_times is None:
                broken_times = (today_lu or {}).get("broken_times")
            broken_times = int(broken_times) if broken_times is not None else 99
            ratio = _num(p.get("main_net_ratio_pct"), -999.0) or -999.0
            key = (group, tkey if group == 0 else "", -streak, -board_strength,
                   -seal_amt, broken_times, -ratio, -float(_num(p.get("last_price"), 0.0) or 0.0),
                   p["code"])
            scored.append((key, p))
        scored.sort(key=lambda x: x[0])
        for rank, (_, p) in enumerate(scored, start=1):
            title = TITLES[rank - 1] if (sector != "未分类" and rank <= len(TITLES)) else "无"
            out[p["code"]] = {
                "rank": rank if title != "无" else None,
                "title": title, "sector": sector, "kind": _row_kind(p, as_of),
                "streak": streak_height(p, tdays), "sector_strength": board_strength,
                "sector_flow_wan": sf.get("flow_wan"), "sector_rank": sf.get("rank"),
                "is_broken": _row_kind(p, as_of) == "炸板",
            }
    return out


def load_kline_metrics(as_of: str, tdays: Sequence[str]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """由本地日线计算当日成交额/前5日均额、换手率与收盘位置（炸板承接）。"""
    import pandas as pd

    wanted = [d.replace("-", "") for d in tdays[-6:]]
    out: Dict[str, Dict[str, Any]] = {}
    gaps: List[str] = []
    today_file = RAW_KLINE_DIR / f"{asp.compact_day(as_of)}.parquet"
    if not today_file.exists():
        gaps.append(f"当日本地日线 {today_file.name} 缺失，量能承接与收盘位置记未覆盖")
        return out, gaps
    cols = ["ts_code", "pre_close", "high", "low", "close", "amount", "turnover_rate"]
    frames: Dict[str, pd.DataFrame] = {}
    for d in wanted:
        p = RAW_KLINE_DIR / f"{d}.parquet"
        if not p.exists():
            continue
        try:
            df = pd.read_parquet(p, columns=cols)
            df["code"] = df["ts_code"].astype(str).str.split(".").str[0].str.zfill(6)
            frames[d] = df
        except Exception:  # noqa: BLE001
            continue
    today = frames.get(asp.compact_day(as_of))
    if today is None:
        gaps.append("当日本地日线读取失败，量能承接记未覆盖")
        return out, gaps
    hist = [frames[d] for d in wanted[:-1] if d in frames]
    hist_amt: Dict[str, List[float]] = defaultdict(list)
    for df in hist:
        for r in df.itertuples(index=False):
            v = _num(r.amount)
            if v is not None:
                hist_amt[str(r.code)].append(v)
    for r in today.itertuples(index=False):
        code = str(r.code)
        high, low, close = _num(r.high), _num(r.low), _num(r.close)
        amount = _num(r.amount)
        close_pos = ((close - low) / (high - low)) if (high and low and high > low and close is not None) else None
        avgs = hist_amt.get(code) or []
        avg5 = sum(avgs[-5:]) / len(avgs[-5:]) if avgs else None
        out[code] = {
            "amount_wan": round(amount / 10.0, 2) if amount is not None else None,  # Tushare amount 千元→万元
            "avg5_amount_wan": round(avg5 / 10.0, 2) if avg5 is not None else None,
            "vol_ratio": round(amount / avg5, 3) if (amount is not None and avg5) else None,
            "turnover_pct": round(_num(r.turnover_rate), 2) if _num(r.turnover_rate) is not None else None,
            "close_pos": round(close_pos, 3) if close_pos is not None else None,
        }
    return out, gaps


def volume_health(km: Optional[Dict[str, Any]], flt: Dict[str, Any]) -> Tuple[str, bool]:
    """量能是否健康：(健康 True/False)，以近5日均量倍数与换手率区间判定。"""
    if not km or km.get("vol_ratio") is None:
        return "未覆盖", False
    vr = float(km["vol_ratio"])
    hs = km.get("turnover_pct")
    lo, hi = float(flt["volume_healthy_min_ratio"]), float(flt["volume_healthy_max_ratio"])
    if vr > hi:
        return f"异常放量({vr:.2f}×)", False
    if vr < lo:
        return f"缩量({vr:.2f}×)", False
    if hs is not None and not (float(flt["min_turnover_pct"]) <= float(hs) <= float(flt["max_turnover_pct"])):
        return f"换手异常({hs:.1f}%)", False
    return f"健康({vr:.2f}×)", True


def mainline_match(profile: Dict[str, Any], ml: Dict[str, Any],
                   sector_lookup: Dict[str, Dict[str, Any]], flt: Dict[str, Any],
                   code_boards: Optional[Dict[str, List[str]]] = None) -> Tuple[str, bool]:
    """主线匹配：个股题材强度≥70，或按益盟成分映射命中板块资金前 N 且净额为正（口径随结论标注）。"""
    sm = (ml.get("stock_mainline") or {}).get(profile["code"]) or {}
    strength = _num(sm.get("best_strength"))
    thr = float(flt.get("mainline_min_strength", 70))
    best_board: Optional[Dict[str, Any]] = None
    for b in (code_boards or {}).get(profile["code"], []):
        rec = sector_of(b, sector_lookup)
        if rec and rec.get("top") and (best_board is None
                                       or float(rec.get("flow_wan") or 0) > float(best_board.get("flow_wan") or 0)):
            best_board = rec
    sf = sector_of(profile.get("sector"), sector_lookup)
    if strength is not None and strength >= thr:
        return f"是（题材强度{strength:.0f}）", True
    if best_board:
        return f"是（板块资金第{best_board['rank']}：{best_board['name']}）", True
    if sf and sf.get("top"):
        return f"是（板块资金第{sf.get('rank')}：{sf['name']}）", True
    if strength is not None:
        return f"否（题材强度{strength:.0f}<{thr:.0f}）", False
    return "否", False


def evaluate_rows(payload: Dict[str, Any], as_of: str, cfg: Dict[str, Any],
                  ml: Dict[str, Any], sector_lookup: Dict[str, Dict[str, Any]],
                  leaders: Dict[str, Dict[str, Any]], main_net_5d: Dict[str, Dict[str, float]],
                  kline: Dict[str, Dict[str, Any]],
                  code_boards: Optional[Dict[str, List[str]]] = None) -> List[Dict[str, Any]]:
    """逐只池内标的生成 13 列核对结果与保留/剔除判定。"""
    flt = cfg.get("checklist_filter") or {}
    tdays = payload.get("trading_days") or asp.trading_days_upto(as_of, 5)
    dates5 = [d for d in tdays[-5:]]
    risks_map = asp._risk_flags_map(as_of)
    rows: List[Dict[str, Any]] = []
    for p in sorted(payload.get("profiles") or [], key=lambda x: x["code"]):
        code = p["code"]
        net = _num(p.get("main_net_wan"))
        ratio = _num(p.get("main_net_ratio_pct"))
        kind = _row_kind(p, as_of)
        leader = leaders.get(code) or {"title": "无", "rank": None, "is_broken": kind == "炸板"}
        km = kline.get(code)
        vol_label, vol_ok = volume_health(km, flt)
        ml_label, ml_ok = mainline_match(p, ml, sector_lookup, flt, code_boards)
        hist = main_net_5d.get(code) or {}
        have5 = all(d in hist for d in dates5)
        net5 = round(sum(hist[d] for d in dates5), 2) if have5 else None
        consec = 0
        for d in reversed(dates5):
            if hist.get(d, 0) > 0:
                consec += 1
            else:
                break
        risk_notes: List[str] = []
        excludes: List[str] = []
        if risks_map.get(code):
            risk_notes.append("公开利空：" + "、".join(risks_map[code]))
            excludes.append("新增公开利空")
        if kind == "炸板":
            risk_notes.append("炸板烂板，风险抬高")
            cp = (km or {}).get("close_pos")
            if cp is not None and cp < float(flt.get("broken_min_close_pos", 0.5)):
                risk_notes.append(f"收盘位置{cp:.2f}<0.5，承接不足")
            if net is not None and net < 0:
                risk_notes.append("大单持续流出")
                excludes.append("炸板大单持续流出")
            if vol_label.startswith("异常放量"):
                risk_notes.append("放量跳水/异常放量")
                excludes.append("炸板放量跳水")
            if cp is not None and cp < float(flt.get("broken_min_close_pos", 0.5)) and (
                    ratio is None or ratio < float(flt.get("min_net_ratio_pct", 2.0))):
                excludes.append("炸板承接不足")
        if net5 is not None and net5 < 0:
            if net is None or net <= 0:
                risk_notes.append("5日资金净流出且当日未回流")
                excludes.append("资金持续流出")
            else:
                risk_notes.append("5日净流出但当日主力回流，需复核连续性")
        if not have5 and dates5:
            risk_notes.append("5日资金历史未覆盖")
        if net is None:
            risk_notes.append("当日主力净额未覆盖")
            excludes.append("资金未覆盖")
        elif net <= float(flt.get("min_main_net_wan", 0.0)):
            risk_notes.append("当日主力净流出")
            excludes.append("主力净额<=0")
        elif ratio is not None and ratio < float(flt.get("min_net_ratio_pct", 2.0)) and not (net5 and net5 > 0):
            risk_notes.append(f"净额占比{ratio:.2f}%<2%，谨防假流入")
            excludes.append("净额占比不足且5日不为正")
        if consec < 2:
            risk_notes.append(f"连续流入{consec}日，持续性不足")
        if not ml_ok:
            risk_notes.append("主线不匹配")
            excludes.append("主线不匹配")
        if not vol_ok:
            risk_notes.append(f"量能{vol_label}，优先级后置")
            if kind == "炸板" and not vol_label.startswith("缩量"):
                excludes.append(f"炸板量能{vol_label}")
        # 去重并保序
        risk_notes = list(dict.fromkeys(risk_notes))
        excludes = list(dict.fromkeys(excludes))
        retained = not excludes
        row = {
            "code": code, "name": p.get("name") or code,
            "kind": kind, "sector": p.get("sector") or "未分类",
            "leader": leader.get("title") or "无",
            "leader_rank": leader.get("rank"), "leader_detail": leader,
            "main_net_wan": net, "net_ratio_pct": ratio,
            "net5_wan": net5, "net5_dates": dates5 if have5 else [],
            "consecutive_days": consec, "volume_health": vol_label, "volume_ok": vol_ok,
            "mainline_match": ml_label, "mainline_ok": ml_ok,
            "close_pos": (km or {}).get("close_pos"),
            "risk_notes": "；".join(risk_notes) or "无新增风险",
            "retained": retained,
            "retain_label": "是" if retained else "否（" + "、".join(excludes) + "）",
            "exclude_reasons": excludes,
        }
        rows.append(row)
    return rows


def render_checklist(payload: Dict[str, Any], rows: Sequence[Dict[str, Any]],
                     as_of: str, cfg: Dict[str, Any],
                     sector_lookup: Dict[str, Dict[str, Any]],
                     leaders: Dict[str, Dict[str, Any]],
                     ml: Dict[str, Any], gaps: Sequence[str],
                     code_boards: Optional[Dict[str, List[str]]] = None) -> str:
    """严格按老板固定模板输出《活股池资金覆盖核对清单 YYYYMMDD》。"""
    compact = asp.compact_day(as_of)
    day = asp.day_str(as_of)
    retained = [r for r in rows if r["retained"]]
    rejected = [r for r in rows if not r["retained"]]
    # 剔除原因汇总
    by_reason: Dict[str, List[str]] = defaultdict(list)
    for r in rejected:
        for reason in r["exclude_reasons"]:
            by_reason[reason].append(f"{r['code']} {r['name']}")
    removed_pool = payload.get("removed") or []
    # 板块主线梳理（按板块资金强度降序，仅列池内有标的的板块）
    sector_rows: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "limit_up": 0, "broken": 0, "retained": 0, "leaders": []})
    for r in rows:
        s = sector_rows[r["sector"]]
        s["total"] += 1
        s["limit_up" if r["kind"] == "涨停" else "broken"] += 1
        s["retained"] += 1 if r["retained"] else 0
        if r["leader"] != "无":
            s["leaders"].append((r["leader_rank"], r["leader"], r["code"], r["name"], r["kind"]))
    def _sector_fund(sector: str) -> Tuple[float, Optional[Dict[str, Any]]]:
        """板块池内主力净额合计（万元）+ 成分映射命中频次最高的主线板块（避免单只偶然命中）。"""
        members = [r for r in rows if r["sector"] == sector]
        net_sum = round(sum(float(r["main_net_wan"] or 0.0) for r in members), 1)
        votes: Dict[str, int] = defaultdict(int)
        for r in members:
            seen = set()
            for b in (code_boards or {}).get(r["code"], []):
                rec = sector_of(b, sector_lookup)
                if rec and rec.get("top") and rec["name"] not in seen:
                    votes[rec["name"]] += 1
                    seen.add(rec["name"])
        best = sector_of(sector, sector_lookup)
        if votes:
            top_name = max(votes, key=lambda n: (votes[n], float((sector_lookup.get(n) or {}).get("flow_wan") or 0)))
            rec = sector_lookup.get(top_name)
            if rec and (best is None or votes[top_name] >= 2):
                best = {**rec, "votes": votes[top_name]}
        return net_sum, best

    sector_funds = {s: _sector_fund(s) for s, _ in sector_rows.items()}
    ordered_sectors = sorted(sector_rows.items(), key=lambda kv: (
        -float((sector_funds[kv[0]][1] or {}).get("strength") or 0.0),
        -sector_funds[kv[0]][0], kv[0]))

    lines = [
        f"# 活股池资金覆盖核对清单 {compact}",
        "## 池子规则回顾",
        "价格：4～15元",
        "入池：近30日涨停封板、当日炸板",
        "剔除：300/688/920、ST、银行证券、风险雷股",
        "维护：滚动30日，无再次涨停/炸板则移出",
        "龙头标注：按板块内部排序，标记龙一、龙二、龙三",
        "",
        "> 数据口径与来源：本地日线 parquet（近 30 交易日）+ 东财 push2ex 涨停/炸板池（当日）+ "
        f"东财 ulist f62/f184（{payload.get('generated_at', day)}）；5 日净流入与连续流入天数来自 "
        "Tushare moneyflow 近 5 交易日大单+超大单净额（万元，与 f62 口径交叉一致）；"
        "板块资金与主线匹配来自热点主线快照（em_plates.flow / stock_mainline）；量能来自本地日线。红涨绿跌。",
        "",
        "## 核对项目（每只池内标的逐项校验）",
        "| " + " | ".join(COLUMNS) + " |",
        "| " + " | ".join("----" for _ in COLUMNS) + " |",
    ]
    for r in rows:
        cells = [
            r["code"], r["name"], r["kind"], r["sector"], r["leader"],
            _fmt_wan(r["main_net_wan"]), _fmt_pct(r["net_ratio_pct"]),
            _fmt_wan(r["net5_wan"]), str(r["consecutive_days"]) + "日",
            r["volume_health"], r["mainline_match"],
            r["risk_notes"].replace("|", "／"), r["retain_label"],
        ]
        lines.append("| " + " | ".join(str(c).replace("|", "／") for c in cells) + " |")

    lines += [
        "",
        "## 今日过滤标准",
        "1. 优先：板块资金净流入靠前、主力持续承接，板块龙一、龙二优先加分",
        "2. 炸板标的：放量跳水、大单持续流出直接排除",
        "3. 主线不匹配、资金持续流出：标记后置，不参与当日尾盘出票",
        "4. 基本面新增利空：直接移出活股池",
        "",
        "## 校验结论",
        f"今日池子总数：{len(rows)} 只（近 30 交易日曾封板【成功涨停】"
        f"{payload.get('success_limit_up_count', sum(1 for r in rows if r['kind'] == '涨停'))} 只、"
        f"曾炸板【炸板试盘】{payload.get('broken_try_count', sum(1 for r in rows if r['kind'] == '炸板'))} 只、"
        f"兼具 {payload.get('both_tag_count', 0)} 只；按当日事件归类涨停 {sum(1 for r in rows if r['kind'] == '涨停')} 只 / "
        f"炸板 {sum(1 for r in rows if r['kind'] == '炸板')} 只；"
        f"主力净额覆盖 {sum(1 for r in rows if r['main_net_wan'] is not None)}/{len(rows)} 只）",
        f"通过资金复核、可进入尾盘候选范围数量：{len(retained)} 只（清单中标记【是】；"
        f"后置不参与尾盘出票 {len(rejected)} 只）",
        "剔除标的清单 & 剔除原因：",
        f"- 已按滚动规则移出活股池（满 30 个交易日无涨停/炸板记录）：{len(removed_pool)} 只"
        + ("：" + "、".join(f"{x['code']} {x.get('name', '')}" for x in removed_pool[:40])
           + (" 等" if len(removed_pool) > 40 else "") if removed_pool else "（今日 0 只）"),
    ]
    if by_reason:
        for reason, names in sorted(by_reason.items(), key=lambda kv: -len(kv[1])):
            shown = "、".join(names[:30]) + (" 等" if len(names) > 30 else "")
            lines.append(f"- 池内后置不参与尾盘（{reason}，{len(names)} 只）：{shown}")
    else:
        lines.append("- 池内无后置标的")
    lines += [
        "",
        "板块主线梳理 + 各板块龙头汇总：",
        f"- 热点主线快照 mainline_count={ml.get('mainline_count', 0)}；"
        "本清单主线匹配采用「个股题材强度≥70 或按益盟成分映射命中板块资金流入前 20 且净额为正」客观代理，"
        "非主线板块标的不参与当日尾盘出票。",
    ]
    for sector, s in ordered_sectors:
        net_sum, sf = sector_funds.get(sector, (0.0, None))
        sf = sf or {}
        rank = sf.get("rank")
        ml_s = (f"映射主线 {sf.get('name')}（资金第{rank}名，{sf.get('votes', 1)} 只命中）"
                if rank else "无主线映射")
        leaders_txt = "；".join(
            f"{title} {code} {name}（{kind}{'，烂板' if kind == '炸板' else ''}）"
            for _, title, code, name, kind in sorted(s["leaders"]))
        lines.append(f"- {sector}：池内 {s['total']} 只（涨停 {s['limit_up']} / 炸板 {s['broken']}，"
                     f"保留 {s['retained']}）；池内主力净额合计 {net_sum:+,.1f} 万元；{ml_s}；"
                     f"龙头：{leaders_txt or '无'}")
    if gaps:
        lines += ["", "数据缺口："]
        lines += [f"- {g}" for g in gaps]
    lines += [
        "",
        "> 龙头标记仅为同一板块内部相对地位，不等于一定强势；炸板标的风险抬高，不把出货型烂板当优质候选。",
        "> 不承诺上涨，只做客观筛选、资金复核与风险标注。",
        f"> {DISCLAIMER}",
        "",
    ]
    return "\n".join(lines)


def build_checklist(payload: Dict[str, Any], as_of: Optional[str] = None,
                    cfg: Optional[Dict[str, Any]] = None,
                    main_net_5d: Optional[Dict[str, Dict[str, float]]] = None) -> Dict[str, Any]:
    """生成/落盘当日固定模板核对清单与供尾盘链路读取的 JSON。"""
    c = asp.load_config() if cfg is None else cfg
    day = asp.day_str(as_of)
    compact = asp.compact_day(as_of)
    ml = _read_json(HOT_MAINLINE_DIR / f"hot_mainline_{compact}.json", {}) or {}
    tdays = payload.get("trading_days") or asp.trading_days_upto(day, int(c.get("lookback_trading_days", 30)))
    sector_lookup, _ = load_sector_funds(ml, int((c.get("checklist_filter") or {}).get("sector_fund_top_n", 20)))
    code_boards = load_code_boards()
    leaders = assign_leaders(payload.get("profiles") or [], day, sector_lookup, tdays, code_boards)
    if main_net_5d is None:
        main_net_5d, gaps5 = fetch_main_net_5d(day)
    else:
        gaps5 = []
    kline, gaps_k = load_kline_metrics(day, tdays)
    rows = evaluate_rows(payload, day, c, ml, sector_lookup, leaders, main_net_5d, kline, code_boards)
    gaps = list(payload.get("data_gaps") or []) + gaps5 + gaps_k
    if not ml:
        gaps.append("热点主线快照缺失，主线匹配与板块资金记未覆盖")
    text = render_checklist(payload, rows, day, c, sector_lookup, leaders, ml, gaps, code_boards)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    POOL_DIR.mkdir(parents=True, exist_ok=True)
    md_path = OUTPUT_DIR / f"活股池资金覆盖核对清单_{compact}.md"
    json_path = POOL_DIR / f"checklist_{compact}.json"
    md_path.write_text(text, encoding="utf-8")
    retained_codes = [r["code"] for r in rows if r["retained"]]
    data = {
        "rule_name": "活股池资金覆盖核对清单", "version": c.get("version", "v2.0"),
        "as_of": day, "compact_date": compact,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "pool_size": len(rows), "retained_count": len(retained_codes),
        "retained_codes": retained_codes,
        "rows": rows, "leaders": leaders,
        "removed": payload.get("removed") or [],
        "data_gaps": gaps, "disclaimer": DISCLAIMER,
    }
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "checklist_path": str(md_path), "json_path": str(json_path),
        "retained_count": len(retained_codes),
        "leader_count": sum(1 for v in leaders.values() if v.get("title") != "无"),
        "rows": rows, "data_gaps": gaps,
    }


def load_checklist(as_of: Optional[str] = None,
                   pool_dir: Optional[Path] = None) -> Dict[str, Any]:
    """读取当日核对清单 JSON；缺失返回 fail-closed 空结构。"""
    base = Path(pool_dir or POOL_DIR)
    path = base / f"checklist_{asp.compact_day(as_of)}.json"
    return _read_json(path, {"status": "missing", "as_of": asp.day_str(as_of),
                             "retained_codes": [], "rows": []})
