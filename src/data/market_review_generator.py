"""本地大盘复盘生成器：从通达信主要指数日线自算，不依赖 Daily Stock Analysis 外部工具。

覆盖：
- 6 大指数（上证/深证/创业板/科创50/上证50/沪深300）当日涨跌、开高低、20 日趋势；
- 市场温度（0~100）由指数平均涨跌幅映射；
- 风格轮动（成长↔防御）由创业板 vs 上证50 相对强弱推断；
- 生成结构化字段 + 一份与 Daily Stock Analysis 同风格的精简 Markdown 复盘。

说明：涨跌家数、涨跌停、板块领涨领跌等全市场宽度数据需要额外数据源，
本生成器只产出「指数结构 + 温度 + 风格」层面的复盘，宽度类字段显式标注「数据不可用」。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from src.data.tdx_client import TDXClient

DISCLAIMER = (
    "以上内容基于公开数据和量化规则自动生成，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，"
    "必要时咨询持牌专业机构。过往表现不预示未来收益。"
)

# (代码, 名称, 市场码)：沪 1 / 深 0
MAJOR_INDICES = [
    ("000001", "上证指数", "1"),
    ("399001", "深证成指", "0"),
    ("399006", "创业板指", "0"),
    ("000688", "科创50", "1"),
    ("000016", "上证50", "1"),
    ("000300", "沪深300", "1"),
]


def fetch_indices(client: TDXClient, want_num: int = 60) -> List[Dict[str, Any]]:
    """拉取 6 大指数日线，返回逐指数的当日/20 日指标；单指数失败不中断。"""
    out: List[Dict[str, Any]] = []
    for code, name, setcode in MAJOR_INDICES:
        row: Dict[str, Any] = {"code": code, "name": name, "setcode": setcode}
        try:
            df = client.kline(code, setcode=setcode, period="4", want_num=want_num)
            last = df.iloc[-1]
            prev_close = float(df.iloc[-2]["close"]) if len(df) >= 2 else None
            chg = (float(last["close"]) / prev_close - 1) * 100 if prev_close else None
            chg20 = None
            if len(df) >= 21:
                base = float(df.iloc[-21]["close"])
                chg20 = (float(last["close"]) / base - 1) * 100 if base else None
            row.update({
                "as_of": str(df.index[-1].date()),
                "current": round(float(last["close"]), 2),
                "change_pct": round(chg, 2) if chg is not None else None,
                "open": round(float(last["open"]), 2),
                "high": round(float(last["high"]), 2),
                "low": round(float(last["low"]), 2),
                "amount": round(float(last.get("amount", 0)) or 0, 0),
                "chg_20d": round(chg20, 2) if chg20 is not None else None,
            })
        except Exception as e:
            row["error"] = str(e)[:80]
        out.append(row)
    return out


def _temperature(avg_chg: Optional[float]) -> Optional[int]:
    """指数平均涨跌幅 → 市场温度（0~100），0 为冰点、50 为中性、100 为过热。"""
    if avg_chg is None:
        return None
    return int(round(min(max(50 + avg_chg * 20, 0), 100)))


def _status(avg_chg: Optional[float]) -> str:
    if avg_chg is None:
        return "数据缺失"
    if avg_chg >= 0.5:
        return "偏暖"
    if avg_chg <= -0.5:
        return "偏冷"
    return "震荡"


def _style_rotation(indices: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_code = {i["code"]: i for i in indices}
    cyb = by_code.get("399006", {})
    sz50 = by_code.get("000016", {})
    cyb_chg = cyb.get("change_pct")
    sz50_chg = sz50.get("change_pct")
    if cyb_chg is None or sz50_chg is None:
        return {"signal": "无法判断", "comment": "创业板/上证50 数据缺失，无法推断风格轮动"}
    if sz50_chg > 0 and cyb_chg < 0:
        return {"signal": "成长→防御", "comment": f"上证50 {sz50_chg:+.2f}% 收红、创业板 {cyb_chg:+.2f}% 走弱，资金偏向低波动大市值"}
    if cyb_chg > 0 and sz50_chg < 0:
        return {"signal": "防御→成长", "comment": f"创业板 {cyb_chg:+.2f}% 占优、上证50 {sz50_chg:+.2f}% 走弱，资金偏向成长"}
    return {"signal": "无明显轮动", "comment": f"创业板 {cyb_chg:+.2f}% 与上证50 {sz50_chg:+.2f}% 方向一致，分化不明显"}


def _position_advice(temperature: Optional[int], avg_chg: Optional[float]) -> str:
    if temperature is None:
        return "数据不足，暂不给仓位建议"
    if temperature >= 65:
        return "6-8成（偏暖，可适度进攻）"
    if temperature <= 35:
        return "2-3成（偏冷，防守优先）"
    return "4-5成（震荡，均衡为主）"


def render_market_report(indices: List[Dict[str, Any]], temperature: Optional[int],
                         status: str, avg_chg: Optional[float],
                         style: Dict[str, Any], advice: str,
                         breadth: Optional[Dict[str, Any]] = None) -> str:
    """渲染精简 Markdown 复盘（与 Daily Stock Analysis 同风格）。"""
    date = datetime.now().strftime("%Y-%m-%d")
    lines = [f"# {date} 大盘复盘", ""]
    lines.append(f"> 本地自算（通达信指数日线 + Tushare 全市场宽度）· 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("")
    lines.append("## 核心结论")
    lines.append("")
    if temperature is not None:
        lines.append(f"- 市场温度 **{temperature}/100** · 状态 **{status}** · 建议仓位 **{advice}**")
    if avg_chg is not None:
        lines.append(f"- 主要指数平均涨跌幅 **{avg_chg:+.2f}%**")
    lines.append("")

    lines.append("## 指数结构")
    lines.append("")
    lines.append("| 指数 | 最新 | 涨跌幅 | 开盘 | 最高 | 最低 | 20 日 |")
    lines.append("|---|---|---|---|---|---|---|")
    for i in indices:
        chg = i.get("change_pct")
        chg_txt = f"{chg:+.2f}%" if chg is not None else "—"
        c20 = i.get("chg_20d")
        c20_txt = f"{c20:+.2f}%" if c20 is not None else "—"
        cur = f"{i['current']:.2f}" if i.get("current") is not None else "—"
        opn = f"{i['open']:.2f}" if i.get("open") is not None else "—"
        hi = f"{i['high']:.2f}" if i.get("high") is not None else "—"
        lo = f"{i['low']:.2f}" if i.get("low") is not None else "—"
        lines.append(f"| {i['name']} | {cur} | {chg_txt} | {opn} | {hi} | {lo} | {c20_txt} |")
    lines.append("")

    lines.append("## 风格轮动")
    lines.append("")
    lines.append(f"- {style['signal']}：{style['comment']}")
    lines.append("")

    # 市场宽度
    lines.append("## 市场宽度")
    lines.append("")
    if breadth and breadth.get("available"):
        lines.append(f"- 上涨 **{breadth['up_count']}** / 下跌 **{breadth['down_count']}** / 平盘 **{breadth['flat_count']}**")
        lines.append(f"- 涨停 **{breadth['limit_up_count']}** / 跌停 **{breadth['limit_down_count']}**（9.8% 阈值近似）")
        tops = breadth.get("sectors_top") or []
        bots = breadth.get("sectors_bottom") or []
        if tops or bots:
            top_txt = "、".join(f"{s['name']}({s['change_pct']:+.2f}%)" for s in tops[:5]) or "—"
            bot_txt = "、".join(f"{s['name']}({s['change_pct']:+.2f}%)" for s in bots[:5]) or "—"
            lines.append(f"- 领涨行业：{top_txt}")
            lines.append(f"- 领跌行业：{bot_txt}")
    else:
        lines.append("- 涨跌家数/涨跌停/板块数据未接入（Tushare token 缺失或当日无数据）。")
    lines.append("")

    lines.append("## 明日关注")
    lines.append("")
    lines.append(f"- 仓位建议：{advice}")
    lines.append("")

    lines.append("## 风险提示")
    lines.append("")
    lines.append("- 本报告基于指数价格结构与全市场宽度近似，未含资金流与消息面，结论置信度有限。")
    lines.append("- 整数关口与风格分化可能放大波动，破位需及时修正判断。")
    lines.append("")
    lines.append(f"> 免责声明：{DISCLAIMER}")
    return "\n".join(lines)


def generate_market_review(client: Optional[TDXClient] = None,
                           want_num: int = 60) -> Dict[str, Any]:
    """生成本地大盘复盘（指数结构 + 温度 + 风格 + 全市场宽度），返回结构化字段 + Markdown。"""
    c = client or TDXClient(timeout=20)
    indices = fetch_indices(c, want_num)
    valid = [i for i in indices if i.get("change_pct") is not None]
    avg_chg = sum(i["change_pct"] for i in valid) / len(valid) if valid else None
    temperature = _temperature(avg_chg)
    status = _status(avg_chg)
    style = _style_rotation(indices)
    advice = _position_advice(temperature, avg_chg)

    # 全市场宽度（Tushare），取不到时降级为空
    trade_date = None
    for i in indices:
        if i.get("as_of"):
            trade_date = i["as_of"].replace("-", "")
            break
    breadth: Dict[str, Any] = {"available": False}
    if trade_date:
        try:
            from src.data.market_breadth import fetch_market_breadth
            breadth = fetch_market_breadth(trade_date)
        except Exception as e:
            breadth = {"available": False, "reason": str(e)[:80]}

    report = render_market_report(indices, temperature, status, avg_chg, style, advice, breadth)

    date = datetime.now().strftime("%Y-%m-%d")
    return {
        "date": date,
        "title": f"{date} 大盘复盘",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "market_light": {"score": temperature, "label": status, "guidance": advice, "reasons": []},
        "summary": {"temperature": temperature, "market_status": status, "position_advice": advice},
        "breadth": breadth,
        "indices": indices,
        "sectors": {"top": breadth.get("sectors_top") or [], "bottom": breadth.get("sectors_bottom") or []},
        "style_rotation": style,
        "next_day_plan": {"position_advice": advice, "watchlist": []},
        "sections": [],
        "markdown_report": report,
        "source": "本地自算（通达信指数日线 + Tushare 全市场宽度）",
        "avg_change_pct": round(avg_chg, 2) if avg_chg is not None else None,
    }


if __name__ == "__main__":
    import json
    r = generate_market_review()
    print(json.dumps({k: v for k, v in r.items() if k not in ("markdown_report",)}, ensure_ascii=False, indent=2))
    print("=" * 40)
    print(r["markdown_report"])
