"""个股综合分析报告：把行情/技术/估值/财务汇总为一份可读的 Markdown 分析。

数据源：复用 stock_profile.build_stock_profile 的行情/估值/财务，并从 K 线补算
MA / MACD / RSI / 乖离率 / 量价等指标，最后按规则给出「观望 / 减仓 / 关注」结论与操作建议。

本模块只做「已获取数据」之上的量化解读；拿不到的字段（筹码分布、资金流向、新闻、
成长/盈利明细）显式标注「数据不可用」，绝不编造。
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from src.data import stock_profile
from src.data.tdx_client import TDXClient

DISCLAIMER = (
    "以上内容基于公开数据和量化规则自动生成，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，"
    "必要时咨询持牌专业机构。过往表现不预示未来收益。"
)


def _rsi(close: pd.Series, n: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(n).mean()
    loss = (-delta.clip(upper=0)).rolling(n).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).where(loss > 0, 100.0)


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder 平滑（alpha=1/n，前 n 根无输出），与 ADX/ATR 标准口径一致。"""
    return s.ewm(alpha=1.0 / n, min_periods=n).mean()


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """真实波幅 TR = max(H-L, |H-prevC|, |L-prevC|)。"""
    prev_close = close.shift(1)
    return pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)


def _round_or_none(v, digits: int = 2):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, digits) if np.isfinite(f) else None


