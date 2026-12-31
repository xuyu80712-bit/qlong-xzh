# -*- coding: utf-8 -*-
"""15:30 每日复查（由 Windows 任务计划调用）。

三部分：
  A. 第1期跟踪名单（tracking/active_20261228.json）当日表现记录
     —— 开盘/最高/最低/收盘涨幅、封板状态、盘中回撤（分钟线）、双回撤定义
  B. 昨日推荐卖出复核（trades.json 当日记录）
  C. 与 qlong-xzh 系统当日产出对比（尾盘选股推票/首板文件）
输出：LocModel\daily\review_{date}.md + 日志
"""
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

LM = Path(__file__).resolve().parent.parent
ROOT = LM.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(LM))

LOG_DIR = LM / "logs"
LOG_DIR.mkdir(exist_ok=True)
DAILY_DIR = LM / "daily"
DAILY_DIR.mkdir(exist_ok=True)
TODAY = datetime.now().strftime("%Y%m%d")
LOG_FP = LOG_DIR / f"review_{TODAY}.log"


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    with open(LOG_FP, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch_day_stats(client, code6: str) -> dict:
    """当日 OHLC + 封板状态（TDX quotes）。失败返回 {}。"""
    try:
        r = client.quotes(code6)
        hq = (r or {}).get("HQInfo", {}) if isinstance(r, dict) else {}
        ext = (r or {}).get("ExtInfo", {}) if isinstance(r, dict) else {}
        prev_close = float(hq.get("Close") or 0)
        now = float(hq.get("Now") or 0)
        if prev_close <= 0 or now <= 0:
            return {}
        high = float(hq.get("MaxP") or 0) or now
        low = float(hq.get("MinP") or 0) or now
        open_ = float(hq.get("Open") or 0) or now
        zt = float(ext.get("ZTPrice") or 0)
        dt = float(ext.get("DTPrice") or 0)
        status = ""
        if zt and now >= zt - 0.005:
            status = "涨停封板"
        elif dt and now <= dt + 0.005:
            status = "跌停"
        elif zt and high >= zt - 0.005:
            status = "炸板(触板未封住)"
        # 盘中回撤：当日最高 → 随后最低（分钟线）
        intra_dd = None
        try:
            mdf = client.minute(code6)
            if mdf is not None and len(mdf) > 1:
                c = mdf["close"].astype(float)
                run_max = c.cummax()
                dd = ((c - run_max) / run_max).min() * 100
                intra_dd = round(float(dd), 2)
        except Exception:
            pass
        close_dd = round((low / prev_close - 1) * 100, 2)
        return {
            "open_pct": round((open_ / prev_close - 1) * 100, 2),
            "high_pct": round((high / prev_close - 1) * 100, 2),
            "close_pct": round((now / prev_close - 1) * 100, 2),
            "low_pct": round((low / prev_close - 1) * 100, 2),
            "status": status,
            "intraday_drawdown": intra_dd,
            "close_drawdown": close_dd,
        }
    except Exception:
        log(f"  {code6} 行情失败:\n{traceback.format_exc()[-150:]}")
        return {}


def compare_with_qlong() -> str:
    """读取 qlong 当日产出（尾盘/首板），返回对比段落。"""
    out = ROOT / "output"
    lines = []
    found = False
    for fp in sorted(out.glob(f"*{TODAY}*")) + sorted(out.glob("*20261229*")):
        if fp.suffix.lower() in (".md", ".json", ".csv", ".txt"):
            found = True
            lines.append(f"- `{fp.name}` ({fp.stat().st_size} bytes)")
            # 摘取结论行（推票/放行/空仓关键词）
            try:
                text = fp.read_text(encoding="utf-8", errors="ignore")
                for kw in ("放行", "空仓", "不硬凑", "推荐", "结论"):
                    for ln in text.splitlines():
                        if kw in ln and len(ln.strip()) > 5:
                            lines.append(f"  > {ln.strip()[:100]}")
                            break
            except Exception:
                pass
    if not found:
        lines.append("- 今日未发现 qlong output 产出文件")
    return "\n".join(lines)


def main() -> None:
    log(f"=== 15:30 每日复查（{TODAY}）===")
    ledger_fp = sorted((LM / "tracking").glob("active_*.json"))[-1]
    ledger = json.loads(ledger_fp.read_text(encoding="utf-8"))
    log(f"[台账] {ledger_fp.name} 第{ledger['period']}期基线 {ledger['baseline_date']}")

    from src.data.tdx_client import TDXClient
    client = TDXClient()

    rows = []
    hit4 = up_close = 0
    n_valid = 0
    pcts = []
    for grp, label in (("core_picks", "核心"), ("second_tier_observation", "二线")):
        for item in ledger.get(grp, []):
            st = fetch_day_stats(client, item["code"])
            if not st:
                rows.append((label, item["name"], item["code"], None))
                continue
            n_valid += 1
            pcts.append(st["close_pct"])
            if st["high_pct"] >= 4:
                hit4 += 1
            if st["close_pct"] > 0:
                up_close += 1
            rows.append((label, item["name"], item["code"], st))
            log(f"  [{label}] {item['name']} {item['code']} 开{st['open_pct']}% "
                f"高{st['high_pct']}% 收{st['close_pct']}% {st['status']}")

    # 昨日推荐卖出复核
    sell_section = "（今日无卖出复核数据）"
    trades_fp = LM / "trades.json"
    if trades_fp.exists():
        try:
            trades = json.loads(trades_fp.read_text(encoding="utf-8"))
            today_rec = [t for t in trades if t.get("sell_date") == TODAY and t.get("sold")]
            if today_rec:
                rec = today_rec[-1]
                parts = []
                for s in rec["sold"]:
                    parts.append(f"{s.get('name','')} {s['code']} "
                                 f"参考{s.get('ref_price')} → 卖{s.get('sell_price')} "
                                 f"盈亏{s.get('pnl_pct')}% ({s.get('status')})")
                sell_section = "\n".join(parts)
                log(f"[卖出复核] {len(rec['sold'])} 条")
        except Exception:
            log("trades.json 读取失败")

    # 写报告
    rep = [f"# 每日复查 {TODAY}（15:30）", "",
           f"第{ledger['period']}期跟踪基线：{ledger['baseline_date']}"
           f"（资金快照 {ledger['fund_snapshot_time']}，主线文件 {ledger['mainline_generated']}，"
           f"时间差已标注，非同源同步状态）", "",
           "## A. 跟踪名单当日表现", "",
           "| 层级 | 名称 | 代码 | 开盘% | 最高% | 收盘% | 状态 | 盘中回撤% | 收盘回撤% |",
           "|------|------|------|-------|-------|-------|------|-----------|-----------|"]
    for label, name, code, st in rows:
        if st:
            rep.append(f"| {label} | {name} | {code} | {st['open_pct']} | "
                       f"{st['high_pct']} | {st['close_pct']} | {st['status'] or '—'} | "
                       f"{st['intraday_drawdown'] if st['intraday_drawdown'] is not None else '—'} | "
                       f"{st['close_drawdown']} |")
        else:
            rep.append(f"| {label} | {name} | {code} | — | — | — | 数据不足 | — | — |")
    if n_valid:
        rep += ["",
                f"**统计**（有效样本 {n_valid}）：最高涨幅≥4% 比例 {hit4}/{n_valid}；"
                f"收盘上涨 {up_close}/{n_valid}；平均收盘涨幅 "
                f"{round(sum(pcts)/len(pcts), 2)}%",
                "", f"> {ledger['sample_size_warning']}"]
    rep += ["", "## B. 昨日推荐卖出复核", "", sell_section, "",
            "## C. 与 qlong 系统当日产出对比", "", compare_with_qlong(), "",
            "## 结果分类说明", "",
            "命中=收盘涨幅>3%且未炸板；部分命中=上涨但<3%或冲高回落；"
            "未命中=收盘下跌；数据不足=行情缺失。明日复核时按此归档。", ""]
    fp = DAILY_DIR / f"review_{TODAY}.md"
    fp.write_text("\n".join(rep), encoding="utf-8")
    log(f"[完成] 报告 → {fp.name}")


if __name__ == "__main__":
    main()
