"""千问Go 独立选股 / 每日复盘 / 按滚动成功率自动调参 / 周总结。

只读系统已落盘档案，只写 QwenGoStocks/ 自身文件；不联网、不下单、不改系统 src/config/var。

用法：
  python selector.py morning                       早盘选股（09:30-11:59）
  python selector.py tail                          尾盘选股（14:30-14:57）
  python selector.py review [--date 20261230]      每日复盘：记录个股 + 次日验证 + 自动调参
  python selector.py adaptive [--date 20261230]    只做自动调参（不写复盘）
  python selector.py weekly [--date 20261229]      周总结（该周最后一个交易日或之后）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "QwenGoStocks"
RAW = ROOT / "var" / "factor_cache" / "raw"
CAL = ROOT / "var" / "factor_cache" / "trade_dates.json"
RULES = HOME / "rules.json"
LEDGER = HOME / "records" / "ledger.json"
MAIN = ("600", "601", "603", "605", "000", "001", "002", "003")
DISCLAIMER = "仅为研究观察，不构成投资建议；未核实可交易性或最新公告时不应据此交易。"


# ---------------- 基础 ----------------

def load(path: Path) -> dict | None:
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def dump(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def rules() -> dict:
    return load(RULES) or {"version": "unknown", "morning": {}, "tail": {}, "adaptive": {}}


def num(v):
    try:
        return float(v) if v is not None and v != "" else None
    except (ValueError, TypeError):
        return None


def day_of(s) -> str:
    return str(s or "")[:10].replace("-", "")


def ymd(day: str) -> str:
    d = day_of(day)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def main_board(code, name) -> bool:
    code = str(code)
    return bool(re.fullmatch(r"\d{6}", code)) and code.startswith(MAIN) and not any(
        x in str(name).upper() for x in ("ST", "退")
    )


def gate_codes(gate: dict | None, day: str):
    if not gate or gate.get("status") != "passed" or day_of(gate.get("as_of")) != day:
        return None
    return {str(r.get("code")) for r in gate.get("approved", []) if isinstance(r, dict)}


def latest_watch(day: str, afternoon_only: bool):
    """取同日最新一份资金快照；尾盘必须为午后快照，早盘快照不得冒充。"""
    best = None
    for name in (f"watch_{day}.json", f"watch_{ymd(day)}.json"):
        d = load(ROOT / "var/intraday_flow" / name)
        if not d or day_of(d.get("date")) != day:
            continue
        snap = str(d.get("snap_time") or d.get("quote_time") or d.get("scan_time") or "")
        hour = None
        m = re.search(r"(\d{1,2}):(\d{2})", snap)
        if m:
            hour = int(m.group(1))
        if afternoon_only and (hour is None or hour < 13):
            continue
        if best is None or snap > best[0]:
            best = (snap, d)
    return best


# ---------------- 早盘 / 尾盘选股 ----------------

def morning_picks(day: str, r: dict | None = None) -> dict:
    r = r or rules().get("morning", {})
    gaps = []
    pick = load(ROOT / "var/limitup_archive" / f"pick_{day}.json")
    gate = load(ROOT / "var/intraday_gate" / f"gate_limitup_bid_{day}.json")
    if not pick or pick.get("status") != "ok" or day_of(pick.get("date")) != day:
        gaps.append("同日竞价档案缺失或状态异常")
    if not gate or gate.get("mode") != "limitup_bid" or gate_codes(gate, day) is None:
        gaps.append("同日盘中终审缺失或未通过")
    if gaps:
        return {"status": "no_pick", "picks": [], "gaps": gaps, "sources": {}}

    approved = gate_codes(gate, day)
    pool = [x for x in pick.get("ranked", []) if str(x.get("code")) in approved]
    w = r.get("weights", {})
    heat_min = num(r.get("heat_min")) if num(r.get("heat_min")) is not None else 45.0
    str_min = num(r.get("mainline_strength_min")) if num(r.get("mainline_strength_min")) is not None else 50.0
    gap_min = num(r.get("gap_pct_min")) if num(r.get("gap_pct_min")) is not None else 0.0
    gap_max = num(r.get("gap_pct_max")) if num(r.get("gap_pct_max")) is not None else 6.0
    turn_max = num(r.get("turnover_max"))
    rows, rejected = [], []
    for x in pool:
        code, name = str(x.get("code")), x.get("name")
        price, gap = num(x.get("price")), num(x.get("gap_pct"))
        chg, net = num(x.get("change")), num(x.get("main_net_wan"))
        heat = num((x.get("heat") or {}).get("total"))
        strength = num((x.get("mainline") or {}).get("best_strength"))
        turn = num(x.get("turnover"))
        streak = x.get("board_stage") or ""
        why = []
        if not main_board(code, name):
            why.append("非沪深主板/ST")
        if price is None or not (r.get("price_min", 4.0) <= price <= r.get("price_max", 15.0)):
            why.append(f"价格{price}不在{r.get('price_min', 4.0)}-{r.get('price_max', 15.0)}元")
        if gap is None or not (gap_min <= gap <= gap_max):
            why.append(f"竞价高开{gap}%不在{gap_min}-{gap_max}%区间")
        if chg is None or not (r.get("change_min", -3.0) <= chg < r.get("change_max", 9.5)):
            why.append(f"涨幅{chg}%越界（{r.get('change_min', -3.0)}%~<{r.get('change_max', 9.5)}%，封板不推）")
        if net is None or net < r.get("main_net_wan_min", 0.0):
            why.append(f"主力净额{net}万元低于门槛（本工作区要求为正）")
        if heat is None or heat < heat_min:
            why.append(f"热度分{heat}低于{heat_min}")
        if strength is None or strength < str_min:
            why.append(f"主线强度{strength}低于{str_min}")
        if turn_max is not None and turn is not None and turn > turn_max:
            why.append(f"换手率{turn}%高于{turn_max}%")
        if not r.get("allow_second_board", True) and "2板" in str(streak):
            why.append("2板以上不在本规则允许范围")
        if why:
            rejected.append({"code": code, "name": name, "reasons": why})
            continue
        score = round(
            min(heat or 0, 80) * w.get("heat", 0.5)
            + min(strength or 0, 90) * w.get("strength", 0.3)
            + min(max(net or 0, 0) / w.get("net_divisor", 1000.0), w.get("net_cap", 10.0)) * w.get("net_weight", 2.0)
            + (w.get("gap_strong_bonus", 0.0) if (gap is not None and gap >= 3.0) else w.get("gap_weak_bonus", 0.0))
            + (w.get("first_board_bonus", 0.0) if "首板" in str(streak) else 0)
            + (w.get("turnover_low_bonus", 0.0) if (turn is not None and turn < 10.0) else 0)
            + (w.get("hot_tag_bonus", 20.0) if x.get("hot_tag") else 0),
            1,
        )
        rows.append({
            "code": code, "name": name, "price": price, "gap_pct": gap, "change": chg,
            "main_net_wan": net, "turnover": turn, "float_mv_yi": num(x.get("float_mv_yi")),
            "streak": streak, "sector": x.get("sw_industry"), "heat": heat,
            "mainline_strength": strength, "hot_tag": bool(x.get("hot_tag")), "score": score,
        })
    rows.sort(key=lambda x: x["score"], reverse=True)
    return {
        "status": "ok" if rows else "no_pick",
        "picks": rows[: int(r.get("max_picks", 3))],
        "rejected": rejected,
        "gaps": [] if rows else ["合格候选为零；不硬凑、不放宽门槛"],
        "sources": {"auction": pick.get("checked_at"), "gate": gate.get("checked_at"), "archive_date": pick.get("archive_date")},
        "rule_version": rules().get("version"),
    }


def tail_picks(day: str, r: dict | None = None) -> dict:
    r = r or rules().get("tail", {})
    gaps = []
    checklist = load(ROOT / "var/active_stock_pool" / f"checklist_{day}.json")
    gate = load(ROOT / "var/intraday_gate" / f"gate_endday_{day}.json")
    if not checklist or day_of(checklist.get("as_of")) != day:
        gaps.append("同日活股池核对清单缺失")
    if not gate or gate.get("mode") != "endday" or day_of(gate.get("as_of")) != day:
        gaps.append("同日尾盘终审缺失")
    w = latest_watch(day, afternoon_only=True)
    if not w:
        gaps.append("同日午后资金快照缺失（早盘快照不作尾盘证据）")
    if gaps:
        return {"status": "no_pick", "picks": [], "gaps": gaps, "sources": {}}
    watch_snap, watch = w
    approved = gate_codes(gate, day) or set()
    if gate.get("status") == "no_candidate" or not approved:
        return {"status": "no_pick", "picks": [], "gaps": ["尾盘终审未放行任何标的"], "sources": {"watch_snap": watch_snap}}

    rows_by_code = {str(x.get("code")): x for x in checklist.get("rows", [])}
    retained = {str(c) for c in checklist.get("retained_codes", [])}
    watch_by_code = {str(x.get("code")): x for x in watch.get("watchlist", [])}
    leaders = checklist.get("leaders") or {}
    wt = r.get("weights", {})
    ratio_min = num(r.get("net_ratio_min")) if num(r.get("net_ratio_min")) is not None else 2.0
    turn_max = num(r.get("turnover_max"))

    picks, rejected = [], []
    for code in sorted(retained & approved & set(watch_by_code)):
        cr, wr = rows_by_code.get(code, {}), watch_by_code[code]
        name = wr.get("name") or cr.get("name")
        price, chg = num(wr.get("price")), num(wr.get("chg_pct"))
        net, ratio = num(wr.get("main_net_wan")), num(wr.get("net_ratio_pct"))
        turn = num(wr.get("turnover_pct"))
        why = []
        if not main_board(code, name):
            why.append("非沪深主板/ST")
        if price is None or not (r.get("price_min", 4.0) <= price <= r.get("price_max", 15.0)):
            why.append(f"价格{price}不在{r.get('price_min', 4.0)}-{r.get('price_max', 15.0)}元")
        if chg is None or not (r.get("change_min", 2.0) <= chg <= r.get("change_max", 5.0)):
            why.append(f"涨幅{chg}%不在{r.get('change_min', 2.0)}%-{r.get('change_max', 5.0)}%")
        if net is None or net <= r.get("main_net_wan_min", 0.0):
            why.append("主力净额非正")
        if ratio is None or ratio < ratio_min:
            why.append(f"净额占比{ratio}%低于{ratio_min}%")
        if turn_max is not None and turn is not None and turn > turn_max:
            why.append(f"换手率{turn}%高于{turn_max}%")
        if wr.get("limit_up"):
            why.append("已封涨停不推")
        if wr.get("divergence"):
            why.append("资金背离")
        if not cr.get("mainline_ok"):
            why.append("清单标注主线不匹配")
        if why:
            rejected.append({"code": code, "name": name, "reasons": why})
            continue
        ld = leaders.get(code) or cr.get("leader_detail") or {}
        strength = num(ld.get("sector_strength"))
        rank = ld.get("rank")
        score = round(
            min(ratio, wt.get("ratio_cap", 30.0)) * wt.get("ratio_weight", 1.5)
            + min(max(net, 0) / wt.get("net_divisor", 2000.0), wt.get("net_cap", 15.0))
            + (wt.get("leader_first", 25.0) if rank == 1 else wt.get("leader_second", 18.0) if rank == 2 else wt.get("leader_other", 8.0))
            + min(strength or 0, 90) * wt.get("strength", 0.25)
            + (wt.get("turnover_low_bonus", 10.0) if (turn is not None and turn < 10.0) else 0),
            1,
        )
        picks.append({
            "code": code, "name": name, "price": price, "change": chg,
            "main_net_wan": net, "net_ratio_pct": ratio, "turnover": turn,
            "float_mv_yi": num(wr.get("float_mv_yi")), "sector": cr.get("sector"),
            "leader": ld.get("title") or cr.get("leader"), "sector_strength": strength, "score": score,
        })
    picks.sort(key=lambda x: x["score"], reverse=True)
    return {
        "status": "ok" if picks else "no_pick",
        "picks": picks[: int(r.get("max_picks", 3))],
        "rejected": rejected,
        "gaps": [] if picks else ["清单/终审/午后快照三者交集内无合格标的"],
        "sources": {
            "watch_snap": watch_snap, "checklist": checklist.get("generated_at"),
            "gate": gate.get("checked_at"), "intersection": sorted(retained & approved & set(watch_by_code)),
        },
        "rule_version": rules().get("version"),
    }


def render(mode: str, day: str, now: datetime, res: dict) -> str:
    title = "早盘（竞价后 09:30-11:59）" if mode == "morning" else "尾盘（14:30-14:57）"
    L = [f"# 千问Go 独立选股 · {mode} · {day}", ""]
    L += [f"- 生成时间：{now.strftime('%Y-%m-%d %H:%M:%S')}", f"- 时段：{title}",
          f"- 规则版本：{res.get('rule_version', '-')}", f"- 状态：{res['status']}"]
    src = res.get("sources") or {}
    if src:
        L.append("- 数据时点：" + "；".join(f"{k}={v}" for k, v in src.items() if v is not None))
    L.append("")
    if res["picks"]:
        L += ["## 候选（研究观察）", "", "| 代码 | 名称 | 现价 | 涨幅% | 主力净额(万) | 净额占比% | 板块 | 地位 | 研究分 |", "|---|---|---|---|---|---|---|---|---|"]
        for p in res["picks"]:
            L.append("| {code} | {name} | {price} | {change} | {main_net_wan} | {net_ratio_pct} | {sector} | {leader} | {score} |".format(
                **{k: (p.get(k) if p.get(k) is not None else "-") for k in
                   ("code", "name", "price", "change", "main_net_wan", "net_ratio_pct", "sector", "leader", "score")}))
        L.append("")
    else:
        L += ["## 结论", "", "本轮不出票：" + "；".join(res.get("gaps") or ["无合格标的"]), ""]
    if res.get("rejected"):
        L += ["## 被筛掉（原因留痕）", ""]
        for x in res["rejected"][:10]:
            L.append(f"- {x['code']} {x['name']}：" + "、".join(x["reasons"]))
        L.append("")
    L += [f"> {DISCLAIMER}", ""]
    return "\n".join(L)


def run_select(mode: str, day: str, now: datetime) -> dict:
    res = morning_picks(day) if mode == "morning" else tail_picks(day)
    res |= {"mode": mode, "date": day, "run_at": now.isoformat(timespec="seconds"),
            "rule_version": rules().get("version"), "disclaimer": DISCLAIMER}
    dump(HOME / "runs" / f"{day}_{mode}.json", res)
    (HOME / "reports").mkdir(exist_ok=True)
    (HOME / "reports" / f"{day}_{mode}.md").write_text(render(mode, day, now, res), encoding="utf-8")
    return res


# ---------------- 收盘行情读取（只读系统日线缓存） ----------------

def _raw_path(day: str) -> Path:
    return RAW / f"{day_of(day)}.parquet"


def quote_exists(day: str) -> bool:
    return _raw_path(day).exists()


def load_quote(day: str, codes) -> dict:
    """从 var/factor_cache/raw/<day>.parquet 读收盘行情；文件缺失或缺字段时返回已取到的部分。"""
    p = _raw_path(day)
    out = {}
    if not p.exists() or not codes:
        return out
    try:
        import pandas as pd
    except ImportError:
        return out
    want = {str(c) for c in codes}
    try:
        df = pd.read_parquet(p, columns=["ts_code", "open", "high", "low", "close", "pre_close", "pct_chg", "turnover_rate"])
    except Exception:
        return out
    df = df[df["ts_code"].astype(str).str[:6].isin(want)]
    for x in df.itertuples(index=False):
        c = str(x.ts_code)[:6]
        out[c] = {"open": num(x.open), "high": num(x.high), "low": num(x.low), "close": num(x.close),
                  "pre_close": num(x.pre_close), "pct_chg": num(x.pct_chg), "turnover_rate": num(x.turnover_rate)}
    return out


def trade_dates() -> list[str]:
    try:
        return json.loads(CAL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def next_trade_day(day: str):
    ds = trade_dates()
    if day in ds:
        i = ds.index(day)
        return ds[i + 1] if i + 1 < len(ds) else None
    later = [d for d in ds if d > day]
    return later[0] if later else None


# ---------------- 个股台账 ----------------

def load_ledger() -> dict:
    lg = load(LEDGER) or {"created_at": datetime.now().isoformat(timespec="seconds"), "records": []}
    if not isinstance(lg.get("records"), list):
        lg["records"] = []
    return lg


def save_ledger(lg: dict) -> None:
    lg["updated_at"] = datetime.now().isoformat(timespec="seconds")
    dump(LEDGER, lg)


def _rec_id(pick_day: str, mode: str, code: str) -> str:
    return f"{pick_day}-{mode}-{code}"


def ensure_records(lg: dict) -> int:
    """把 runs/ 里所有选股留痕同步进台账（幂等）；返回新增条数。"""
    have = {r.get("id") for r in lg["records"]}
    added = 0
    for run_path in sorted((HOME / "runs").glob("*.json")):
        run = load(run_path)
        if not run or not run.get("picks"):
            continue
        pick_day = str(run.get("date") or "")
        mode = str(run.get("mode") or "")
        if not pick_day or mode not in ("morning", "tail"):
            continue
        for p in run["picks"]:
            code = str(p.get("code"))
            rid = _rec_id(pick_day, mode, code)
            if rid in have:
                continue
            lg["records"].append({
                "id": rid, "pick_date": pick_day, "mode": mode, "pick_at": run.get("run_at"),
                "code": code, "name": p.get("name"), "pick_price": num(p.get("price")),
                "score": p.get("score"), "rule_version": run.get("rule_version"),
                "gap_pct": p.get("gap_pct"), "main_net_wan": p.get("main_net_wan"),
                "turnover": p.get("turnover"), "sector": p.get("sector"),
                "same_day": None, "next_day": None,
            })
            have.add(rid)
            added += 1
    return added


def update_marks(lg: dict, day: str) -> dict:
    """用 day 的收盘行情刷新台账：当日入选表现 same_day、次日验证 next_day。"""
    touched = {"same_day": 0, "next_day": 0, "missing_quote": 0}
    todo = []
    for r in lg["records"]:
        need_same = r.get("pick_date") == day and not r.get("same_day")
        nd = next_trade_day(r.get("pick_date") or "")
        need_next = nd == day and not r.get("next_day")
        if need_same or need_next:
            todo.append(r)
    if not todo:
        return touched
    if not quote_exists(day):
        touched["missing_quote"] = len(todo)
        return touched
    q = load_quote(day, {r["code"] for r in todo})
    for r in todo:
        qq = q.get(str(r["code"]))
        price = num(r.get("pick_price"))
        if not qq or not price or not qq.get("close"):
            touched["missing_quote"] += 1
            continue
        if r.get("pick_date") == day and not r.get("same_day"):
            r["same_day"] = {
                "date": day, "close": qq["close"], "pct_chg": qq["pct_chg"],
                "ret_pct": round((qq["close"] / price - 1) * 100, 2),
                "high_pct": round((qq["high"] / price - 1) * 100, 2) if qq.get("high") else None,
                "low_pct": round((qq["low"] / price - 1) * 100, 2) if qq.get("low") else None,
            }
            touched["same_day"] += 1
        nd = next_trade_day(r.get("pick_date") or "")
        if nd == day and not r.get("next_day"):
            ret = round((qq["close"] / price - 1) * 100, 2)
            r["next_day"] = {
                "date": day, "close": qq["close"], "pct_chg": qq["pct_chg"],
                "ret_pct": ret, "high_pct": round((qq["high"] / price - 1) * 100, 2) if qq.get("high") else None,
                "success": bool(ret > 0),
            }
            touched["next_day"] += 1
    return touched


# ---------------- 滚动成功率与自动调参 ----------------

def resolved_records(lg: dict) -> list[dict]:
    xs = [r for r in lg["records"] if isinstance(r.get("next_day"), dict) and r["next_day"].get("ret_pct") is not None]
    xs.sort(key=lambda r: (r["next_day"].get("date") or "", r.get("pick_date") or "", r["id"]))
    return xs


def rolling_stats(lg: dict, window: int) -> dict:
    xs = resolved_records(lg)
    tail = xs[-window:] if window > 0 else xs
    if not tail:
        return {"n": 0, "window_total": len(xs), "note": "尚无已完成次日验证的样本"}
    rets = [r["next_day"]["ret_pct"] for r in tail]
    wins = sum(1 for x in rets if x > 0)
    out = {
        "n": len(tail), "window_total": len(xs),
        "win_rate_pct": round(100 * wins / len(rets), 1),
        "avg_ret_pct": round(sum(rets) / len(rets), 2),
        "best_pct": max(rets), "worst_pct": min(rets),
        "first_date": tail[0]["pick_date"], "last_date": tail[-1]["pick_date"],
        "by_mode": {},
    }
    for m in ("morning", "tail"):
        sub = [r["next_day"]["ret_pct"] for r in tail if r.get("mode") == m]
        if sub:
            out["by_mode"][m] = {"n": len(sub), "win_rate_pct": round(100 * sum(1 for x in sub if x > 0) / len(sub), 1),
                                 "avg_ret_pct": round(sum(sub) / len(sub), 2)}
    return out


def _bump_ver(v: str) -> str:
    m = re.match(r"v(\d+)(?:\.(\d+))?", str(v or "v1"))
    major = int(m.group(1)) if m else 1
    minor = int(m.group(2)) if m and m.group(2) else 0
    return f"v{major}.{minor + 1}"


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def adaptive_run(day: str, now: datetime) -> dict:
    """按滚动成功率调整我的 rules.json（仅我的文件），每次调整升版本并写 changelog。幂等：同日只调一次。"""
    R = rules()
    ad = R.get("adaptive") or {}
    lg = load_ledger()
    st = rolling_stats(lg, int(num(ad.get("window")) or 10))
    res = {"date": day, "at": now.isoformat(timespec="seconds"), "stats": st,
           "action": "hold", "changes": [], "version_before": R.get("version"), "version_after": R.get("version"), "reason": ""}
    if any(c.get("date") == day and c.get("auto") for c in R.get("changelog", [])):
        res["reason"] = "今日已执行过自动调参，跳过（幂等）"
        return res
    min_n = int(num(ad.get("min_samples")) or 5)
    if st.get("n", 0) < min_n:
        res["reason"] = f"滚动样本 {st.get('n', 0)} 个，少于最小样本 {min_n} 个，维持不变"
        return res
    win, avg = st["win_rate_pct"], st["avg_ret_pct"]
    hi_w, hi_a = num(ad.get("high_win_rate_pct")) or 60.0, num(ad.get("high_avg_ret_pct")) or 0.0
    lo_w, lo_a = num(ad.get("low_win_rate_pct")) or 40.0, num(ad.get("low_avg_ret_pct")) or -1.0
    bounds = ad.get("bounds") or {}
    if win >= hi_w and avg > hi_a:
        action, dl = "loosen", ad.get("loosen") or {}
    elif win <= lo_w and avg < lo_a:
        action, dl = "tighten", ad.get("tighten") or {}
    else:
        res["reason"] = f"滚动胜率 {win}% / 均收益 {avg}% 处于中性区间（{lo_w}%~{hi_w}%），维持不变"
        return res

    changes = []

    def apply(section, key, delta):
        if delta is None:
            return
        sec = R.setdefault(section, {})
        cur = num(sec.get(key))
        if cur is None:
            return
        b = bounds.get(key)
        new = _clamp(cur + delta, b[0], b[1]) if isinstance(b, list) and len(b) == 2 else cur + delta
        if key == "max_picks":
            new = int(round(new))
        new = round(new, 2)
        if new != cur:
            sec[key] = new
            changes.append({"section": section, "key": key, "from": cur, "to": new})

    apply("morning", "heat_min", num(dl.get("heat_min_delta")))
    apply("morning", "mainline_strength_min", num(dl.get("mainline_strength_min_delta")))
    apply("morning", "gap_pct_min", num(dl.get("gap_pct_min_delta")))
    apply("tail", "net_ratio_min", num(dl.get("net_ratio_min_delta")))
    mpx = num(dl.get("max_picks_delta"))
    apply("morning", "max_picks", mpx)
    apply("tail", "max_picks", mpx)

    if not changes:
        res["action"] = "hold"
        res["reason"] = f"触发 {action} 但参数已触边界，无需调整（胜率 {win}% / 均收益 {avg}%）"
        return res
    newv = _bump_ver(R.get("version"))
    R["version"] = newv
    R["updated_at"] = f"{ymd(day)}"
    chg_desc = "；".join(f"{c['section']}.{c['key']}: {c['from']}→{c['to']}" for c in changes)
    R.setdefault("changelog", []).append({
        "version": newv, "date": day, "auto": True, "action": action,
        "note": f"自动调参（{'放宽' if action == 'loosen' else '收紧'}）：滚动 {st['n']} 个样本，胜率 {win}% / 均收益 {avg}%（{st['first_date']}~{st['last_date']}）；调整 {chg_desc}",
        "stats": {"n": st["n"], "win_rate_pct": win, "avg_ret_pct": avg}, "changes": changes,
    })
    dump(RULES, R)
    res.update({"action": action, "changes": changes, "version_after": newv,
                "reason": f"滚动胜率 {win}% / 均收益 {avg}% 触发{'放宽' if action == 'loosen' else '收紧'}"})
    return res


# ---------------- 每日复盘 ----------------

def review(day: str, now: datetime) -> dict:
    """复盘：同步台账 → 记录当日入选与次日验证 → 滚动统计 → 自动调参。只写 QwenGoStocks/。"""
    R = rules()
    lg = load_ledger()
    added = ensure_records(lg)
    marks = update_marks(lg, day)
    save_ledger(lg)
    out = {"date": day, "reviewed_at": now.isoformat(timespec="seconds"),
           "rule_version": R.get("version"), "warnings": [], "items": [],
           "today_picks": [], "resolved_today": [], "rolling": {}, "adjust": None, "ledger_ok": True}
    if added:
        out["warnings"].append(f"台账新增入账 {added} 条（来自历史选股留痕）")
    if marks.get("missing_quote"):
        out["warnings"].append("当日收盘行情缓存尚未生成或缺少部分标的，相关表现先记为待验证，下次复盘自动补齐")
    # 今日入选
    for r in lg["records"]:
        if r.get("pick_date") != day:
            continue
        item = {"mode": r["mode"], "code": r["code"], "name": r.get("name"), "pick_price": r.get("pick_price"),
                "score": r.get("score"), "rule_version": r.get("rule_version"), "pick_at": r.get("pick_at")}
        sd = r.get("same_day")
        if sd:
            item.update({"close": sd.get("close"), "pct_chg": sd.get("pct_chg"), "ret_pct": sd.get("ret_pct"),
                         "high_pct": sd.get("high_pct"), "low_pct": sd.get("low_pct")})
        else:
            item["note"] = "当日收盘行情待补齐"
        out["today_picks"].append(item)
    if not out["today_picks"]:
        out["warnings"].append("当日我的选股无候选留痕（不补造记录）")
    # 今日完成的次日验证
    for r in resolved_records(lg):
        if r["next_day"].get("date") == day:
            out["resolved_today"].append({"mode": r["mode"], "pick_date": r["pick_date"], "code": r["code"], "name": r.get("name"),
                                          "pick_price": r.get("pick_price"), "next_close": r["next_day"].get("close"),
                                          "ret_pct": r["next_day"].get("ret_pct"), "success": r["next_day"].get("success")})
    out["rolling"] = rolling_stats(lg, int(num((R.get("adaptive") or {}).get("window")) or 10))
    adj = adaptive_run(day, now)
    out["adjust"] = adj
    out["rule_version_after"] = adj.get("version_after")
    return out


def render_review(day: str, rv: dict) -> str:
    L = [f"# 千问Go 每日复盘 · {day}", ""]
    L += [f"- 复盘时间：{rv['reviewed_at']}", f"- 规则版本：{rv.get('rule_version', '-')}" +
          (f" → 调参后 {rv.get('rule_version_after')}" if rv.get("rule_version_after") and rv.get("rule_version_after") != rv.get("rule_version") else "")]
    for w in rv.get("warnings") or []:
        L.append(f"- 提示：{w}")
    L.append("")
    L += ["## 一、当日入选与表现（入选价 → 当日收盘）", ""]
    if rv["today_picks"]:
        L += ["| 时段 | 代码 | 名称 | 入选价 | 收盘价 | 当日涨跌% | 入选后收益% | 盘中最高% | 盘中最低% |", "|---|---|---|---|---|---|---|---|---|"]
        for it in rv["today_picks"]:
            L.append("| {mode} | {code} | {name} | {pick_price} | {close} | {pct_chg} | {ret_pct} | {high_pct} | {low_pct} |".format(
                **{k: (it.get(k) if it.get(k) is not None else "-") for k in
                   ("mode", "code", "name", "pick_price", "close", "pct_chg", "ret_pct", "high_pct", "low_pct")}))
    else:
        L.append("- 当日无选股留痕（不补造记录）")
    L.append("")
    L += ["## 二、今日完成的次日验证（T+1，入选价 → 次日收盘）", ""]
    if rv["resolved_today"]:
        L += ["| 入选日 | 时段 | 代码 | 名称 | 入选价 | 次日收盘 | 收益% | 结果 |", "|---|---|---|---|---|---|---|---|"]
        for x in rv["resolved_today"]:
            L.append(f"| {x['pick_date']} | {x['mode']} | {x['code']} | {x['name']} | {x['pick_price']} | {x['next_close']} | {x['ret_pct']} | {'胜' if x['success'] else '负'} |")
    else:
        L.append("- 今日无待验证样本")
    L.append("")
    st = rv.get("rolling") or {}
    L += ["## 三、滚动成功率（次日验证口径）", ""]
    if st.get("n"):
        L.append(f"- 最近 {st['n']} 个样本（{st['first_date']}~{st['last_date']}）：胜率 {st['win_rate_pct']}%，平均收益 {st['avg_ret_pct']}%（最好 {st['best_pct']}% / 最差 {st['worst_pct']}%）")
        for m, s in (st.get("by_mode") or {}).items():
            L.append(f"- {m}：{s['n']} 个，胜率 {s['win_rate_pct']}%，平均 {s['avg_ret_pct']}%")
    else:
        L.append("- 尚无已完成次日验证的样本；次日收盘行情落盘后自动结算")
    L.append("")
    adj = rv.get("adjust") or {}
    L += ["## 四、自动调参", ""]
    L.append(f"- 结论：{adj.get('action', 'hold')}（{adj.get('reason', '')}）")
    L.append(f"- 规则版本：{adj.get('version_before')} → {adj.get('version_after')}")
    for c in adj.get("changes") or []:
        L.append(f"- {c['section']}.{c['key']}：{c['from']} → {c['to']}")
    L.append("")
    L += ["- 记录口径：入选价为选股运行时的现价（非收盘价）；A股 T+1，成功与否以入选价对比**下一交易日收盘价**判定（>0 记胜），仅供规则评估，不代表可实现成交价。",
          "- 调参只改 QwenGoStocks/rules.json 的我方门槛，不改系统任何文件。", "",
          f"> {DISCLAIMER}", ""]
    return "\n".join(L)


def run_review(day: str, now: datetime) -> dict:
    rv = review(day, now)
    dump(HOME / "reviews" / f"{day}_review.json", rv)
    (HOME / "reviews").mkdir(exist_ok=True)
    (HOME / "reviews" / f"{day}_review.md").write_text(render_review(day, rv), encoding="utf-8")
    return rv


# ---------------- 周总结 ----------------

def _week_range(day: str) -> tuple[str, str]:
    ds = trade_dates()
    try:
        dt = datetime.strptime(day, "%Y%m%d")
    except ValueError:
        return day, day
    mon = dt - timedelta(days=dt.weekday())
    days = [d for d in ds if mon.strftime("%Y%m%d") <= d <= day]
    return (days[0] if days else day), day


def weekly(end_day: str, now: datetime) -> dict:
    start, end = _week_range(end_day)
    ds = trade_dates()
    in_week = [d for d in ds if start <= d <= end]
    # 交易日历缓存可能滞后于当日（当日行情未落盘）：把 end_day 自身纳入，避免漏掉当天记录
    if end not in in_week and (not in_week or end > in_week[-1]):
        in_week.append(end)
    R = rules()
    lg = load_ledger()
    out = {"week_start": start, "week_end": end, "days": in_week,
           "generated_at": now.isoformat(timespec="seconds"), "rule_version": R.get("version"),
           "picks": [], "resolved": [], "stocks": [], "stats": {}, "rule_changes": [], "rule_notes": []}
    for d in in_week:
        for mode in ("morning", "tail"):
            run = load(HOME / "runs" / f"{d}_{mode}.json")
            if run and run.get("picks"):
                for p in run["picks"]:
                    out["picks"].append({"date": d, "mode": mode, "code": str(p.get("code")), "name": p.get("name"),
                                         "price": p.get("price"), "score": p.get("score"), "rule_version": run.get("rule_version")})
    # 本周台账（入选日在本周）及其验证结果
    by_stock = {}
    for r in lg["records"]:
        if r.get("pick_date") in in_week:
            nd = r.get("next_day") or {}
            sd = r.get("same_day") or {}
            out["resolved"].append({"pick_date": r["pick_date"], "mode": r["mode"], "code": r["code"], "name": r.get("name"),
                                    "pick_price": r.get("pick_price"), "same_day_ret_pct": sd.get("ret_pct"),
                                    "next_day_date": nd.get("date"), "next_day_ret_pct": nd.get("ret_pct"), "success": nd.get("success")})
            b = by_stock.setdefault(r["code"], {"code": r["code"], "name": r.get("name"), "times": 0, "wins": 0, "rets": []})
            b["times"] += 1
            if nd.get("ret_pct") is not None:
                b["rets"].append(nd["ret_pct"])
                if nd.get("success"):
                    b["wins"] += 1
    out["stocks"] = [{"code": v["code"], "name": v["name"], "times": v["times"], "wins": v["wins"],
                      "avg_ret_pct": round(sum(v["rets"]) / len(v["rets"]), 2) if v["rets"] else None}
                     for v in sorted(by_stock.values(), key=lambda x: (-x["times"], x["code"]))]
    rets = [x["next_day_ret_pct"] for x in out["resolved"] if x["next_day_ret_pct"] is not None]
    if rets:
        out["stats"] = {"n": len(rets), "avg_ret_pct": round(sum(rets) / len(rets), 2),
                        "win_rate_pct": round(100 * sum(1 for x in rets if x > 0) / len(rets), 1),
                        "best": max(rets), "worst": min(rets)}
    else:
        out["stats"] = {"n": 0, "note": "本周入选样本的次日验证尚未全部完成（或尚无样本）"}
    out["rule_changes"] = [c for c in R.get("changelog", []) if start <= day_of(c.get("date")) <= end]
    out["rolling_all"] = rolling_stats(lg, int(num((R.get("adaptive") or {}).get("window")) or 10))
    out["rule_notes"] = [f"本周结束时规则版本：{out['rule_version']}",
                         "调参依据滚动次日验证成功率（窗口/阈值见 rules.json adaptive），样本少时仅作方向性参考"]
    return out


def render_weekly(wk: dict) -> str:
    L = ["# 千问Go 周总结", ""]
    L += [f"- 统计区间：{wk['week_start']} — {wk['week_end']}（交易日 {len(wk['days'])} 天）",
          f"- 生成时间：{wk['generated_at']}", f"- 规则版本：{wk.get('rule_version')}", ""]
    if wk["picks"]:
        L += ["## 一、本周选股清单", "", "| 日期 | 时段 | 代码 | 名称 | 入选价 | 研究分 | 规则版本 |", "|---|---|---|---|---|---|---|"]
        for p in wk["picks"]:
            L.append(f"| {p['date']} | {p['mode']} | {p['code']} | {p['name']} | {p.get('price')} | {p.get('score')} | {p.get('rule_version')} |")
        L.append("")
    else:
        L += ["## 一、本周选股清单", "", "- 本周无选股留痕", ""]
    L += ["## 二、个股记录与次日验证", ""]
    if wk["resolved"]:
        L += ["| 入选日 | 时段 | 代码 | 名称 | 入选价 | 当日收益% | 次日日期 | 次日收益% | 结果 |", "|---|---|---|---|---|---|---|---|---|"]
        for x in wk["resolved"]:
            L.append(f"| {x['pick_date']} | {x['mode']} | {x['code']} | {x['name']} | {x['pick_price']} | {x['same_day_ret_pct'] if x['same_day_ret_pct'] is not None else '-'} | {x['next_day_date'] or '-'} | {x['next_day_ret_pct'] if x['next_day_ret_pct'] is not None else '-'} | {'胜' if x['success'] else ('负' if x['success'] is False else '待验证')} |")
        L.append("")
    else:
        L += ["- 本周暂无入选记录", ""]
    if wk["stocks"]:
        L += ["### 个股汇总", "", "| 代码 | 名称 | 入选次数 | 胜次 | 平均次日收益% |", "|---|---|---|---|---|"]
        for s in wk["stocks"]:
            L.append(f"| {s['code']} | {s['name']} | {s['times']} | {s['wins']} | {s['avg_ret_pct'] if s['avg_ret_pct'] is not None else '-'} |")
        L.append("")
    L += ["## 三、本周收益统计（次日验证口径）", ""]
    if wk["stats"].get("n"):
        s = wk["stats"]
        L += [f"- 方向：{'偏有效' if s['win_rate_pct'] >= 50 else '待改进'}", "",
              f"- 样本数：{s['n']}", f"- 平均收益：{s['avg_ret_pct']}%", f"- 胜率：{s['win_rate_pct']}%",
              f"- 最好：{s['best']}% / 最差：{s['worst']}%", ""]
    else:
        L += [f"- {wk['stats'].get('note', '本周暂无验证样本')}", ""]
    L += ["## 四、本周规则变更（自动调参）", ""]
    if wk["rule_changes"]:
        for c in wk["rule_changes"]:
            L.append(f"- {c.get('version')}（{c.get('date')}）：{c.get('note')}")
    else:
        L.append("- 本周未触发参数调整")
    rs = wk.get("rolling_all") or {}
    if rs.get("n"):
        L += ["", f"- 当前滚动窗口（最近 {rs['n']} 个样本）：胜率 {rs['win_rate_pct']}%，均收益 {rs['avg_ret_pct']}%"]
    L += ["", "## 五、规则备注", ""] + [f"- {x}" for x in wk["rule_notes"]] + ["", f"> {DISCLAIMER}", ""]
    return "\n".join(L)


def run_weekly(end_day: str, now: datetime) -> dict:
    wk = weekly(end_day, now)
    (HOME / "weekly").mkdir(exist_ok=True)
    name = f"weekly_{wk['week_start']}_{wk['week_end']}"
    dump(HOME / "weekly" / f"{name}.json", wk)
    (HOME / "weekly" / f"{name}.md").write_text(render_weekly(wk), encoding="utf-8")
    return wk


# ---------------- 入口 ----------------

def _ensure_pandas():
    """复盘/周总结要读 parquet；无 pandas 的宿主解释器自动切换带 pandas 的 Python 3.12（不改变参数）。"""
    try:
        import pandas  # noqa: F401
        return
    except ImportError:
        pass
    if os.environ.get("QWENGO_REEXEC") == "1":
        return
    import shutil
    cands = [Path("C:/Users/xzh/AppData/Local/Programs/Python/Python312/python.exe")]
    for name in ("python3.12", "python3", "python"):
        p = shutil.which(name)
        if p:
            cands.append(Path(p))
    for exe in cands:
        if exe.exists() and str(exe).lower() != sys.executable.lower():
            env = dict(os.environ, QWENGO_REEXEC="1")
            code = subprocess.call([str(exe), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
            sys.exit(code)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["morning", "tail", "review", "adaptive", "weekly"])
    ap.add_argument("--date", default=None)
    ap.add_argument("--force", action="store_true", help="仅用于离线诊断，忽略时段限制")
    a = ap.parse_args()
    now = datetime.now()
    day = a.date or now.strftime("%Y%m%d")
    hour = now.hour + now.minute / 60
    if a.mode in ("morning", "tail"):
        if not a.force and a.mode == "morning" and not (9.5 <= hour <= 12):
            print(json.dumps({"status": "no_pick", "gaps": ["不在早盘时段 09:30-11:59，拒绝运行"]}, ensure_ascii=False)); return
        if not a.force and a.mode == "tail" and not (14.5 <= hour <= 15):
            print(json.dumps({"status": "no_pick", "gaps": ["不在尾盘时段 14:30-14:57，拒绝运行"]}, ensure_ascii=False)); return
        res = run_select(a.mode, day, now)
        print(json.dumps({"status": res["status"], "picks": res["picks"], "report": str(HOME / "reports" / f"{day}_{a.mode}.md")}, ensure_ascii=False))
    elif a.mode == "review":
        _ensure_pandas()
        rv = run_review(day, now)
        print(json.dumps({"date": day, "today_picks": len(rv["today_picks"]), "resolved_today": len(rv["resolved_today"]),
                          "rolling": rv["rolling"], "adjust": {k: rv["adjust"].get(k) for k in ("action", "reason", "version_after", "changes")},
                          "report": str(HOME / "reviews" / f"{day}_review.md")}, ensure_ascii=False))
    elif a.mode == "adaptive":
        adj = adaptive_run(day, now)
        print(json.dumps(adj, ensure_ascii=False))
    else:
        _ensure_pandas()
        wk = run_weekly(day, now)
        print(json.dumps({"week": [wk["week_start"], wk["week_end"]], "picks": len(wk["picks"]), "stats": wk["stats"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
