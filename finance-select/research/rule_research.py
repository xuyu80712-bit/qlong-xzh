"""研究脚本：用本地 Tushare 复权日线面板，实证检验本系统两套选股规则的基线胜率。

目的：不拍脑袋定阈值。所有规则版本都在 2024-01 ~ 2026-12 全样本上做条件收益统计，
再挑选「有正期望 + 样本量足够」的版本写入 config/rules_v1.json。

运行：
  python research/rule_research.py            # 生成 data/panel_cache.parquet + 研究结论
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]          # finance-select/
PROJECT = ROOT.parent                                # G:\qlong-xzh
RAW = PROJECT / "var" / "factor_cache" / "raw"
CACHE = ROOT / "data" / "panel_cache.parquet"
OUT = ROOT / "data" / "research_result.json"

COLS = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
        "pct_chg", "vol", "amount", "turnover_rate", "pe_ttm", "pb",
        "total_mv", "circ_mv"]

MAINBOARD = ("600", "601", "603", "605", "000", "001", "002", "003")


def build_panel() -> pd.DataFrame:
    files = sorted(RAW.glob("*.parquet"))
    if not files:
        raise SystemExit(f"没有找到日线面板: {RAW}")
    frames = []
    for f in files:
        try:
            df = pd.read_parquet(f)
        except Exception:
            continue
        df = df[[c for c in COLS if c in df.columns]]
        frames.append(df)
    panel = pd.concat(frames, ignore_index=True)
    panel["trade_date"] = panel["trade_date"].astype(str)
    panel = panel.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    panel.to_parquet(CACHE, index=False)
    return panel


def load_basic() -> pd.DataFrame:
    b = pd.read_parquet(PROJECT / "var" / "factor_cache" / "stock_basic.parquet")
    b = b[["ts_code", "name", "industry", "market"]].copy()
    b["is_st"] = (b["name"].str.upper().str.contains("ST") | b["name"].str.contains("退")).fillna(False)
    return b


def add_features(panel: pd.DataFrame, basic: pd.DataFrame) -> pd.DataFrame:
    df = panel.merge(basic, on="ts_code", how="left")
    df["is_st"] = df["is_st"].fillna(False).astype(bool)
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    g = df.groupby("ts_code", sort=False)

    df["mainboard"] = df["ts_code"].str[:3].isin(MAINBOARD)
    df["vol_ma5"] = g["vol"].transform(lambda s: s.shift(1).rolling(5, min_periods=5).mean())
    df["vol_ratio"] = df["vol"] / df["vol_ma5"].replace(0, np.nan)
    df["close_pos"] = ((df["close"] - df["low"]) / (df["high"] - df["low"]).replace(0, np.nan))
    df["ma5"] = g["close"].transform(lambda s: s.rolling(5, min_periods=5).mean())
    df["ma10"] = g["close"].transform(lambda s: s.rolling(10, min_periods=10).mean())
    df["ma20"] = g["close"].transform(lambda s: s.rolling(20, min_periods=20).mean())
    df["high20"] = g["high"].transform(lambda s: s.rolling(20, min_periods=20).max())
    df["low20"] = g["low"].transform(lambda s: s.rolling(20, min_periods=20).min())
    df["limit_up"] = df["pct_chg"] >= 9.8
    df["yizi"] = df["limit_up"] & (df["open"] == df["high"]) & (df["high"] == df["low"])
    for win, tag in ((10, "lu_10d"), (5, "lu_5d"), (20, "lu_20d")):
        ser = g["limit_up"].transform(lambda s: s.shift(1).rolling(win, min_periods=1).max())
        df[tag] = ser.fillna(0).astype(bool)

    # 未来收益（T 日收盘买入 / T 日开盘买入）
    df["n1_open"] = g["open"].shift(-1)
    df["n1_high"] = g["high"].shift(-1)
    df["n1_low"] = g["low"].shift(-1)
    df["n1_close"] = g["close"].shift(-1)
    df["n1_pct"] = g["pct_chg"].shift(-1)
    df["n3_close"] = g["close"].shift(-3)
    df["ret_close2n1close"] = df["n1_close"] / df["close"] - 1.0
    df["ret_open2close"] = df["close"] / df["open"] - 1.0
    df["ret_open2n1close"] = df["n1_close"] / df["open"] - 1.0
    df["ret_open2n1high"] = df["n1_high"] / df["open"] - 1.0
    df["ret_n1open"] = df["n1_open"] / df["close"] - 1.0
    df["ret_n1high"] = df["n1_high"] / df["close"] - 1.0
    df["ret_n1low"] = df["n1_low"] / df["close"] - 1.0
    df["ret_n3close"] = df["n3_close"] / df["close"] - 1.0
    # 超额收益：减去当日全主板同口径均值（剥离市场整体涨跌）
    for col in ("ret_close2n1close", "ret_open2close", "ret_open2n1close",
                "ret_open2n1high", "ret_n1high", "ret_n1low", "ret_n3close"):
        day_mean = df.loc[df["mainboard"], ["trade_date", col]].groupby("trade_date")[col].transform("mean")
        df[col + "_ex"] = df[col] - day_mean
    return df


def stats(sub: pd.DataFrame, col: str) -> dict:
    s = sub[col].dropna()
    if len(s) == 0:
        return {}
    return {
        "n": int(len(s)),
        "win": round(float((s > 0).mean()), 4),
        "mean": round(float(s.mean()), 4),
        "median": round(float(s.median()), 4),
        "p25": round(float(s.quantile(0.25)), 4),
        "p75": round(float(s.quantile(0.75)), 4),
    }


def block(name: str, mask: pd.Series, df: pd.DataFrame, col: str) -> dict:
    sub = df[mask]
    r = stats(sub, col)
    r["rule"] = name
    r["field"] = col
    return r


def main() -> None:
    if CACHE.exists():
        panel = pd.read_parquet(CACHE)
    else:
        panel = build_panel()
    df = add_features(panel, load_basic())
    df.to_parquet(CACHE.with_name("panel_features.parquet"), index=False)

    # ---------- 市场基线（剥离大盘）----------
    mb = df[df["mainboard"] & ~df["is_st"]]
    base_res = {
        "ret_close2n1close": round(float(mb["ret_close2n1close"].mean()), 4),
        "ret_open2close": round(float(mb["ret_open2close"].mean()), 4),
        "ret_n1high": round(float(mb["ret_n1high"].mean()), 4),
        "ret_open2n1close": round(float(mb["ret_open2n1close"].mean()), 4),
        "ret_n1low": round(float(mb["ret_n1low"].mean()), 4),
    }

    # ---------- 公共硬门槛 ----------
    base = (df["mainboard"] & ~df["is_st"] & df["close"].between(4, 15)
            & (df["circ_mv"] < 2.5e6) & df["amount"].notna())

    res: list[dict] = []
    res.append({"rule": "全主板基线", "field": "ret_close2n1close", "base": base_res})

    # ---------- 14:30 尾盘（T 收盘价买入）----------
    m0 = base & df["pct_chg"].between(2, 5) & (df["vol_ratio"] > 1.2) \
        & df["turnover_rate"].between(3, 15) & (df["close_pos"] > 0.6)
    res.append(block("T1430_基础池", m0, df, "ret_close2n1close"))
    res.append(block("T1430_基础池", m0, df, "ret_n1high"))

    variants = {
        "B_多头排列": m0 & (df["close"] > df["ma5"]) & (df["ma5"] > df["ma20"]),
        "C_近10日有涨停": m0 & df["lu_10d"],
        "D_N字回调回升": m0 & (df["close"] / df["high20"] - 1).between(-0.25, -0.08)
                       & (df["close"] / df["low20"] - 1).between(0.03, 0.35),
        "E_多头+近10日涨停": m0 & (df["close"] > df["ma5"]) & (df["ma5"] > df["ma20"]) & df["lu_10d"],
        "F_成交额3亿+": m0 & (df["amount"] > 3e5),
        "G_多头+成交额3亿": m0 & (df["close"] > df["ma5"]) & (df["ma5"] > df["ma20"]) & (df["amount"] > 3e5),
    }
    for k, v in variants.items():
        res.append(block(k, v, df, "ret_close2n1close"))
        res.append(block(k, v, df, "ret_n1high"))

    # 尾盘池分层：量比分档 / 换手分档 / 收盘位置分档
    for lo, hi, tag in [(1.2, 1.8, "vr1.2_1.8"), (1.8, 2.5, "vr1.8_2.5"), (2.5, 99, "vr2.5+")]:
        m = m0 & (df["vol_ratio"].between(lo, hi))
        res.append(block("尾盘量比分档_" + tag, m, df, "ret_close2n1close"))
    for lo, hi, tag in [(3, 6, "to3_6"), (6, 10, "to6_10"), (10, 15, "to10_15")]:
        m = m0 & (df["turnover_rate"].between(lo, hi))
        res.append(block("尾盘换手分档_" + tag, m, df, "ret_close2n1close"))
    for lo, hi, tag in [(0.6, 0.8, "cp0.6_0.8"), (0.8, 0.95, "cp0.8_0.95"), (0.95, 1.01, "cp0.95_1")]:
        m = m0 & (df["close_pos"].between(lo, hi))
        res.append(block("尾盘收盘位置_" + tag, m, df, "ret_close2n1close"))

    # ---------- 09:27 竞价（T 开盘价买入）----------
    b0 = base & df["lu_5d"].shift(0).notna()  # placeholder to keep structure
    # 昨日涨停 -> 今日开盘涨幅
    prev_lu = df.groupby("ts_code")["limit_up"].shift(1).fillna(False).astype(bool)
    prev_yizi = df.groupby("ts_code")["yizi"].shift(1).fillna(False).astype(bool)
    prev_to = df.groupby("ts_code")["turnover_rate"].shift(1)
    prev_cp = df.groupby("ts_code")["close_pos"].shift(1)
    prev_vr = df.groupby("ts_code")["vol_ratio"].shift(1)
    gap = df["open"] / df["pre_close"] - 1

    a0 = base & prev_lu & gap.between(0.02, 0.06) & ~prev_yizi
    res.append(block("T0927_昨日涨停+高开2~6%", a0, df, "ret_open2close"))
    res.append(block("T0927_昨日涨停+高开2~6%", a0, df, "ret_open2n1close"))
    res.append(block("T0927_昨日涨停+高开2~6%", a0, df, "ret_open2n1high"))

    a1 = a0 & prev_to.between(5, 15) & (prev_cp > 0.9)
    res.append(block("T0927_+昨日充分换手封板", a1, df, "ret_open2close"))
    res.append(block("T0927_+昨日充分换手封板", a1, df, "ret_open2n1close"))

    a2 = a0 & (prev_vr > 1.5)
    res.append(block("T0927_+昨日放量", a2, df, "ret_open2close"))

    a3 = base & (df.groupby("ts_code")["pct_chg"].shift(1).between(5, 9.5)) \
        & gap.between(0.01, 0.04) & (prev_vr > 1.5)
    res.append(block("T0927_昨日强势非涨停+高开1~4%", a3, df, "ret_open2close"))
    res.append(block("T0927_昨日强势非涨停+高开1~4%", a3, df, "ret_open2n1close"))

    # ---------- 尾盘扩展实验 ----------
    exp = {}
    # 1) 涨停基因：不同回看窗口
    for w, tag in ((5, "lu5"), (10, "lu10"), (20, "lu20")):
        exp[f"基础池+近{w}日涨停"] = m0 & df[{"5": "lu_5d", "10": "lu_10d", "20": "lu_20d"}[str(w)]]
    # 2) 与涨停叠加其它条件
    exp["基础池+近10日涨停+多头"] = m0 & df["lu_10d"] & (df["close"] > df["ma5"]) & (df["ma5"] > df["ma20"])
    exp["基础池+近10日涨停+放量"] = m0 & df["lu_10d"] & (df["vol_ratio"] > 1.5)
    exp["基础池+近10日涨停+换手<8"] = m0 & df["lu_10d"] & (df["turnover_rate"] < 8)
    # 3) 量价细分：涨幅 × 量比 × 换手 分档
    for lo, hi, tag in [(2, 3, "chg2_3"), (3, 4, "chg3_4"), (4, 5, "chg4_5")]:
        exp[f"基础池_涨幅{tag}"] = m0 & df["pct_chg"].between(lo, hi)
    for lo, hi, tag in [(1.0, 1.5, "vr1_1.5"), (1.5, 2.0, "vr1.5_2")]:
        exp[f"基础池_量比{tag}"] = m0 & df["vol_ratio"].between(lo, hi)
    # 4) 中小市值分层
    for lo, hi, tag in [(0, 50, "mv<50"), (50, 100, "mv50_100"), (100, 150, "mv100_150"), (150, 250, "mv150_250")]:
        exp[f"基础池_流通市值{tag}亿"] = m0 & df["circ_mv"].between(lo * 1e4, hi * 1e4)
    # 5) 均线结构分层
    exp["基础池_站上MA5"] = m0 & (df["close"] > df["ma5"])
    exp["基础池_站上MA20"] = m0 & (df["close"] > df["ma20"])
    exp["基础池_MA5>MA20"] = m0 & (df["ma5"] > df["ma20"])
    # 6) 前日表现（反追高 / 追强）
    prev_chg = df.groupby("ts_code")["pct_chg"].shift(1)
    exp["基础池_前日下跌"] = m0 & (prev_chg < 0)
    exp["基础池_前日上涨"] = m0 & (prev_chg > 0)
    exp["基础池_前日涨2~7"] = m0 & prev_chg.between(2, 7)
    # 7) 换手 + 量比 + 涨幅 组合收紧
    exp["基础池_收紧(量比1.2~2.5+换手3~8)"] = m0 & df["vol_ratio"].between(1.2, 2.5) & df["turnover_rate"].between(3, 8)
    # 8) 20日新高回撤（N字细化）
    exp["基础池_回撤8~25%"] = m0 & ((df["close"] / df["high20"] - 1).between(-0.25, -0.08))
    exp["基础池_回撤8~25%+多头"] = exp["基础池_回撤8~25%"] & (df["close"] > df["ma20"])
    # 9) 成交额分层
    for lo, hi, tag in [(0, 2e5, "amt<2亿"), (2e5, 5e5, "amt2_5亿"), (5e5, 1e6, "amt5_10亿"), (1e6, 1e9, "amt>10亿")]:
        exp[f"基础池_成交额{tag}"] = m0 & df["amount"].between(lo, hi)
    # 10) 涨停基因 + 回撤 + 多头
    exp["基础池_近10日涨停+回撤8~25%"] = m0 & df["lu_10d"] & ((df["close"] / df["high20"] - 1).between(-0.25, -0.08))

    for k, v in exp.items():
        res.append(block(k, v, df, "ret_close2n1close"))
        res.append(block(k, v, df, "ret_n1high"))

    # 竞价高开分档
    for lo, hi, tag in [(0.0, 0.02, "gap0_2"), (0.02, 0.04, "gap2_4"), (0.04, 0.06, "gap4_6"), (0.06, 0.10, "gap6_10")]:
        m = base & prev_lu & gap.between(lo, hi) & ~prev_yizi
        res.append(block("竞价高开分档_" + tag, m, df, "ret_open2close"))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{'规则':<28}{'字段':<22}{'n':>7}{'胜率':>8}{'均值':>9}{'中位':>9}")
    for r in res:
        if "n" not in r:
            continue
        print(f"{r['rule']:<28}{r['field']:<22}{r['n']:>7}{r['win']:>8.3f}{r['mean']:>9.4f}{r['median']:>9.4f}")
    print("\n样本区间:", df["trade_date"].min(), "~", df["trade_date"].max(),
          "| 行数", len(df), "| 股票数", df["ts_code"].nunique())


if __name__ == "__main__":
    main()
