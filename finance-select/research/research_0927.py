"""09:27 竞价规则的补充实证：找「开盘价买入」正期望的组合。

只读本地 panel_features.parquet，输出 data/research_0927.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "data" / "panel_features.parquet"
OUT = ROOT / "data" / "research_0927.json"


def main() -> None:
    df = pd.read_parquet(FEAT)
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    g = df.groupby("ts_code", sort=False)
    prev = {c: g[c].shift(1) for c in ("pct_chg", "vol_ratio", "turnover_rate", "close_pos",
                                       "limit_up", "yizi", "close", "high", "low", "amount",
                                       "circ_mv", "open")}
    for c in ("limit_up", "yizi"):
        prev[c] = prev[c].fillna(0).astype(bool)
    gap = df["open"] / df["pre_close"] - 1
    base = (df["mainboard"] & ~df["is_st"] & df["close"].between(4, 15)
            & (df["circ_mv"] < 2.5e6) & df["amount"].notna())

    res = []

    def add(name, mask):
        s = df.loc[mask, "ret_open2close"].dropna()
        s2 = df.loc[mask, "ret_open2n1close"].dropna()
        if len(s) < 200:
            return
        res.append({
            "rule": name, "n": int(len(s)),
            "win": round(float((s > 0).mean()), 4),
            "mean": round(float(s.mean()), 4),
            "med": round(float(s.median()), 4),
            "win2": round(float((s2 > 0).mean()), 4),
            "mean2": round(float(s2.mean()), 4),
        })

    # 昨日涨停 + 高开各档 + 叠加过滤
    y_lu = base & prev["limit_up"] & ~prev["yizi"]
    for lo, hi in ((0.0, 0.02), (0.02, 0.04), (0.04, 0.06)):
        add(f"昨涨停+高开{lo:.0%}~{hi:.0%}", y_lu & gap.between(lo, hi))
    add("昨涨停+高开0~4%", y_lu & gap.between(0.0, 0.04))
    add("昨涨停+高开0~4%+小市值<60亿", y_lu & gap.between(0, 0.04) & (prev["circ_mv"] < 6e5))
    add("昨涨停+高开0~4%+昨换手3~10", y_lu & gap.between(0, 0.04) & prev["turnover_rate"].between(3, 10))
    add("昨涨停+高开0~4%+昨封板强度>0.9", y_lu & gap.between(0, 0.04) & (prev["close_pos"] > 0.9))
    add("昨涨停+高开0~4%+昨量比1.5~4", y_lu & gap.between(0, 0.04) & prev["vol_ratio"].between(1.5, 4))

    # 昨日强势非涨停 + 高开
    y_strong = base & prev["pct_chg"].between(5, 9.5)
    for lo, hi in ((0.0, 0.01), (0.01, 0.02), (0.02, 0.04), (0.04, 0.06)):
        add(f"昨涨5~9.5%+高开{lo:.0%}~{hi:.0%}", y_strong & gap.between(lo, hi))
    add("昨涨5~9.5%+高开1~4%+昨量比>1.5", y_strong & gap.between(0.01, 0.04) & (prev["vol_ratio"] > 1.5))
    add("昨涨5~9.5%+高开1~4%+昨换手5~15", y_strong & gap.between(0.01, 0.04) & prev["turnover_rate"].between(5, 15))
    add("昨涨5~9.5%+高开1~4%+小市值<60亿", y_strong & gap.between(0.01, 0.04) & (prev["circ_mv"] < 6e5))
    add("昨涨5~9.5%+高开1~4%+昨收盘位置>0.8", y_strong & gap.between(0.01, 0.04) & (prev["close_pos"] > 0.8))
    add("昨涨5~9.5%+高开1~4%+昨额<3亿", y_strong & gap.between(0.01, 0.04) & (prev["amount"] < 3e5))

    # 昨日中阳 + 温和高开
    y_mid = base & prev["pct_chg"].between(2, 5)
    add("昨涨2~5%+高开0~2%", y_mid & gap.between(0.0, 0.02))
    add("昨涨2~5%+高开0~2%+昨量比1.2~2.5", y_mid & gap.between(0, 0.02) & prev["vol_ratio"].between(1.2, 2.5))
    add("昨涨2~5%+高开0~2%+小市值<60亿", y_mid & gap.between(0, 0.02) & (prev["circ_mv"] < 6e5))

    # 昨日涨停次日低开（反包）
    add("昨涨停+低开-2~0%", y_lu & gap.between(-0.02, 0.0))

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    res.sort(key=lambda x: -x["mean"])
    for r in res:
        print(f"{r['rule']:<34}n={r['n']:>6} win={r['win']:.3f} mean={r['mean']:+.4f} "
              f"win2={r['win2']:.3f} mean2={r['mean2']:+.4f}")


if __name__ == "__main__":
    main()
