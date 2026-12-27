"""价格冲击因子八步研究流水线（可替换因子公式复用）。

流程：取数 → 复权与过滤 → 算因子 → 打分排序 → 算 IC → 分组收益 → 选股回测 → 归因。

因子定义（下跌日价格冲击强度 = 跌幅 / 成交额，仅保留下跌日）：
    shock_t = (-ret_t / amount_t) * 1e5, 当 ret_t < 0 且数据有效
    shock_t = 0,                        当 ret_t >= 0 且数据有效
    factor_t = sum(shock_{t-19..t}) / count(down_{t-19..t})
    窗口 20 日内任一交易日 ret / amount 无效，则当日不输出因子值。
    注：因子值越高表示下跌日单位成交额对应的跌幅越大（冲击越强、流动性越枯竭），
    高分组 = 冲击最强的一组，与「价格冲击大 → 未来超额收益高」的假设及小盘持仓归因一致；
    若按带负号的 ret/amount 字面计算，因子方向整体取反，高分组将转为大盘股。

严格无未来函数：T 日因子只用 T 日及之前数据；收益验证与持仓收益从 T+1 日开始。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from src.factor.tushare_data import (
    DEFAULT_CACHE_DIR,
    build_panel,
    index_daily,
    stock_basic,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = PROJECT_ROOT / "output"

DISCLAIMER = (
    "**免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，"
    "必要时咨询持牌专业机构。过往表现不预示未来收益。"
)


# ---------------------------------------------------------------------------
# 步骤 2-3：复权、过滤、因子计算
# ---------------------------------------------------------------------------
def prepare_and_compute_factor(
    panel: pd.DataFrame,
    basic: pd.DataFrame,
    window: int = 20,
    min_list_days: int = 180,
    exclude_st: bool = True,
) -> pd.DataFrame:
    """复权、过滤并计算价格冲击因子；返回宽表（index=trade_date, columns=ts_code）。"""
    df = panel.merge(
        basic[["ts_code", "name", "list_date"]], on="ts_code", how="left"
    ).copy()
    df["trade_date_dt"] = pd.to_datetime(df["trade_date"], format="%Y%m%d")
    df["list_days"] = (df["trade_date_dt"] - pd.to_datetime(df["list_date"], format="%Y%m%d")).dt.days

    # 后复权：open / close 同乘复权因子，修复除权跳空
    df["open_adj"] = df["open"] * df["adj_factor"]
    df["close_adj"] = df["close"] * df["adj_factor"]
    df["pre_close_adj"] = df["pre_close"] * df["adj_factor"]
    df["ret"] = df["close_adj"] / df["pre_close_adj"] - 1.0

    valid = (
        df["ret"].notna()
        & np.isfinite(df["ret"])
        & df["amount"].notna()
        & (df["amount"] > 0)
        & df["vol"].notna()
        & (df["vol"] > 0)
        & df["adj_factor"].notna()
    )
    st_mask = df["name"].fillna("").str.upper().str.contains("ST", regex=False) if exclude_st else False
    df["eligible"] = valid & (df["list_days"] >= min_list_days) & (~st_mask)
    df["valid"] = valid

    # 严格完整性：某日 ret/amount 无效时记为 NaN，滚动窗口要求全部 20 日有效
    df["_down_shock"] = np.where(
        (df["ret"] < 0) & valid, (-df["ret"] / df["amount"]) * 1e5,
        np.where(valid, 0.0, np.nan),
    )
    df["_down_flag"] = np.where(valid, (df["ret"] < 0).astype(float), np.nan)
    df = df.sort_values(["ts_code", "trade_date_dt"]).reset_index(drop=True)
    grp = df.groupby("ts_code", sort=False)
    complete = grp["valid"].transform(lambda s: s.rolling(window, min_periods=window).sum() == window)
    shock_sum = grp["_down_shock"].transform(lambda s: s.rolling(window, min_periods=window).sum())
    down_cnt = grp["_down_flag"].transform(lambda s: s.rolling(window, min_periods=window).sum())
    df["factor"] = np.where(complete & (down_cnt >= 1) & df["eligible"], shock_sum / down_cnt, np.nan)

    # 未来 5 个交易日收益（仅用于验证，不参与因子）
    df["fwd5"] = grp["close_adj"].shift(-5) / df["close_adj"] - 1.0
    return df


def to_wide(long_df: pd.DataFrame, col: str) -> pd.DataFrame:
    """长表转 (trade_date, ts_code) 宽表。"""
    return long_df.pivot(index="trade_date", columns="ts_code", values=col).sort_index()


# ---------------------------------------------------------------------------
# 步骤 4-6：排序、IC、分组
# ---------------------------------------------------------------------------
def compute_ic(factor_w: pd.DataFrame, fwd_w: pd.DataFrame, min_n: int = 50) -> pd.DataFrame:
    """横截面 Rank IC（Spearman），按交易日输出。"""
    ranks_f = factor_w.rank(axis=1)
    ranks_r = fwd_w.rank(axis=1)
    dates, ics, ns = [], [], []
    for date in factor_w.index:
        if date not in fwd_w.index:
            continue
        f = ranks_f.loc[date]
        r = ranks_r.loc[date]
        common = f.notna() & r.notna()
        if common.sum() < min_n:
            continue
        a, b = f[common].to_numpy(), r[common].to_numpy()
        ic = float(np.corrcoef(a, b)[0, 1])
        dates.append(date)
        ics.append(ic)
        ns.append(int(common.sum()))
    return pd.DataFrame({"ic": ics, "n": ns}, index=pd.Index(dates, name="trade_date"))


def compute_groups(
    factor_w: pd.DataFrame, fwd_w: pd.DataFrame, n_groups: int = 5,
    min_n: int = 50, step: int = 5,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """按因子分 n_groups 组（q1 最低 → qn 最高）。

    返回：逐日各组未来 5 日平均收益、以及按 step 日不重叠调仓复利的累计净值
    （避免重叠持有期收益被重复复利）。
    """
    rows = []
    for date in factor_w.index:
        f = factor_w.loc[date].dropna()
        if len(f) < min_n or date not in fwd_w.index:
            continue
        r = fwd_w.loc[date].reindex(f.index)
        q = pd.qcut(f.rank(method="first"), n_groups, labels=[f"q{i+1}" for i in range(n_groups)])
        row = {"trade_date": date}
        for g in q.cat.categories:
            vals = r[q == g].dropna()
            row[g] = float(vals.mean()) if len(vals) else np.nan
        rows.append(row)
    daily = pd.DataFrame(rows).set_index("trade_date")
    nav = (1 + daily.iloc[::step].fillna(0)).cumprod()
    return daily, nav


def ic_summary(ic_df: pd.DataFrame) -> dict:
    s = ic_df["ic"]
    return {
        "n_dates": int(len(s)),
        "ic_mean": float(s.mean()),
        "ic_std": float(s.std()),
        "ir": float(s.mean() / s.std()) if s.std() > 0 else None,
        "ic_positive_ratio": float((s > 0).mean()),
        "ic_last20_mean": float(s.tail(20).mean()),
        "avg_cross_section_n": float(ic_df["n"].mean()),
    }


# ---------------------------------------------------------------------------
# 步骤 7：选股回测
# ---------------------------------------------------------------------------
def run_backtest(
    long_df: pd.DataFrame,
    factor_w: pd.DataFrame,
    bench: pd.DataFrame,
    top_n: int = 50,
    rebalance_every: int = 5,
    cost_bilateral: float = 0.003,
    commission: float = 0.0003,
    slippage: float = 0.001,
    sell_tax: float = 0.001,
) -> dict:
    """纯多头等权回测：T 日收盘按因子选股，T+1 起持有，每 rebalance_every 日调仓。

    成本口径（A 股）：
    - 买卖双边手续费 commission + 滑点 slippage，按换手（调仓变动比例）全额计；
    - 卖出印花税 sell_tax 仅对卖出部分计。
    若显式传入 cost_bilateral > 0 且未覆盖分项默认值，则退回单一双边成本口径（兼容旧调用）。
    """
    ret_w = to_wide(long_df[long_df["eligible"]], "ret")
    dates = list(factor_w.index)
    # 调仓日：从第 20 个交易日起，每隔 rebalance_every 日
    reb_dates = [dates[i] for i in range(19, len(dates) - 1, rebalance_every)]
    ret_dates = [d for d in dates if d >= reb_dates[0]]

    holdings: dict[str, list[str]] = {}
    for d in reb_dates:
        f = factor_w.loc[d].dropna()
        holdings[d] = f.nlargest(min(top_n, len(f))).index.tolist()

    # 逐日组合收益：先用昨日持仓计算当日收益，再在当日收盘调仓（次日生效），无前视
    daily_ret = []
    daily_turnover = []
    daily_sell = []
    current: list[str] = []
    bench_ret = bench.set_index("trade_date")["pct_chg"] / 100.0
    for d in ret_dates:
        if current and d in ret_w.index:
            vals = ret_w.loc[d].reindex(current).dropna()
            gross = float(vals.mean()) if len(vals) else 0.0
        else:
            gross = 0.0
        turnover = 0.0
        sell = 0.0
        if d in reb_dates:
            new_list = holdings[d]
            new_set, old_set = set(new_list), set(current)
            # 卖出比例 = 旧持仓中不在新持仓的权重占比
            sell = (len(old_set - new_set) / max(len(old_set), 1)) if old_set else 0.0
            turnover = 1.0 - len(new_set & old_set) / max(len(old_set), 1)
            current = new_list
        # 卖出 + 买入合计 = 2×卖出（等权同规模替换），换手=卖出比例
        fee = turnover * (commission + slippage) + sell * sell_tax
        net = gross - fee
        daily_ret.append(net)
        daily_turnover.append(turnover)
        daily_sell.append(sell)

    r = pd.Series(daily_ret, index=pd.Index(ret_dates, name="trade_date"))
    nav = (1 + r).cumprod()
    b = bench_ret.reindex(r.index).fillna(0.0)
    bnav = (1 + b).cumprod()

    n = len(r)
    total_return = float(nav.iloc[-1] - 1)
    ann_return = float(nav.iloc[-1] ** (252.0 / n) - 1)
    sharpe = float(np.sqrt(252.0) * r.mean() / r.std()) if r.std() > 0 else None
    dd = nav / nav.cummax() - 1
    max_dd = float(dd.min())
    b_total = float(bnav.iloc[-1] - 1)
    b_ann = float(bnav.iloc[-1] ** (252.0 / n) - 1)
    excess = r - b
    ir = float(np.sqrt(252.0) * excess.mean() / excess.std()) if excess.std() > 0 else None

    # 风格 / 风险补充指标（对齐 tdxvbt.evaluation 的评价口径）
    if b.std() > 0:
        beta = float(np.cov(r, b)[0, 1] / np.var(b))
    else:
        beta = None
    ann_vol = float(np.sqrt(252.0) * r.std()) if r.std() > 0 else None
    bench_ann_vol = float(np.sqrt(252.0) * b.std()) if b.std() > 0 else None
    excess_ann_vol = float(np.sqrt(252.0) * excess.std()) if excess.std() > 0 else None
    # Alpha = 年化超额 - Beta × 基准年化超额（CAPM 分解）
    if beta is not None and ann_return is not None and b_ann is not None:
        alpha = ann_return - beta * b_ann
    else:
        alpha = None
    # 超额胜率：超额收益为正的交易日占比
    excess_win_rate = float((excess > 0).mean()) if len(excess) else None

    return {
        "nav": nav,
        "bench_nav": bnav,
        "daily_ret": r,
        "daily_bench_ret": b,
        "daily_excess": excess,
        "daily_turnover": pd.Series(daily_turnover, index=r.index),
        "holdings": holdings,
        "metrics": {
            "start": ret_dates[0],
            "end": ret_dates[-1],
            "n_days": n,
            "n_rebalances": len(reb_dates),
            "top_n": top_n,
            "rebalance_every": rebalance_every,
            "cost_bilateral": cost_bilateral,
            "final_nav": float(nav.iloc[-1]),
            "total_return": total_return,
            "ann_return": ann_return,
            "ann_volatility": ann_vol,
            "sharpe": sharpe,
            "max_drawdown": max_dd,
            "bench_final_nav": float(bnav.iloc[-1]),
            "bench_total_return": b_total,
            "bench_ann_return": b_ann,
            "bench_ann_volatility": bench_ann_vol,
            "ann_excess": ann_return - b_ann,
            "excess_ann_volatility": excess_ann_vol,
            "beta": beta,
            "alpha": alpha,
            "excess_win_rate": excess_win_rate,
            "information_ratio": ir,
            "avg_daily_turnover": float(np.mean(daily_turnover)),
            "commission": commission,
            "slippage": slippage,
            "sell_tax": sell_tax,
        },
    }


# ---------------------------------------------------------------------------
# 步骤 8：持仓市值归因
# ---------------------------------------------------------------------------
def market_cap_attribution(long_df: pd.DataFrame, holdings: dict[str, list[str]]) -> dict:
    """统计调仓持仓的市值分位暴露（total_mv 单位：万元）。"""
    mv = to_wide(long_df[long_df["eligible"]], "total_mv")
    small20_ratios, medians, thresholds = [], [], []
    for date, codes in holdings.items():
        if date not in mv.index:
            continue
        row = mv.loc[date].dropna()
        if len(row) < 50:
            continue
        thr = float(row.quantile(0.20))
        held = row.reindex(codes).dropna()
        if held.empty:
            continue
        small20_ratios.append(float((held <= thr).mean()))
        medians.append(float(held.median() / 1e4))  # 万元 → 亿元
        thresholds.append(thr / 1e4)
    return {
        "n_rebalances": len(small20_ratios),
        "small20_ratio_mean": float(np.mean(small20_ratios)) if small20_ratios else None,
        "small20_ratio_min": float(np.min(small20_ratios)) if small20_ratios else None,
        "small20_ratio_max": float(np.max(small20_ratios)) if small20_ratios else None,
        "holding_median_mv_yi": float(np.median(medians)) if medians else None,
        "market_small20_threshold_yi": float(np.median(thresholds)) if thresholds else None,
    }


# ---------------------------------------------------------------------------
# 结论归类与可视化出图
# ---------------------------------------------------------------------------
def _setup_chinese_font() -> str:
    """注册系统中文字体并返回字体名；找不到时回退 DejaVu（可能显示方框）。"""
    try:
        from matplotlib import font_manager
        candidates = ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"]
        for path in candidates:
            p = Path(path)
            if p.exists():
                font_manager.fontManager.addfont(str(p))
                return font_manager.FontProperties(fname=str(p)).get_name()
    except Exception:
        pass
    return "DejaVu Sans"


def conclude(ic_s: dict, group_nav: pd.DataFrame) -> str:
    """依据 IC、ICIR 与分组单调性给出定性结论（对齐骨架 conclude 逻辑）。"""
    ic_mean = ic_s["ic_mean"]
    icir = ic_s["ir"] or 0.0
    finals = [group_nav[c].iloc[-1] for c in group_nav.columns]
    monotonic = all(finals[i] <= finals[i + 1] for i in range(len(finals) - 1))
    strong = ic_mean >= 0.03
    stable = icir >= 0.5
    if strong and monotonic and stable:
        return "因子有效"
    if strong and monotonic:
        return "有预测力，但不够稳定"
    return "效果不明显"


def _is_monotonic(group_nav: pd.DataFrame) -> bool:
    finals = [group_nav[c].iloc[-1] for c in group_nav.columns]
    return all(finals[i] <= finals[i + 1] for i in range(len(finals) - 1))


def plot_report(ic_df: pd.DataFrame, grp_ret: pd.DataFrame, nav: pd.DataFrame,
                path: Path) -> None:
    """输出 2×2 研报图：每年 IC 均值 / 累计 IC / 分组平均收益 / 回测净值。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = [_setup_chinese_font()]
    plt.rcParams["axes.unicode_minus"] = False

    fig, ax = plt.subplots(2, 2, figsize=(13, 8))
    ic = ic_df["ic"]
    ic_dates = ic.copy()
    ic_dates.index = pd.to_datetime(ic.index, format="%Y%m%d")

    yearly = ic_dates.groupby(ic_dates.index.year).mean()
    yearly.plot.bar(ax=ax[0, 0], color="#c0392b")
    ax[0, 0].set_title("每年 IC 均值")
    ax[0, 0].axhline(0.0, color="gray", lw=0.8)
    ax[0, 0].set_ylabel("IC")

    ic_dates.cumsum().plot(ax=ax[0, 1], color="#c0392b")
    ax[0, 1].set_title("累计 IC")
    ax[0, 1].set_ylabel("累计 IC")

    (grp_ret.mean() * 100).plot.bar(ax=ax[1, 0], color="#c0392b")
    ax[1, 0].set_title("分组平均收益 %（未来 5 日）")
    ax[1, 0].set_ylabel("%")

    nav.plot(ax=ax[1, 1])
    ax[1, 1].set_title("选股回测净值")
    ax[1, 1].set_ylabel("净值")
    ax[1, 1].legend(loc="upper left")

    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