def compute_indicators(df: pd.DataFrame) -> Dict[str, Any]:
    """从日线计算一组技术指标（纯函数）。"""
    if df is None or df.empty or "close" not in df.columns:
        return {"bars": 0}
    s = df.sort_index()
    close = s["close"].astype(float)
    last = float(close.iloc[-1])
    out: Dict[str, Any] = {"bars": len(close), "last": round(last, 2)}

    for n in (5, 10, 20, 60):
        if len(close) >= n:
            out[f"ma{n}"] = round(float(close.tail(n).mean()), 2)
    if "ma5" in out:
        out["bias5"] = round((last - out["ma5"]) / out["ma5"] * 100, 2)
    if "ma20" in out:
        out["above_ma20"] = last >= out["ma20"]
        out["dist_ma20_pct"] = round((last - out["ma20"]) / out["ma20"] * 100, 2)
    if all(k in out for k in ("ma5", "ma10", "ma20")):
        out["ma_bull"] = out["ma5"] > out["ma10"] > out["ma20"]

    if len(close) >= 26:
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26
        dea = dif.ewm(span=9, adjust=False).mean()
        out["macd_dif"] = round(float(dif.iloc[-1]), 3)
        out["macd_dea"] = round(float(dea.iloc[-1]), 3)
        out["macd_hist"] = round(float((dif.iloc[-1] - dea.iloc[-1]) * 2), 3)
        out["macd_bull"] = dif.iloc[-1] > dea.iloc[-1]

    for n in (6, 12, 24):
        if len(close) > n:
            out[f"rsi{n}"] = round(float(_rsi(close, n).iloc[-1]), 1)

    if "volume" in s.columns:
        vol = s["volume"].astype(float)
        if len(vol) >= 6 and vol.iloc[-6:-1].mean() > 0:
            out["vol_ratio_5"] = round(float(vol.iloc[-1] / vol.iloc[-6:-1].mean()), 2)
        if len(vol) >= 21 and vol.iloc[-21:-1].mean() > 0:
            out["vol_ratio_20"] = round(float(vol.iloc[-1] / vol.iloc[-21:-1].mean()), 2)
        if len(vol) >= 20:
            ret = close.pct_change().iloc[-20:]
            v = vol.iloc[-20:]
            if ret.std() > 0 and v.std() > 0:
                corr = ret.corr(v)
                if corr is not None and not np.isnan(corr):
                    out["price_vol_corr"] = round(float(corr), 2)

    if len(close) >= 2 and close.iloc[-2]:
        out["chg_pct"] = round((last / float(close.iloc[-2]) - 1) * 100, 2)
    for n in (20, 60):
        if len(close) > n:
            base = float(close.iloc[-1 - n])
            out[f"chg_{n}d"] = round((last - base) / base * 100, 2) if base else None

    # ---- 波动率 / 趋势强度 / 位置风险（纯日线派生；缺列或样本不足自动跳过） ----
    has_hl = {"high", "low"}.issubset(s.columns)
    if has_hl:
        high = s["high"].astype(float)
        low = s["low"].astype(float)

        if len(close) >= 15:
            tr = _true_range(high, low, close)
            # ATR(14) 与占现价比例
            atr_last = _round_or_none(_wilder(tr, 14).iloc[-1])
            if atr_last is not None:
                out["atr14"] = atr_last
                atr_pct = _round_or_none(atr_last / last * 100) if last else None
                if atr_pct is not None:
                    out["atr14_pct"] = atr_pct

            # ADX(14) / +DI / -DI：+DM/-DM → TR → Wilder 平滑 → DX → ADX
            up_move = high - high.shift(1)
            down_move = low.shift(1) - low
            plus_dm = pd.Series(0.0, index=high.index)
            minus_dm = pd.Series(0.0, index=high.index)
            plus_dm[(up_move > down_move) & (up_move > 0)] = up_move
            minus_dm[(down_move > up_move) & (down_move > 0)] = down_move
            sm_tr = _wilder(tr, 14).replace(0, np.nan)
            plus_di = 100 * _wilder(plus_dm, 14) / sm_tr
            minus_di = 100 * _wilder(minus_dm, 14) / sm_tr
            di_sum = (plus_di + minus_di).replace(0, np.nan)
            dx = 100 * (plus_di - minus_di).abs() / di_sum
            adx_last = _round_or_none(_wilder(dx, 14).iloc[-1], 1)
            plus_last = _round_or_none(plus_di.iloc[-1], 1)
            minus_last = _round_or_none(minus_di.iloc[-1], 1)
            if adx_last is not None:
                out["adx14"] = adx_last
                out["plus_di14"] = plus_last
                out["minus_di14"] = minus_last
                if adx_last >= 25 and plus_last is not None and minus_last is not None:
                    out["adx14_direction"] = (
                        "UP" if plus_last > minus_last else "DOWN" if minus_last > plus_last else "NEUTRAL"
                    )
                else:
                    out["adx14_direction"] = "NEUTRAL"

            # MFI(14)：典型价格 × 成交量，按涨跌方向分离资金流
            if "volume" in s.columns:
                vol = s["volume"].astype(float)
                tp = (high + low + close) / 3.0
                tp_delta = tp.diff()
                mf = tp * vol
                pos = mf.where(tp_delta > 0, 0.0).tail(14).sum()
                neg = mf.where(tp_delta < 0, 0.0).tail(14).sum()
                if pos > 0 and neg > 0:
                    out["mfi14"] = _round_or_none(100 - 100 / (1 + pos / neg), 1)
                elif pos > 0:
                    out["mfi14"] = 100.0
                elif neg > 0:
                    out["mfi14"] = 0.0

            # 当日振幅（相对前收）
            prev_close = close.shift(1).iloc[-1]
            if prev_close and np.isfinite(prev_close):
                amp = _round_or_none((high.iloc[-1] - low.iloc[-1]) / prev_close * 100)
                if amp is not None:
                    out["amplitude_pct"] = amp

            # 近 60 日最大回撤（收盘口径）与距 60 日最高价（含日内高点）
            win = close.tail(60)
            roll_max = win.cummax()
            mdd = _round_or_none(((win / roll_max) - 1).min() * 100)
            high_60 = high.tail(60).max()
            dist_high = _round_or_none((last / float(high_60) - 1) * 100) if high_60 else None
            if mdd is not None:
                out["max_drawdown_60d"] = mdd
            if dist_high is not None:
                out["dist_60d_high_pct"] = dist_high

    # HV20：20 日对数收益标准差年化（%）
    if len(close) >= 21:
        hv = _round_or_none(np.log(close / close.shift(1)).tail(20).std(ddof=1) * np.sqrt(252) * 100)
        if hv is not None:
            out["hv20"] = hv

    # 20 日 VWAP 与现价偏离（通达信量单位为手，按量级自适应）
    if {"amount", "volume"}.issubset(s.columns) and len(close) >= 20:
        vol = s["volume"].astype(float).tail(20)
        amt = s["amount"].astype(float).tail(20)
        if vol.sum() > 0 and amt.sum() > 0 and last:
            unit = 100.0 if (amt.sum() / vol.sum()) > last * 3 else 1.0
            vwap20 = amt.sum() / (vol.sum() * unit)
            if vwap20 > 0:
                out["vwap20"] = _round_or_none(vwap20)
                dev = _round_or_none((last / vwap20 - 1) * 100)
                if dev is not None:
                    out["vwap20_dev_pct"] = dev
    return out


