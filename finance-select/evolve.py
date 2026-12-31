"""独立选股系统 · 实战进化

规则只根据**已经落地的结果**迭代，且每次迭代留下证据链。
判据写死在 CRITERIA 里，不允许临场调整——否则就是自我合理化的过拟合。

进化动作（按优先级）：
1. `drift`    因子方向漂移 → 调整打分权重（只调权重，不改闸门）
2. `tighten`  策略失效 → 收紧闸门 / 减少出票
3. `retire`   连续失效 → 停用该时点，写进 retired 清单
4. `restore`  恢复有效 → 重新启用
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

FEAT = ROOT / "data" / "panel_features.parquet"
CFG = ROOT / "config" / "rules_v1.json"
CHANGELOG = ROOT / "data" / "changelog.json"
PROPOSALS = ROOT / "data" / "proposals.json"
REPORT_DIR = ROOT / "reports"

# ---- 进化判据（写死，不允许临场调） ----
CRITERIA = {
    "min_samples": 30,             # 已验证票数 < 30 → 不改规则
    "min_days": 20,                # 已验证交易日 < 20 → 不改规则
    "lose_trigger": -0.0020,       # 30 日滚动日等权 ≤ -0.20% → 收紧
    "win_trigger": 0.0040,         # 30 日滚动日等权 ≥ +0.40% → 放宽
    "cooldown_days": 60,           # 闸门变更后 60 天内不再变更
    "retire_days": 60,             # 连续 60 个交易日滚动为负 → 停用该时点
    "drift_corr": 0.15,            # 因子 corr 符号翻转且 |corr|>0.15 → 权重漂移
    "weight_step": 0.25,           # 权重单次调整幅度（±25%）
    "min_weight": 0.25,            # 权重下限
    "max_weight": 2.0,             # 权重上限
}

# 进化只允许动这些字段（白名单）
ALLOWED_KEYS = {
    "pool_gate": ["0927", "1430"],
    "weights": ["0927"],
    "retired": ["0927", "1430"],
}

# 权重网格（闸门值的候选档）
GATE_GRID = {"0927": [None, 30, 50, 80, 120], "1430": [None, 30, 40, 50, 60]}


def load_cfg() -> Dict[str, Any]:
    return json.loads(CFG.read_text(encoding="utf-8"))


def save_cfg(cfg: Dict[str, Any]) -> None:
    tmp = CFG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CFG)


# --------------------------------------------------------------------------
# 数据
# --------------------------------------------------------------------------
def load_features() -> pd.DataFrame:
    if not FEAT.exists():
        raise FileNotFoundError(f"缺少特征面板：{FEAT}")
    df = pd.read_parquet(FEAT)
    df["trade_date"] = df["trade_date"].astype(str)
    return df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def add_prev(df: pd.DataFrame) -> pd.DataFrame:
    """补「昨日字段」，供盘前决策使用（严禁用当日字段打分）。"""
    g = df.groupby("ts_code", sort=False)
    out = df.copy()
    for c in ("pct_chg", "vol_ratio", "turnover_rate", "close_pos",
              "amount", "limit_up", "yizi", "lu_5d", "ma5", "ma20"):
        out[f"prev_{c}"] = g[c].shift(1)
    for c in ("limit_up", "yizi", "lu_5d"):
        out[f"prev_{c}"] = out[f"prev_{c}"].fillna(0).astype(bool)
    out["gap"] = out["open"] / out["pre_close"] - 1.0
    return out


def _universe(df: pd.DataFrame, uni: Dict[str, Any]) -> pd.Series:
    return (df["mainboard"] & ~df["is_st"]
            & df["close"].between(uni["price_min"], uni["price_max"])
            & (df["circ_mv"] < uni["circ_mv_max_yi"] * 1e4)
            & df["amount"].notna()
            & ~df["industry"].isin(uni["exclude_sectors"]))


def _z(s: pd.Series) -> pd.Series:
    sd = s.std()
    if not sd or sd != sd:
        return pd.Series(0.0, index=s.index)
    return ((s - s.mean()) / sd).fillna(0.0)


def _next_trading_day(day: str) -> Optional[str]:
    """下一交易日（用于定位「次日 10:00」的采集记录）。"""
    try:
        from core import load_calendar
        cal = sorted(load_calendar().keys())
        later = [d for d in cal if d > str(day)]
        return later[0] if later else None
    except Exception:
        return None


def _pools(cfg: Dict[str, Any], df: pd.DataFrame, base: pd.Series) -> Dict[str, pd.DataFrame]:
    """按当前 config 生成两个时点的候选池（带打分）。"""
    g9 = cfg["rules"]["0927"]["gate"]
    m9 = (base & df["gap"].between(*g9["gap"])
          & (df["prev_pct_chg"] > g9["prev_pct_chg_min"])
          & ~df["prev_limit_up"]
          & (df["prev_amount"] < g9["prev_amount_max"]))
    p9 = df[m9].copy()
    w = (cfg["regime"].get("weights") or {}).get("0927") or {"gap_deep": 1.0, "prev_pct_chg": 1.0}
    p9["_score"] = w.get("gap_deep", 1.0) * _z(-p9["gap"]) + w.get("prev_pct_chg", 1.0) * _z(p9["prev_pct_chg"])

    g14 = cfg["rules"]["1430"]["gate"]
    m14 = (base & df["pct_chg"].between(*g14["pct_chg"])
           & df["vol_ratio"].between(g14["vol_ratio_min"], g14["vol_ratio_max"])
           & df["turnover_rate"].between(*g14["turnover_rate"])
           & (df["close_pos"] > g14["close_pos_min"])
           & (df["amount"] < g14["amount_max"]))
    p14 = df[m14].copy()
    p14["_score"] = (30 * (p14["circ_mv"] < 3e5) + 20 * p14["circ_mv"].between(3e5, 5e5)
                     + 30 * (p14["amount"] < 2e5)
                     + 20 * p14["vol_ratio"].between(1.2, 1.8)
                     + 10 * p14["vol_ratio"].between(1.8, 2.5)
                     + 15 * p14["turnover_rate"].between(2, 6)
                     + 8 * p14["turnover_rate"].between(6, 8)
                     + 10 * p14["close_pos"].between(0.8, 0.95)
                     + 6 * (p14["ma5"] > p14["ma20"])
                     + 4 * (p14["pct_chg"] >= 3))
    return {"0927": p9, "1430": p14}


def _picks_for(mode: str, pool: pd.DataFrame, cfg: Dict[str, Any],
               top_n: int = 3) -> pd.DataFrame:
    """按当前闸门从池子里取票。"""
    if pool.empty:
        return pool
    gate = (cfg["regime"].get("pool_gate") or {})
    floor = gate.get(mode)
    if mode == "1430":
        cnt = pool.groupby("trade_date").size()
        pool = pool.assign(_pool=pool["trade_date"].map(cnt))
        if floor:
            thin = pool[pool["_pool"] < floor].groupby("trade_date").head(1)
            thick = pool[pool["_pool"] >= floor].groupby("trade_date").head(top_n)
            picks = pd.concat([thin, thick])
        else:
            picks = pool.groupby("trade_date").head(top_n)
    else:
        if floor:
            cnt = pool.groupby("trade_date").size()
            pool = pool.assign(_pool=pool["trade_date"].map(cnt))
            thin = pool[pool["_pool"] < floor].groupby("trade_date").head(1)
            thick = pool[pool["_pool"] >= floor].groupby("trade_date").head(top_n)
            picks = pd.concat([thin, thick])
        else:
            picks = pool.groupby("trade_date").head(top_n)
    return picks.sort_values(["trade_date", "_score"], ascending=[True, False])


def daily_series(start: str = "20260701", end: Optional[str] = None) -> pd.DataFrame:
    cfg = load_cfg()
    uni = cfg["universe"]
    df = add_prev(load_features())
    if end:
        df = df[df["trade_date"] <= end]
    df = df[df["trade_date"] >= start].copy()
    base = _universe(df, uni)
    pools = _pools(cfg, df, base)
    rows = []
    # 卖出时点 = 10:00。10:00 价只能实盘抓，历史分钟数据不可得 →
    # 有采集记录的日期用真实 10:00 价，没有的退回收盘价（已在报告里标注）
    from sellprice import available_days, load_prices
    have = set(available_days())

    # 统一口径：买入后**次日 10:00** 卖出。
    # 面板只有日线，没有 10:00 价 → 有采集记录的日期用真实 10:00 价，
    # 没有的退到「次日收盘」（ret_open2n1close / ret_close2n1close）作近似，
    # 报告里已标注「历史 10:00 价不可回溯」。
    for mode, col in (("0927", "ret_open2n1close"), ("1430", "ret_close2n1close")):
        pool = pools[mode]
        picks = _picks_for(mode, pool, cfg)
        if picks.empty:
            continue
        # 命中/止损口径必须和 verify_day 一致（持仓窗口 = 买入日 ~ 次日 10:00）：
        #   0927 买价=当日开盘 → 窗口最高/最低含当日盘中 + 次日 10:00 前
        #   1430 买价=当日收盘 → 窗口从次日开盘起算
        p = picks.copy()
        if mode == "0927":
            # 次日 10:00 前的高点：当日 high 与次日 high 取大（近似上限）
            p["_hi"] = p[["high", "n1_high"]].max(axis=1)
            p["_lo"] = p[["low", "n1_low"]].min(axis=1)
            p["_hit"] = (p["_hi"] / p["open"] - 1.0 >= 0.04)
            p["_stop"] = (p["_lo"] / p["open"] - 1.0 <= -0.05)
        else:
            p["_hit"] = (p["ret_n1high"] >= 0.04)
            p["_stop"] = (p["ret_n1low"] <= -0.05)
        # 10:00 卖出价：有采集记录就用，没有退回收盘
        p["_ret"] = p[col]
        if have:
            # 10:00 价是**次日**的价 → 用 val_day = 下一交易日 的采集记录
            for d in p["trade_date"].unique():
                nxt = _next_trading_day(d)
                if not nxt or nxt not in have:
                    continue
                sp = load_prices(nxt) or {}
                m = p["trade_date"] == d
                for i in p[m].index:
                    p10 = (sp.get(p.at[i, "ts_code"]) or {}).get("price_1000")
                    if not p10:
                        continue
                    buy = p.at[i, "open"] if mode == "0927" else p.at[i, "close"]
                    if buy:
                        p.at[i, "_ret"] = float(p10) / float(buy) - 1.0
        d = p.groupby("trade_date").agg(
            ret=("_ret", "mean"), n=("ts_code", "size"),
            hit4=("_hit", "mean"), stop=("_stop", "mean"))
        d["mode"] = mode
        rows.append(d.reset_index())
    if not rows:
        return pd.DataFrame(columns=["trade_date", "ret", "n", "hit4", "stop", "mode"])
    return pd.concat(rows, ignore_index=True)


# --------------------------------------------------------------------------
# 因子漂移诊断
# --------------------------------------------------------------------------
def factor_drift(cfg: Dict[str, Any], start: str = "20260701") -> Dict[str, Any]:
    """检验 0927 的两个打分因子在当前样本里方向是否翻转。"""
    uni = cfg["universe"]
    df = add_prev(load_features())
    df = df[df["trade_date"] >= start].copy()
    base = _universe(df, uni)
    g9 = cfg["rules"]["0927"]["gate"]
    m9 = (base & df["gap"].between(*g9["gap"])
          & (df["prev_pct_chg"] > g9["prev_pct_chg_min"])
          & ~df["prev_limit_up"]
          & (df["prev_amount"] < g9["prev_amount_max"]))
    p = df[m9].copy()
    if p.empty:
        return {"ok": False, "reason": "候选池为空"}

    out = {"ok": True, "n": int(len(p)), "factors": {}}
    for name, expr in (("gap_deep", -p["gap"]), ("prev_pct_chg", p["prev_pct_chg"])):
        x = pd.Series(expr, index=p.index).astype(float)
        y = p["ret_open2close"].astype(float)
        ok = x.notna() & y.notna()
        if ok.sum() < 50:
            continue
        corr = float(np.corrcoef(x[ok], y[ok])[0, 1])
        out["factors"][name] = {
            "corr": round(corr, 4),
            "sign": "正" if corr > 0 else "负",
            "flipped": bool(abs(corr) > CRITERIA["drift_corr"] and corr < 0),
        }
    return out


# --------------------------------------------------------------------------
# 决策
# --------------------------------------------------------------------------
def _verified_from_ledger() -> Dict[str, List[Dict[str, Any]]]:
    path = ROOT / "data" / "ledger.json"
    if not path.exists():
        return {}
    try:
        led = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for day, d in (led.get("days") or {}).items():
        for mode, m in (d.get("modes") or {}).items():
            if m.get("simulated"):
                continue
            for p in m.get("picks") or []:
                if p.get("verified") and p.get("ret") is not None:
                    out.setdefault(mode, []).append({**p, "day": day})
    return out


def ledger_series(verified: Dict[str, List[Dict[str, Any]]]) -> pd.DataFrame:
    """把实盘验证台账折成「每时点每日等权收益」序列（调参优先用它）。"""
    rows = []
    for mode, picks in (verified or {}).items():
        by_day: Dict[str, List[float]] = {}
        for p in picks:
            if p.get("ret") is None or not p.get("verified"):
                continue
            by_day.setdefault(str(p["day"]), []).append(float(p["ret"]))
        for d, rs in by_day.items():
            rows.append({"trade_date": d, "mode": mode, "ret": sum(rs) / len(rs), "n": len(rs)})
    if not rows:
        return pd.DataFrame(columns=["trade_date", "mode", "ret", "n"])
    return pd.DataFrame(rows).sort_values(["mode", "trade_date"]).reset_index(drop=True)


def decide(series: pd.DataFrame, verified: Dict[str, List[Dict[str, Any]]],
           drift: Dict[str, Any],
           led_series: Optional[pd.DataFrame] = None) -> Dict[str, Any]:
    cfg = load_cfg()
    gate = dict(cfg["regime"].get("pool_gate") or {})
    weights = dict((cfg["regime"].get("weights") or {}).get("0927") or {})
    last_change = cfg["regime"].get("last_gate_change")
    retired = list(cfg["regime"].get("retired") or [])

    out: Dict[str, Any] = {"ts": datetime.now().isoformat(timespec="seconds"),
                           "rules_version": cfg["version"], "actions": [], "notes": []}

    for mode in ("0927", "1430"):
        sub = series[series["mode"] == mode] if not series.empty else pd.DataFrame()
        if led_series is not None and not led_series.empty:
            ls = led_series[led_series["mode"] == mode]
            if len(ls) > 0:
                sub = ls
        ver = verified.get(mode, [])
        n_ver, d_ver = len(ver), len({p["day"] for p in ver})

        if n_ver < CRITERIA["min_samples"] or d_ver < CRITERIA["min_days"]:
            out["notes"].append(
                f"{mode}：已验证 {n_ver} 只 / {d_ver} 天，低于门槛"
                f"（{CRITERIA['min_samples']} 只 / {CRITERIA['min_days']} 天）→ 不改规则")
            continue

        if sub.empty:
            out["notes"].append(f"{mode}：无回测序列")
            continue

        recent = sub.sort_values("trade_date").tail(30)
        roll = float(recent["ret"].mean())
        neg_run = int((sub.sort_values("trade_date").tail(CRITERIA["retire_days"])["ret"] < 0).sum())

        # 1) 退役判定（优先级最高）
        if mode not in retired and roll <= CRITERIA["lose_trigger"] and neg_run >= CRITERIA["retire_days"]:
            out["actions"].append({
                "type": "retire", "mode": mode,
                "reason": f"30 日滚动 {roll:+.4%} 连续 {neg_run} 日为负 → 停用该时点",
                "evidence": {"n_verified": n_ver, "days_verified": d_ver,
                             "roll_30": round(roll, 5), "neg_days": neg_run},
            })
            continue

        # 2) 收紧闸门
        if roll <= CRITERIA["lose_trigger"]:
            if _in_cooldown(last_change):
                out["notes"].append(f"{mode}：处于冷却期，暂不改闸门")
                continue
            cur = gate.get(mode)
            new = _next_gate(mode, cur, relax=False)
            if new == cur:
                out["notes"].append(f"{mode}：闸门已在最高档 {cur}，无法再收紧")
                continue
            out["actions"].append({
                "type": "tighten_gate", "mode": mode, "from": cur, "to": new,
                "reason": f"30 日滚动日等权 {roll:+.4%} ≤ {CRITERIA['lose_trigger']:+.2%}",
                "evidence": {"n_verified": n_ver, "days_verified": d_ver,
                             "roll_30": round(roll, 5)},
            })
            continue

        # 3) 放宽闸门
        if roll >= CRITERIA["win_trigger"]:
            if _in_cooldown(last_change):
                out["notes"].append(f"{mode}：处于冷却期，暂不改闸门")
                continue
            cur = gate.get(mode)
            new = _next_gate(mode, cur, relax=True)
            if new == cur:
                out["notes"].append(f"{mode}：闸门已在最松档 {cur}")
                continue
            out["actions"].append({
                "type": "relax_gate", "mode": mode, "from": cur, "to": new,
                "reason": f"30 日滚动日等权 {roll:+.4%} ≥ {CRITERIA['win_trigger']:+.2%}",
                "evidence": {"n_verified": n_ver, "days_verified": d_ver,
                             "roll_30": round(roll, 5)},
            })
            continue

        out["notes"].append(f"{mode}：30 日滚动 {roll:+.4%} 在区间内 → 保持现状")

    # 4) 因子方向漂移（只对 0927 的权重）
    if drift.get("ok") and "0927" in verified and len(verified["0927"]) >= CRITERIA["min_samples"]:
        flipped = [k for k, v in (drift.get("factors") or {}).items() if v.get("flipped")]
        if flipped:
            new_w = dict(weights) if weights else {"gap_deep": 1.0, "prev_pct_chg": 1.0}
            for k in flipped:
                cur = new_w.get(k, 1.0)
                step = max(CRITERIA["min_weight"],
                           min(CRITERIA["max_weight"], round(cur * (1 - CRITERIA["weight_step"]), 2)))
                new_w[k] = step
            out["actions"].append({
                "type": "drift_weights", "mode": "0927",
                "from": weights, "to": new_w,
                "reason": f"因子方向漂移：{flipped} 的 corr 翻负 → 权重下调 25%",
                "evidence": {"factors": drift.get("factors")},
            })
        else:
            out["notes"].append("0927：因子方向未漂移，权重不变")

    return out


def _in_cooldown(last_change: Optional[str]) -> bool:
    if not last_change:
        return False
    try:
        d = datetime.fromisoformat(last_change)
    except ValueError:
        return False
    return (datetime.now() - d).days < CRITERIA["cooldown_days"]


def _next_gate(mode: str, cur: Optional[float], relax: bool = False) -> Optional[float]:
    grid = GATE_GRID[mode]
    try:
        i = grid.index(cur)
    except ValueError:
        return grid[1] if not relax else None
    if relax:
        return grid[max(0, i - 1)]
    return grid[min(len(grid) - 1, i + 1)]


# --------------------------------------------------------------------------
# 应用
# --------------------------------------------------------------------------
def apply(decision: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    cfg = load_cfg()
    changes: List[Dict[str, Any]] = []

    for a in decision["actions"]:
        t = a["type"]
        if t in ("tighten_gate", "relax_gate"):
            mode = a["mode"]
            if mode not in ALLOWED_KEYS["pool_gate"]:
                continue
            gate = cfg["regime"].setdefault("pool_gate", {})
            before = gate.get(mode)
            gate[mode] = a["to"]
            changes.append({"mode": mode, "from": before, "to": a["to"],
                            "reason": a["reason"], "evidence": a.get("evidence", {}),
                            "type": t})
        elif t == "drift_weights":
            mode = a["mode"]
            if mode not in ALLOWED_KEYS["weights"]:
                continue
            w = cfg["regime"].setdefault("weights", {})
            before = dict(w.get(mode) or {})
            w[mode] = a["to"]
            changes.append({"mode": mode, "from": before, "to": a["to"],
                            "reason": a["reason"], "evidence": a.get("evidence", {}),
                            "type": t})
        elif t == "retire":
            mode = a["mode"]
            if mode not in ALLOWED_KEYS["retired"]:
                continue
            ret = cfg["regime"].setdefault("retired", [])
            if mode not in ret:
                ret.append(mode)
            changes.append({"mode": mode, "from": False, "to": True,
                            "reason": a["reason"], "evidence": a.get("evidence", {}),
                            "type": t})

    if not changes:
        return {"applied": False, "changes": [], "version": cfg["version"]}

    v = cfg.get("version", "v1.0")
    try:
        major, minor = v.lstrip("v").split(".")
        cfg["version"] = f"v{major}.{int(minor) + 1}"
    except ValueError:
        cfg["version"] = "v1.1"
    cfg["regime"]["last_gate_change"] = datetime.now().isoformat(timespec="seconds")
    cfg.setdefault("history", []).append({
        "version": cfg["version"],
        "ts": datetime.now().isoformat(timespec="seconds"),
        "changes": changes,
        "based_on": "rolling_30d_verified",
    })
    if not dry_run:
        save_cfg(cfg)
        _append_changelog(changes, cfg["version"])
    return {"applied": True, "changes": changes, "version": cfg["version"],
            "dry_run": dry_run}


def _append_changelog(changes: List[Dict[str, Any]], version: str) -> None:
    CHANGELOG.parent.mkdir(parents=True, exist_ok=True)
    log = []
    if CHANGELOG.exists():
        try:
            log = json.loads(CHANGELOG.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log = []
    log.append({"ts": datetime.now().isoformat(timespec="seconds"),
                "version": version, "changes": changes})
    tmp = CHANGELOG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CHANGELOG)


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------
def render(series: pd.DataFrame, verified: Dict[str, List[Dict[str, Any]]],
           drift: Dict[str, Any], decision: Dict[str, Any],
           applied: Dict[str, Any]) -> str:
    cfg = load_cfg()
    lines = [f"# 进化报告 · {datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
    lines.append(f"> 规则版本 **{cfg['version']}**｜闸门 `{cfg['regime'].get('pool_gate')}`"
                 f"｜权重 `{(cfg['regime'].get('weights') or {}).get('0927')}`"
                 f"｜停用 `{cfg['regime'].get('retired') or []}`")
    lines.append("")

    lines.append("## 一、已验证的实战样本")
    lines.append("")
    if not verified:
        lines.append("**还没有已验证的真实出票**（`data/ledger.json` 为空）。")
        lines.append("")
        lines.append("规则迭代必须基于真实结果，回测只能当先验 → **本次不改规则**。")
    else:
        lines.append("| 时点 | 已验证 | 交易日 | 均值 | 胜率 | 命中4% | 止损率 |")
        lines.append("|---|---|---|---|---|---|---|")
        for mode in ("0927", "1430"):
            v = verified.get(mode, [])
            if not v:
                continue
            rets = [p["ret"] for p in v]
            lines.append(
                f"| {mode} | {len(v)} | {len({p['day'] for p in v})} | {np.mean(rets):+.4%} | "
                f"{np.mean([r > 0 for r in rets]):.1%} | "
                f"{np.mean([bool(p.get('hit4')) for p in v]):.1%} | "
                f"{np.mean([bool(p.get('stop')) for p in v]):.1%} |")
    lines.append("")

    lines.append("## 二、步进回测（当前规则）")
    lines.append("")
    for mode in ("0927", "1430"):
        sub = series[series["mode"] == mode] if not series.empty else pd.DataFrame()
        if sub.empty:
            continue
        recent = sub.sort_values("trade_date").tail(60)
        lines.append(f"**{mode}**　近 {len(recent)} 个交易日")
        lines.append("")
        lines.append("| 指标 | 值 |")
        lines.append("|---|---|")
        lines.append(f"| 日等权均值 | {recent['ret'].mean():+.4%} |")
        lines.append(f"| 日胜率 | {(recent['ret'] > 0).mean():.1%} |")
        lines.append(f"| 命中 4% | {recent['hit4'].mean():.1%} |")
        lines.append(f"| 日均出票 | {recent['n'].mean():.2f} |")
        lines.append("")

    lines.append("## 三、因子方向漂移")
    lines.append("")
    if drift.get("ok"):
        lines.append(f"样本 {drift.get('n')} 行")
        lines.append("")
        lines.append("| 因子 | corr | 方向 | 是否翻转 |")
        lines.append("|---|---|---|---|")
        for k, v in (drift.get("factors") or {}).items():
            lines.append(f"| {k} | {v['corr']:+.4f} | {v['sign']} | "
                         f"{'⚠️ 是' if v['flipped'] else '否'} |")
    else:
        lines.append(f"不可用：{drift.get('reason', '未知')}")
    lines.append("")

    lines.append("## 四、判据（写死在代码里）")
    lines.append("")
    lines.append(f"- 样本门槛：已验证 ≥ {CRITERIA['min_samples']} 只 且 ≥ {CRITERIA['min_days']} 天")
    lines.append(f"- 收紧闸门：30 日滚动 ≤ {CRITERIA['lose_trigger']:+.2%}")
    lines.append(f"- 放宽闸门：30 日滚动 ≥ {CRITERIA['win_trigger']:+.2%}")
    lines.append(f"- 停用时点：连续 {CRITERIA['retire_days']} 个交易日滚动为负")
    lines.append(f"- 权重漂移：corr 翻负且 |corr| > {CRITERIA['drift_corr']}，单次 ±{CRITERIA['weight_step']:.0%}")
    lines.append(f"- 变更冷却：{CRITERIA['cooldown_days']} 天")
    lines.append("")

    lines.append("## 五、本次决策")
    lines.append("")
    if applied.get("applied") and applied.get("dry_run"):
        lines.append(f"⚠️ **dry-run：建议变更，尚未写入 config**（版本 {decision.get('rules_version')} → {applied['version']}）")
        lines.append("")
        lines.append("确认无误后执行 `main.py --mode evolve --commit` 才会生效。")
        lines.append("")
        for c in applied["changes"]:
            lines.append(f"- **{c['mode']}** `{c['type']}`：{c['from']} → {c['to']}")
            lines.append(f"  - {c['reason']}")
        lines.append("")
    elif applied.get("applied"):
        lines.append(f"✅ 已应用，版本 {decision.get('rules_version')} → **{applied['version']}**")
        lines.append("")
        for c in applied["changes"]:
            lines.append(f"- **{c['mode']}** `{c['type']}`：{c['from']} → {c['to']}")
            lines.append(f"  - {c['reason']}")
        lines.append("")
    else:
        lines.append("**本次不改规则。**")
        lines.append("")
    for n in decision.get("notes", []):
        lines.append(f"- {n}")
    lines.append("")
    lines.append("---")
    lines.append("*以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。*")
    return "\n".join(lines)


def check_and_apply(day: str, commit: bool = False) -> Dict[str, Any]:
    """每日总结调用的自动调参入口。

    判据只用**实盘验证台账**（data/ledger.json）。样本不够时直接跳过重型计算，
    如实说明「不改规则」，不为了显得勤快而硬调参。
    """
    verified = _verified_from_ledger()
    notes: List[str] = []
    enough = False
    for mode in ("0927", "1430"):
        v = verified.get(mode, [])
        n, d = len(v), len({p["day"] for p in v})
        if n >= CRITERIA["min_samples"] and d >= CRITERIA["min_days"]:
            enough = True
        else:
            notes.append(f"{mode}：已验证 {n} 只 / {d} 天，低于门槛"
                         f"（{CRITERIA['min_samples']} 只 / {CRITERIA['min_days']} 天）→ 不改规则")
    if not enough:
        return {"applied": False, "changes": [], "notes": notes, "version": load_cfg().get("version")}

    led = ledger_series(verified)
    decision = decide(pd.DataFrame(), verified, {"ok": False, "reason": "实盘台账优先"}, led)
    applied = apply(decision, dry_run=not commit)
    return {"applied": bool(applied.get("applied") and commit),
            "dry_run": bool(applied.get("applied") and not commit),
            "changes": applied.get("changes", []),
            "notes": decision.get("notes", []),
            "version": applied.get("version")}


def run(dry_run: bool = True, start: str = "20260701") -> int:
    cfg = load_cfg()
    series = daily_series(start)
    verified = _verified_from_ledger()
    drift = factor_drift(cfg, start)
    decision = decide(series, verified, drift)
    applied = apply(decision, dry_run=dry_run)

    report = render(series, verified, drift, decision, applied)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"进化_{datetime.now().strftime('%Y%m%d')}.md").write_text(
        report, encoding="utf-8")

    if not dry_run:
        prop = []
        if PROPOSALS.exists():
            try:
                prop = json.loads(PROPOSALS.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                prop = []
        prop.append({"ts": decision["ts"], "version": cfg["version"],
                     "actions": decision["actions"], "notes": decision["notes"],
                     "applied": applied.get("applied", False)})
        tmp = PROPOSALS.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(prop, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(PROPOSALS)

    print(report)
    return 0


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="独立选股系统 · 进化")
    ap.add_argument("--commit", action="store_true", help="真正写入 config（默认 dry-run）")
    ap.add_argument("--start", default="20260701")
    args = ap.parse_args()
    return run(dry_run=not args.commit, start=args.start)


if __name__ == "__main__":
    raise SystemExit(main())
