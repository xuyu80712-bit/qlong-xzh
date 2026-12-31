"""最终规则候选的分年稳健性检验（防过拟合）。

输出 data/research_final.json，并打印分年表。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "data" / "panel_features.parquet"
OUT = ROOT / "data" / "research_final.json"


def stat(sub, col):
    s = sub[col].dropna()
    if len(s) < 30:
        return None
    return {"n": int(len(s)), "win": round(float((s > 0).mean()), 3),
            "mean": round(float(s.mean()), 4), "med": round(float(s.median()), 4)}


def main() -> None:
    df = pd.read_parquet(FEAT).sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    g = df.groupby("ts_code", sort=False)
    prev = {c: g[c].shift(1) for c in ("pct_chg", "vol_ratio", "turnover_rate", "close_pos",
                                       "limit_up", "yizi", "amount", "circ_mv")}
    for c in ("limit_up", "yizi"):
        prev[c] = prev[c].fillna(0).astype(bool)
    gap = df["open"] / df["pre_close"] - 1

    base = (df["mainboard"] & ~df["is_st"] & df["close"].between(4, 15)
            & (df["circ_mv"] < 2.5e6) & df["amount"].notna())

    # ---- 09:27 规则（T 开盘价买入）----
    s_prev = base & prev["pct_chg"].between(5, 9.5) & ~prev["limit_up"]
    rule_0927 = s_prev & gap.between(0.01, 0.04) & (prev["amount"] < 3e5) & (prev["close_pos"] > 0.8)
    rule_0927_v2 = s_prev & gap.between(0.01, 0.04) & (prev["amount"] < 3e5)
    rule_0927_v3 = s_prev & gap.between(0.0, 0.02) & (prev["amount"] < 3e5) & (prev["close_pos"] > 0.8)

    # ---- 14:30 规则（T 收盘价买入）----
    e0 = base & df["pct_chg"].between(2, 5) & (df["vol_ratio"] > 1.2) \
        & df["turnover_rate"].between(3, 15) & (df["close_pos"] > 0.6)
    rule_1430 = e0 & (df["circ_mv"] < 5e5) & (df["amount"] < 2e5) \
        & df["vol_ratio"].between(1.2, 2.5) & df["turnover_rate"].between(3, 8)
    rule_1430_v2 = e0 & (df["circ_mv"] < 5e5) & (df["amount"] < 2e5)
    rule_1430_v3 = e0 & df["vol_ratio"].between(1.2, 2.5) & df["turnover_rate"].between(3, 8)

    df["_year"] = df["trade_date"].str[:4]
    out = {"baseline": {}, "rules": {}}
    for col in ("ret_open2close", "ret_close2n1close", "ret_n1high"):
        out["baseline"][col] = stat(df[df["mainboard"]], col)

    for name, mask, col in [
        ("0927_v1", rule_0927, "ret_open2close"),
        ("0927_v2", rule_0927_v2, "ret_open2close"),
        ("0927_v3", rule_0927_v3, "ret_open2close"),
        ("1430_v1", rule_1430, "ret_close2n1close"),
        ("1430_v2", rule_1430_v2, "ret_close2n1close"),
        ("1430_v3", rule_1430_v3, "ret_close2n1close"),
    ]:
        sub = df[mask]
        rec = {"overall": stat(sub, col), "field": col, "by_year": {}}
        for y, part in sub.groupby("_year"):
            rec["by_year"][y] = stat(part, col)
        # 同时给出“次日最高≥4%”的命中率（老板关心的口径）
        s_high = (sub["ret_n1high"] >= 0.04).dropna()
        rec["hit4_n1high"] = round(float(s_high.mean()), 3) if len(s_high) else None
        rec["hit4_n"] = int(len(s_high))
        out["rules"][name] = rec

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("== 基线（全主板）==")
    for k, v in out["baseline"].items():
        if v:
            print(f"  {k:<22} n={v['n']} win={v['win']} mean={v['mean']:+.4f}")
    print("\n== 规则 ==")
    for k, v in out["rules"].items():
        o = v["overall"]
        print(f"\n[{k}] 字段={v['field']} 全样本 n={o['n']} win={o['win']} mean={o['mean']:+.4f} "
              f"次日最高≥4%命中={v['hit4_n1high']} (n={v['hit4_n']})")
        for y, yv in sorted(v["by_year"].items()):
            if yv:
                print(f"    {y}: n={yv['n']:<6} win={yv['win']} mean={yv['mean']:+.4f}")


if __name__ == "__main__":
    main()