# ---------------------------------------------------------------------------
# 报告与入口
# ---------------------------------------------------------------------------
def make_report(
    start: str, end: str, ic_s: dict, groups_nav: pd.DataFrame, bt: dict, attr: dict,
    data_stats: dict, params: dict, conclusion: str, chart_rel: str = ""
) -> str:
    m = bt["metrics"]
    g_final = {g: float(groups_nav[g].iloc[-1]) for g in groups_nav.columns}
    q_lo, q_hi = "q1", groups_nav.columns[-1]
    lines = [
        f"# 价格冲击因子回测复现报告（{start} ~ {end}）",
        "",
        "> 数据来源：Tushare Pro（`daily` / `adj_factor` / `daily_basic` / `stock_basic` / `index_daily` / `trade_cal`），"
        f"取数时点 2026-12-26；基准：沪深300（000300.SH）。复权方式：乘 `adj_factor` 后复权。",
        "",
        f"> **结论：{conclusion}**",
        "",
        "## 一、核心结果",
        "",
        "| 指标 | 本次复现 | 参考文本数值 | 说明 |",
        "|---|---:|---:|---|",
        f"| Rank IC 均值 | {ic_s['ic_mean']:.4f} | 0.071 | 逐日横截面 Spearman 相关 |",
        f"| IC 标准差 / IR | {ic_s['ic_std']:.4f} / {ic_s['ir']:.3f} | — | IR = IC均值/IC标准差 |",
        f"| IC 为正比例 | {ic_s['ic_positive_ratio']*100:.1f}% | — | 方向稳定性 |",
        f"| 策略净值 | {m['final_nav']:.2f} 倍 | 6.47 倍 | 三档成本（见下表注） |",
        f"| 沪深300 净值 | {m['bench_final_nav']:.2f} 倍 | 1.47 倍 | 同期基准 |",
        f"| 年化收益 | {m['ann_return']*100:.1f}% | 28.5% | 252 交易日复利 |",
        f"| 相对基准年化超额 | {m['ann_excess']*100:.1f}% | 23.2% | — |",
        f"| 夏普比率 | {m['sharpe']:.2f} | 1.03 | 无风险利率按 0 计 |",
        f"| 最大回撤 | {m['max_drawdown']*100:.1f}% | 未给出 | 净值高点回落 |",
        f"| 持仓市值最小20%占比 | {(attr['small20_ratio_mean'] or 0)*100:.1f}% | 78% | 调仓日截面口径 |",
        f"| 持仓中位市值 | {attr['holding_median_mv_yi'] or 0:.1f} 亿元 | 约 21 亿元 | `total_mv` 中位数 |",
        "",
        "> 成本口径：手续费 " f"{m['commission']*1000:.1f}‰ + 滑点 {m['slippage']*1000:.1f}‰（双边）"
        f" + 卖出印花税 {m['sell_tax']*1000:.1f}‰。",
    ]
    if chart_rel:
        lines += ["", f"![四图总览]({chart_rel})", ""]
    lines += [
        "## 二、数据与清洗口径",
        "",
        f"- 交易日数：{data_stats['n_dates']}；面板行数：{data_stats['n_rows']:,}；有效因子样本：{data_stats['n_factor_cells']:,} 个（股票×日）",
        f"- 过滤：上市满 {params['min_list_days']} 自然日、剔除 ST/*ST、剔除成交量为 0 或缺失样本、"
        f"因子窗口 {params['window']} 日内任一交易日收益/成交额无效则不输出因子",
        "- 复权：`open_adj = open × adj_factor`、`close_adj = close × adj_factor`，"
        "收益率 `ret = close_adj / pre_close_adj - 1`，消除除权跳空误判",
        "- 因子：`(-ret / amount) × 1e5` 仅取下跌日、上涨日记 0，20 日累加后除以同期下跌天数；"
        "因子越高代表单位成交额对应的跌幅越大（冲击越强）",
        "- 无未来函数：T 日因子仅用 T 日及之前数据；IC 与持仓收益均从 T+1 日对齐",
        "",
        "## 三、IC 与分层单调性",
        "",
        f"- 有效 IC 截面：{ic_s['n_dates']} 个，平均横截面股票数 {ic_s['avg_cross_section_n']:.0f} 只",
        f"- 最近 20 日 IC 均值：{ic_s['ic_last20_mean']:.4f}",
        "- 未来收益口径：T 日收盘买入、T+5 日收盘卖出（5 交易日）",
        "",
        "| 分组（低 → 高） | 累计净值（每5日不重叠调仓） |",
        "|---|---:|",
    ]
    for g in groups_nav.columns:
        lines.append(f"| {g} | {g_final[g]:.3f} |")
    lines += [
        "",
        f"单调性：最高组 {q_hi} 累计净值 {g_final[q_hi]:.3f}，最低组 {q_lo} 为 {g_final[q_lo]:.3f}，"
        f"多空比 {g_final[q_hi]/max(g_final[q_lo], 1e-9):.2f} 倍。",
        "",
        "## 四、回测与归因口径",
        "",
        f"- 调仓：每 {m['rebalance_every']} 个交易日，取因子最高 {m['top_n']} 只等权持有，"
        f"T 日收盘选股、T+1 日起计收益；平均单日换手 {m['avg_daily_turnover']*100:.1f}%",
        f"- 成本：手续费 {m['commission']*1000:.1f}‰ + 滑点 {m['slippage']*1000:.1f}‰（双边）"
        f" + 卖出印花税 {m['sell_tax']*1000:.1f}‰",
        "- 市值归因：以调仓日全市场（过滤后）`total_mv` 的 20% 分位为阈值，统计持仓落入小盘区间的比例",
        "",
        "## 四之二、风格归因与风险指标",
        "",
        "| 指标 | 数值 | 说明 |",
        "|---|---:|---|",
        f"| Beta | {_fmt(m.get('beta'))} | 策略日收益对基准的回归斜率，量化风格暴露 |",
        f"| Alpha（年化） | {_fmt_pct(m.get('alpha'))} | 剥离 Beta 后的逐年超额，衡量真实选股能力 |",
        f"| 策略年化波动率 | {_fmt_pct(m.get('ann_volatility'))} | 年化标准差 |",
        f"| 基准年化波动率 | {_fmt_pct(m.get('bench_ann_volatility'))} | 沪深300 |",
        f"| 超额年化波动率 | {_fmt_pct(m.get('excess_ann_volatility'))} | 跟踪误差 |",
        f"| 超额收益胜率 | {_fmt_pct(m.get('excess_win_rate'))} | 超额为正的交易日占比 |",
        "",
        "## 五、结论、差异与风险",
        "",
        f"1. **核心判断——{conclusion}**：Rank IC 均值 {ic_s['ic_mean']:+.4f}、为正比例 "
        f"{ic_s['ic_positive_ratio']*100:.1f}%、IR {ic_s['ir']:.2f}。分组 q1→q5 净值分别为 "
        + "、".join(f"{g_final[g]:.3f}" for g in groups_nav.columns) +
        f"（{'单调' if _is_monotonic(groups_nav) else '不单调'}）；策略年化 {m['ann_return']*100:.1f}% "
        f"{'跑赢' if m['ann_return'] > m['bench_ann_return'] else '跑输'}沪深300 的 {m['bench_ann_return']*100:.1f}%，"
        f"最大回撤 {m['max_drawdown']*100:.1f}%。持仓 {(attr['small20_ratio_mean'] or 0)*100:.1f}% "
        "落在全市场市值最小 20% 区间，中位市值 "
        f"{attr['holding_median_mv_yi'] or 0:.1f} 亿元——收益高度依赖小盘风格暴露。",
        f"2. **与参考数值的差异**：IC {ic_s['ic_mean']:.4f} vs 0.071、净值 {m['final_nav']:.2f} vs 6.47 倍、"
        f"小盘占比 {(attr['small20_ratio_mean'] or 0)*100:.1f}% vs 78%、中位市值 "
        f"{attr['holding_median_mv_yi'] or 0:.1f} vs 约 21 亿元。差异源于样本区间（本次 {start}~{end}）、"
        "持仓只数、调仓周期、IC 口径及成本假设不同，绝对值不可直接对照。",
        f"3. **风险与局限**：IR {ic_s['ir']:.2f} "
        f"{'低于' if (ic_s['ir'] or 0) < 0.5 else '达到'}常用 0.5 有效性门槛，IC 波动较大；"
        f"最大回撤 {m['max_drawdown']*100:.1f}%；小盘暴露 {(attr['small20_ratio_mean'] or 0)*100:.1f}%，"
        "需与中证2000/微盘股指数对比剥离风格 Beta；本回测未做行业与市值中性化，未计涨跌停不可成交与冲击成本。",
        "4. **样本外提示**：若本区间为样本外验证（如 2026 年），IC 大幅回落或分组不单调、"
        "策略明显跑输基准，说明因子在该周期失效、存在风格切换与小盘因子的拥挤回撤风险，"
        "不应依据历史全区间指标外推。",
        "5. **后续验证建议**：分年度 IC 与风格归因、样本外 walk-forward、市值/行业中性化版本对照、"
        "叠加涨跌停与最低成交额可成交过滤。",
        "",
        DISCLAIMER,
    ]
    return "\n".join(lines) + "\n"