def _fmt(v, suffix: str = "", digits: int = 2) -> str:
    if v is None:
        return "—"
    return f"{v:,.{digits}f}{suffix}"


def _money(v: Optional[float]) -> str:
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:+.2f}亿"
    if a >= 1e4:
        return f"{v / 1e4:+.0f}万"
    return f"{v:+.0f}元"


def _verdict(profile: Dict[str, Any], ind: Dict[str, Any], capital: Optional[Dict[str, Any]] = None,
             chip: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按规则给出核心结论与理由。返回 {verdict, level, reasons, risks}。"""
    quote = profile.get("quote") or {}
    val = profile.get("valuation") or {}
    fin = profile.get("financials") or {}
    risks: list[str] = []
    reasons: list[str] = []

    pe = val.get("pe")
    if pe is not None and pe < 0:
        risks.append("市盈率为负，公司处于亏损状态")
    if val.get("pb") is not None and val.get("pb", 0) > 8:
        risks.append(f"市净率 {val['pb']:.2f} 偏高，估值缺乏业绩支撑")
    net_profit = fin.get("net_profit")
    if net_profit is not None and net_profit < 0:
        risks.append("净利润为负（首亏/续亏）")
    if capital and capital.get("net_inflow") is not None:
        if capital["net_inflow"] < 0:
            risks.append(f"主力资金净流出 {_money(capital['net_inflow'])}")
        elif capital["net_inflow"] > 0:
            reasons.append(f"主力资金净流入 {_money(capital['net_inflow'])}")
    if chip and chip.get("available"):
        if chip.get("profit_ratio") is not None and chip["profit_ratio"] < 0.30:
            risks.append(f"获利比例仅 {chip['profit_ratio'] * 100:.1f}%，上方套牢盘沉重")
        if chip.get("avg_cost") is not None and (quote.get("price") or 0) < chip["avg_cost"]:
            risks.append(f"平均成本 {chip['avg_cost']:.2f} 高于现价，多数筹码浮亏")

    below_ma20 = ind.get("above_ma20") is False
    below_all = below_ma20 and ind.get("ma5") is not None and ind["last"] < ind.get("ma5", ind["last"])
    big_drop = (ind.get("chg_pct") or 0) <= -5
    heavy_vol = (ind.get("vol_ratio_20") or 0) >= 1.2
    if below_ma20:
        risks.append(f"股价跌破 MA20（{_fmt(ind.get('ma20'))}）关键支撑，趋势破位")
    if big_drop and heavy_vol:
        risks.append(f"放量大跌 {ind['chg_pct']:.2f}%，抛压明显")

    if below_ma20 and (pe is not None and pe < 0 or net_profit is not None and net_profit < 0 or big_drop):
        verdict, level = "观望/减仓，暂不出手", "risk"
        reasons = ["跌破 MA20 生命线", "基本面/估值存风险", "上方抛压或破位未止"]
    elif below_ma20:
        verdict, level = "观望，等待企稳", "caution"
        reasons = ["已破 MA20，趋势走弱", "需观察能否重新站上均线"]
    elif ind.get("ma_bull") and not below_ma20 and not risks:
        verdict, level = "可关注（趋势尚在）", "watch"
        reasons = ["均线多头排列", "仍在 MA20 上方"]
    else:
        verdict, level = "谨慎关注", "neutral"
        reasons = ["方向不明，等待更明确信号"]

    return {"verdict": verdict, "level": level, "reasons": reasons, "risks": risks}


def render_report(profile: Dict[str, Any], ind: Dict[str, Any],
                  capital: Optional[Dict[str, Any]] = None,
                  chip: Optional[Dict[str, Any]] = None) -> str:
    """把档案 + 指标渲染为 Markdown 综合分析。"""
    name = profile.get("name") or ""
    code = profile.get("code", "")
    quote = profile.get("quote") or {}
    val = profile.get("valuation") or {}
    fin = profile.get("financials") or {}
    tech = profile.get("technical") or {}
    ev = _verdict(profile, ind, capital, chip)
    industry = profile.get("industry") or "未分类"

    title = f"# {name}（{code}）综合分析"
    if industry:
        title += f" · {industry}"
    lines = [title, ""]
    if profile.get("as_of"):
        lines.append(f"> 行情时点 {profile['as_of']}｜数据源 {'、'.join(profile.get('sources', [])[:3])}")
        lines.append("")

    # 核心结论
    lines.append(f"## 🎯 核心结论：{ev['verdict']}")
    lines.append("")
    for r in ev["reasons"]:
        lines.append(f"- {r}")
    lines.append("")

    # 技术面
    lines.append("## 📉 一、技术面")
    lines.append("")
    lines.append("| 指标 | 数值 | 解读 |")
    lines.append("|---|---|---|")
    lines.append(f"| 现价 | {_fmt(quote.get('price'), ' 元')} | 今日 {_fmt(quote.get('change_pct'), '%')} |")
    ma_cells = " / ".join(_fmt(ind.get(f"ma{n}")) for n in (5, 10, 20, 60) if f"ma{n}" in ind)
    lines.append(f"| MA5/10/20/60 | {ma_cells} | {'多头排列' if ind.get('ma_bull') else '非多头排列'} |")
    lines.append(f"| 价格 vs MA20 | {_fmt(ind.get('dist_ma20_pct'), '%')} | {'站上 MA20' if ind.get('above_ma20') else '⚠️ 已破 MA20 生命线'} |")
    lines.append(f"| 乖离率(MA5) | {_fmt(ind.get('bias5'), '%')} | {'负乖离，破位而非买点' if (ind.get('bias5') or 0) < -5 else '—'} |")
    lines.append(f"| MACD | DIF {_fmt(ind.get('macd_dif'), '', 3)} / DEA {_fmt(ind.get('macd_dea'), '', 3)}，柱 {_fmt(ind.get('macd_hist'), '', 3)} | {'多头' if ind.get('macd_bull') else '空头'} |")
    rsi_cells = " / ".join(_fmt(ind.get(f"rsi{n}"), '', 1) for n in (6, 12, 24) if f"rsi{n}" in ind)
    lines.append(f"| RSI(6/12/24) | {rsi_cells} | 中性 |")
    atr_pct = ind.get("atr14_pct")
    atr_note = "日均波幅大" if (atr_pct is not None and atr_pct >= 5) else "—"
    lines.append(f"| ATR(14) | {_fmt(ind.get('atr14'), ' 元')}（占股价 {_fmt(atr_pct, '%')}） | {atr_note} |")
    hv20 = ind.get("hv20")
    hv_note = "高波动" if (hv20 is not None and hv20 >= 60) else "波动偏高" if (hv20 is not None and hv20 >= 30) else "—"
    lines.append(f"| HV20(年化波动率) | {_fmt(hv20, '%')} | {hv_note} |")
    dir_map = {"UP": "多头主导", "DOWN": "空头主导", "NEUTRAL": "震荡/方向不明"}
    dir_note = dir_map.get(ind.get("adx14_direction"), "—")
    lines.append(
        f"| ADX(14) / ±DI | {_fmt(ind.get('adx14'), '', 1)} / "
        f"+DI {_fmt(ind.get('plus_di14'), '', 1)} / -DI {_fmt(ind.get('minus_di14'), '', 1)} | {dir_note} |"
    )
    mfi = ind.get("mfi14")
    mfi_note = "超买" if (mfi is not None and mfi >= 80) else "超卖" if (mfi is not None and mfi <= 20) else "中性"
    lines.append(f"| MFI(14) | {_fmt(mfi, '', 1)} | {mfi_note} |")
    lines.append("")

    # 量价
    lines.append("## 📊 二、量价与资金")
    lines.append("")
    lines.append(f"- 量比（5 日）：{_fmt(ind.get('vol_ratio_5'))}｜量比（20 日）：{_fmt(ind.get('vol_ratio_20'))}")
    if ind.get("price_vol_corr") is not None:
        lines.append(f"- 近 20 日量价相关性：{ind['price_vol_corr']}")
    lines.append(f"- 换手率：{_fmt(quote.get('turnover_rate'), '%')}｜20 日涨幅：{_fmt(ind.get('chg_20d'), '%')}｜60 日涨幅：{_fmt(ind.get('chg_60d'), '%')}")
    lines.append(
        f"- 当日振幅：{_fmt(ind.get('amplitude_pct'), '%')}｜20 日 VWAP：{_fmt(ind.get('vwap20'), ' 元')}"
        f"（偏离 {_fmt(ind.get('vwap20_dev_pct'), '%')}）｜60 日最大回撤：{_fmt(ind.get('max_drawdown_60d'), '%')}"
        f"｜距 60 日高点：{_fmt(ind.get('dist_60d_high_pct'), '%')}"
    )
    if capital and capital.get("net_inflow") is not None:
        ratio = (f"｜占比 {_fmt(capital.get('net_inflow_ratio'), '%')}"
                 if capital.get('net_inflow_ratio') is not None else "")
        lines.append(f"- 主力资金净额：{_money(capital['net_inflow'])}{ratio}")
    else:
        lines.append("- 主力资金净额：数据不可用（资金流向接口未返回）")
    if chip and chip.get("available"):
        lines.append(f"- 筹码分布（本地 CYQ）：获利比例 {chip['profit_ratio'] * 100:.1f}%｜平均成本 {chip['avg_cost']:.2f}"
                     f"｜90%集中度 {chip['concentration_90']}%｜90%区间 {chip['cost_range_90_lo']}~{chip['cost_range_90_hi']}")
    else:
        lines.append("- 筹码分布：本地 CYQ 数据不可用（K 线缺字段）")
    lines.append("")

    # 估值与财务
    lines.append("## 💰 三、估值与财务")
    lines.append("")
    lines.append(f"- 市盈率 PE：{_fmt(val.get('pe'), '', 2)}｜市净率 PB：{_fmt(val.get('pb'))}")
    lines.append(f"- 总市值：{_fmt((val.get('total_mv') or 0) / 1e8, ' 亿', 0)}｜流通市值：{_fmt((val.get('circ_mv') or 0) / 1e8, ' 亿', 0)}")
    lines.append(f"- 净利润：{_fmt(fin.get('net_profit'), ' 万元', 0)}｜毛利率：{_fmt(fin.get('gross_margin'), '%')}｜资产负债率：{_fmt(fin.get('debt_ratio'), '%')}")
    lines.append("")

    # 风险排查
    lines.append("## 🚨 四、风险排查")
    lines.append("")
    if ev["risks"]:
        for r in ev["risks"]:
            lines.append(f"- ⚠️ {r}")
    else:
        lines.append("- 未识别到明显红旗")
    if profile.get("cold_excluded"):
        lines.append(f"- ⚠️ {profile.get('exclude_reason')}")
    lines.append("- 新闻/资金流向：本次未配置独立数据源，无法检索最新公告与资金流，请自行核查减持/业绩预告。")
    lines.append("")

    # 操作建议
    lines.append("## 🎯 五、操作建议")
    lines.append("")
    lines.append("| 情形 | 建议 |")
    lines.append("|---|---|")
    if ev["level"] == "risk":
        lines.append("| 空仓者 | 暂不出手，不接飞刀 |")
        lines.append("| 持仓者 | 反弹至 MA5/MA10 遇阻可减仓；跌破近期低点止损 |")
    elif ev["level"] == "caution":
        lines.append("| 空仓者 | 等待缩量企稳、重新站上 MA20 |")
        lines.append("| 持仓者 | 破位未收复前控制仓位 |")
    else:
        lines.append("| 空仓者 | 趋势尚在，可等回踩不破再评估 |")
        lines.append("| 持仓者 | 持有为主，跌破 MA20 再减 |")
    lines.append("")
    lines.append(f"- 重新关注信号：① 缩量企稳并重新站上 MA20；② MACD 不转弱；③ 基本面不再恶化")
    lines.append(f"- 止损参考：结构低点下方；收复 MA20 并缩量回踩不破可重新评估。")
    lines.append("")

    # 一句话总结
    lines.append("## 一句话总结")
    lines.append("")
    lines.append(f"{ev['verdict']}。")
    lines.append("")
    lines.append(f"> 免责声明：{DISCLAIMER}")
    return "\n".join(lines)


def analyze_stock(code: str, client: Optional[TDXClient] = None) -> Dict[str, Any]:
    """综合分析入口：建立档案 + 补算指标 + 资金流向 + 筹码分布 + 渲染报告。"""
    profile = stock_profile.build_stock_profile(code, client=client)
    c = client or TDXClient(timeout=20)
    # 从 K 线补算指标（优先复用档案里的技术画像数据）
    ind: Dict[str, Any] = {}
    kline_df: Optional[pd.DataFrame] = None
    try:
        kline_df = c.kline(code, stock_profile.setcode_of(code), "4", 90)
        ind = compute_indicators(kline_df)
    except Exception:
        # 降级：用档案里已缓存的 technical 字段补 ma/涨跌
        tech = profile.get("technical") or {}
        ind = {f"ma{n}": tech["ma"].get(f"ma{n}") for n in (5, 10, 20, 60) if "ma" in tech and f"ma{n}" in tech.get("ma", {})}
        ind["bars"] = tech.get("bars", 0)
        ind["ma_bull"] = tech.get("ma_bull")
        ind["above_ma20"] = (ind.get("ma20") is not None and (profile.get("quote") or {}).get("price") is not None
                            and (profile["quote"]["price"] >= ind["ma20"])) if ind.get("ma20") else None
        ind["chg_20d"] = tech.get("chg_20d")
        ind["chg_60d"] = tech.get("chg_60d")

    # 主力资金流向（取不到时降级为空，不阻塞报告）
    capital: Optional[Dict[str, Any]] = None
    try:
        capital = c.capital_flow(code)
    except Exception:
        capital = None

    # 本地筹码分布（CYQ，取不到时降级为空，不阻塞报告）
    chip: Optional[Dict[str, Any]] = None
    if kline_df is not None:
        from src.data.chip_distribution import compute_chip_distribution
        fsw = (profile.get("valuation") or {}).get("float_shares_wan")
        float_shares = float(fsw) * 1e4 if fsw else None
        try:
            chip = compute_chip_distribution(kline_df, float_shares=float_shares)
        except Exception:
            chip = None

    report = render_report(profile, ind, capital, chip)
    return {
        "code": code,
        "name": profile.get("name"),
        "as_of": profile.get("as_of"),
        "report": report,
        "verdict": _verdict(profile, ind, capital, chip)["verdict"],
        "capital": capital,
        "chip": chip,
    }


if __name__ == "__main__":
    import sys
    code = sys.argv[1] if len(sys.argv) > 1 else "600877"
    r = analyze_stock(code)
    print(r["report"])
