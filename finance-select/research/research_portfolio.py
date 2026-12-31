"""打分排序 + top3 组合回测（把「每日出 3 只」当成策略来跑，看真实成绩）。

思路：规则只负责圈出候选池，最终 3 只由打分排序选出。
这样既保证每天有票，也让排序本身接受检验。

输出 data/research_portfolio.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "data" / "panel_features.parquet"
OUT = ROOT / "data" / "research_portfolio.json"


def score_1430(df: pd.DataFrame) -> pd.Series:
    """尾盘打分：实证显示「小市值 + 小成交额 + 温和量比 + 温和换手」占优。"""
    s = pd.Series(0.0, index=df.index)
    s += 30 * (df["circ_mv"] < 5e5)                      # <50 亿
    s += 20 * (df["circ_mv"] < 3e5)                      # <30 亿（叠加）
    s += 30 * (df["amount"] < 2e5)                       # 成交额 < 2 亿
    s += 20 * df["vol_ratio"].between(1.2, 1.8)          # 温和放量
    s += 10 * df["vol_ratio"].between(1.8, 2.5)
    s += 15 * df["turnover_rate"].between(3, 6)          # 换手适中
    s += 8 * df["turnover_rate"].between(6, 8)
    s += 10 * df["close_pos"].between(0.8, 0.95)         # 尾盘位置健康
    s += 6 * (df["ma5"] > df["ma20"])                    # 中期多头
    s += 4 * (df["pct_chg"] >= 3)                        # 当日力度
    return s


def score_0927(df: pd.DataFrame, prev: dict) -> pd.Series:
    """盘前可见字段打分：T-1 的涨幅/量/额 + 当日竞价高开 gap。

    诊断显示 prev_chg 与 prev_amt 是最有效的两个方向（corr +0.14 / -0.026），
    小市值略优，prev_cp 与 prev_vr 呈非单调，故只给小权重。
    """
    s = pd.Series(0.0, index=df.index)
    s += 30 * prev["pct_chg"].between(8, 9.5)            # 昨日越强越好（未涨停区间上沿）
    s += 18 * prev["pct_chg"].between(7, 8)
    s += 8 * prev["pct_chg"].between(6, 7)
    s += 25 * (prev["amount"] < 1.5e5)                   # 昨日成交额 < 1.5 亿
    s += 15 * prev["amount"].between(1.5e5, 3e5)
    s += 10 * (prev["circ_mv"] < 6e5)                    # 小市值略优
    s += 10 * prev["vol_ratio"].between(1.5, 3)          # 温和放量
    s += 5 * prev["close_pos"].between(0.85, 0.98)
    return s


def run(df: pd.DataFrame, mask: pd.Series, score: pd.Series, col: str,
        top_n: int = 3) -> dict:
    """按日取打分前 top_n，等权，计算组合次日收益。"""
    sub = df[mask].copy()
    sub["_score"] = score[mask]
    picks = sub.sort_values(["trade_date", "_score"], ascending=[True, False]) \
               .groupby("trade_date").head(top_n)
    daily = picks.groupby("trade_date")[col].mean().dropna()
    daily_high = picks.groupby("trade_date")["ret_n1high"].mean().dropna()
    cum = (1 + daily).cumprod()
    return {
        "days": int(len(daily)),
        "avg_picks": round(float(picks.groupby("trade_date").size().mean()), 2),
        "win_day": round(float((daily > 0).mean()), 4),
        "mean_day": round(float(daily.mean()), 4),
        "median_day": round(float(daily.median()), 4),
        "cum_ret": round(float(cum.iloc[-1] - 1), 4) if len(cum) else None,
        "hit4_n1high": round(float((picks["ret_n1high"] >= 0.04).mean()), 4),
        "worst_day": round(float(daily.min()), 4),
        "best_day": round(float(daily.max()), 4),
        "by_year": {y: round(float(v.mean()), 4) for y, v in daily.groupby(daily.index.str[:4])},
    }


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

    out = {}

    # 尾盘
    e0 = base & df["pct_chg"].between(2, 5) & (df["vol_ratio"] > 1.2) \
        & df["turnover_rate"].between(3, 15) & (df["close_pos"] > 0.6)
    out["1430_base_top3"] = run(df, e0, score_1430(df), "ret_close2n1close")
    e1 = e0 & (df["circ_mv"] < 5e5) & (df["amount"] < 2e5)
    out["1430_narrow_top3"] = run(df, e1, score_1430(df), "ret_close2n1close")
    # 放宽版：换手 3~20，量比 >1.0
    e2 = base & df["pct_chg"].between(1.5, 5.5) & (df["vol_ratio"] > 1.0) \
        & df["turnover_rate"].between(3, 20) & (df["close_pos"] > 0.6)
    out["1430_wide_top3"] = run(df, e2, score_1430(df), "ret_close2n1close")

    # 竞价
    s_prev = base & prev["pct_chg"].between(5, 9.5) & ~prev["limit_up"]
    a0 = s_prev & gap.between(0.01, 0.04) & (prev["amount"] < 3e5)
    out["0927_base_top3"] = run(df, a0, score_0927(df, prev), "ret_open2close")
    a1 = s_prev & gap.between(0.0, 0.04) & (prev["amount"] < 3e5)
    out["0927_wide_top3"] = run(df, a1, score_0927(df, prev), "ret_open2close")

    # 对照：每日随机 3 只（基线）
    rng = np.random.default_rng(42)
    idx = df.index[base].to_numpy()
    samp = rng.choice(idx, size=(len(df["trade_date"].unique()), 3), replace=True)
    # 简单基线：全主板等权日均
    base_daily = df[base].groupby("trade_date")["ret_close2n1close"].mean().dropna()
    out["baseline_all_mainboard"] = {
        "days": int(len(base_daily)),
        "win_day": round(float((base_daily > 0).mean()), 4),
        "mean_day": round(float(base_daily.mean()), 4),
        "cum_ret": round(float((1 + base_daily).cumprod().iloc[-1] - 1), 4),
        "by_year": {y: round(float(v.mean()), 4) for y, v in base_daily.groupby(base_daily.index.str[:4])},
    }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in out.items():
        print(f"\n[{k}] 交易日={v['days']} 平均出票={v.get('avg_picks')} "
              f"日胜率={v['win_day']} 日均={v['mean_day']:+.4f} 累计={v['cum_ret']:+.2%}")
        print("   分年:", v["by_year"])


if __name__ == "__main__":
    main()