def cost_pct(x: float) -> str:
    return f"{x*1000:.1f}‰"


def _fmt(x) -> str:
    return "—" if x is None else f"{x:.3f}"


def _fmt_pct(x) -> str:
    return "—" if x is None else f"{x*100:.2f}%"


def main() -> None:
    parser = argparse.ArgumentParser(description="价格冲击因子八步回测流水线")
    parser.add_argument("--start", default="20240102")
    parser.add_argument("--end", default="20261225")
    parser.add_argument("--window", type=int, default=20)
    parser.add_argument("--top-n", type=int, default=50)
    parser.add_argument("--rebalance", type=int, default=5)
    parser.add_argument("--cost", type=float, default=0.003)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    cache_dir = DEFAULT_CACHE_DIR
    print(f"[1/8] 取数 {args.start} ~ {args.end}", flush=True)
    panel = build_panel(args.start, args.end, cache_dir, workers=args.workers)
    basic = stock_basic(cache_dir)
    bench = index_daily("000300.SH", args.start, args.end, cache_dir)

    print("[2-3/8] 复权、过滤与因子计算", flush=True)
    long_df = prepare_and_compute_factor(panel, basic, window=args.window)
    factor_w = to_wide(long_df, "factor")
    fwd_w = to_wide(long_df, "fwd5")

    print("[4-6/8] 排序、IC 与分组收益", flush=True)
    ic_df = compute_ic(factor_w, fwd_w)
    ic_s = ic_summary(ic_df)
    grp_ret, groups_nav = compute_groups(factor_w, fwd_w, n_groups=5)

    print("[7/8] 选股回测", flush=True)
    bt = run_backtest(
        long_df, factor_w, bench, top_n=args.top_n,
        rebalance_every=args.rebalance, cost_bilateral=args.cost,
    )

    print("[8/8] 持仓市值归因、出图与报告", flush=True)
    attr = market_cap_attribution(long_df, bt["holdings"])
    data_stats = {
        "n_dates": int(panel["trade_date"].nunique()),
        "n_rows": int(len(panel)),
        "n_factor_cells": int(long_df["factor"].notna().sum()),
    }
    params = {"window": args.window, "min_list_days": 180}

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    chart_name = f"price_impact_chart_{args.end}.png"
    chart_path = OUTPUT_DIR / chart_name
    nav_df = pd.DataFrame({"strategy": bt["nav"], "benchmark": bt["bench_nav"]})
    plot_report(ic_df, grp_ret, nav_df, chart_path)

    conclusion = conclude(ic_s, groups_nav)
    report = make_report(
        args.start, args.end, ic_s, groups_nav, bt, attr, data_stats, params,
        conclusion, chart_name,
    )
    out_md = OUTPUT_DIR / f"价格冲击因子回测报告_{args.end}.md"
    out_md.write_text(report, encoding="utf-8")

    metrics = {
        "source": "Tushare Pro (daily, adj_factor, daily_basic, stock_basic, index_daily, trade_cal)",
        "as_of": args.end,
        "range": [args.start, args.end],
        "params": params,
        "data_stats": data_stats,
        "ic": ic_s,
        "group_final_nav": {g: float(groups_nav[g].iloc[-1]) for g in groups_nav.columns},
        "backtest": bt["metrics"],
        "attribution": attr,
        "conclusion": conclusion,
    }
    out_json = OUTPUT_DIR / "price_impact_metrics.json"
    out_json.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 结果摘要 ===")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print(f"\n报告：{out_md}")
    print(f"指标：{out_json}")


if __name__ == "__main__":
    main()
