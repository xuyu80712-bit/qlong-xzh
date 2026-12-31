# -*- coding: utf-8 -*-
"""10:00 卖出模拟（由 Windows 任务计划调用）。

规则：昨天（上一交易日）产生的推荐（早盘 927 + 尾盘 candidates），
今天 10:00 按 TDX 实时价模拟卖出，写入 LocModel\trades.json 账本。
仅模拟记录，不构成交易指令。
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
TODAY = datetime.now().strftime("%Y%m%d")
TRADES_FP = LM / "trades.json"
LOG_FP = LOG_DIR / f"sell_{TODAY}.log"


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line)
    with open(LOG_FP, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_trades() -> list[dict]:
    if TRADES_FP.exists():
        try:
            return json.loads(TRADES_FP.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def prev_trade_date(target: str) -> str | None:
    from auction_pick_927 import ts_query
    try:
        rows = ts_query("trade_cal", {"exchange": "SSE", "start_date": "20261101",
                                      "end_date": target, "is_open": 1})
        dates = sorted(r["cal_date"] for r in rows if r["cal_date"] < target)
        return dates[-1] if dates else None
    except Exception:
        return None


def collect_pending(pbd: str) -> list[dict]:
    """收集上一交易日(base_date=pbd)的推荐，去重。"""
    out: dict[str, dict] = {}
    # 早盘 927 推荐（价格取推荐时点竞价现价 now）
    fp927 = LM / "picks" / f"{pbd}_927.json"
    if fp927.exists():
        try:
            data = json.loads(fp927.read_text(encoding="utf-8"))
            for p in data.get("picks", []):
                code = p["ts_code"][:6]
                out[code] = {"code": code, "name": p.get("name", ""),
                             "source": "927早盘", "ref_price": float(p["now"]),
                             "ref_note": f"竞价推荐价(基准日{pbd})"}
        except Exception:
            log("读取 927 文件失败:\n" + traceback.format_exc())
    # 尾盘候选（价格取 candidates 里的现价；只取 TOP3 视为正式推荐）
    fptail = LM / "pool" / f"candidates_{pbd}.json"
    if fptail.exists():
        try:
            data = json.loads(fptail.read_text(encoding="utf-8"))
            items = data if isinstance(data, list) else data.get("candidates", [])
            for p in items[:3]:
                code = str(p.get("code") or p.get("ts_code", ""))[:6]
                if not code or code in out:
                    continue
                price = p.get("now") or p.get("price") or 0
                if price:
                    out[code] = {"code": code, "name": p.get("name", ""),
                                 "source": "1430尾盘", "ref_price": float(price),
                                 "ref_note": f"尾盘推荐价({pbd})"}
        except Exception:
            log("读取尾盘文件失败:\n" + traceback.format_exc())
    return list(out.values())


def main() -> None:
    log(f"=== 10:00 卖出模拟（运行日 {TODAY}）===")
    pbd = prev_trade_date(TODAY)
    if not pbd:
        log("[中止] 无法确定上一交易日")
        return
    pending = collect_pending(pbd)
    if not pending:
        log(f"[结果] 上一交易日({pbd})无推荐持仓 —— 无卖出动作（纪律记录）")
        trades = load_trades()
        trades.append({"sell_date": TODAY, "note": f"基准日{pbd}无推荐，空仓",
                       "sold": []})
        TRADES_FP.write_text(json.dumps(trades, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        return

    from src.data.tdx_client import TDXClient
    client = TDXClient()
    sold = []
    for item in pending:
        try:
            r = client.quotes(item["code"])
            hq = (r or {}).get("HQInfo", {}) if isinstance(r, dict) else {}
            now = float(hq.get("Now") or 0)
            if now <= 0:
                item.update(sell_price=None, pnl_pct=None,
                            status="no_data", note="实时价缺失")
            else:
                ref = item["ref_price"]
                item.update(sell_price=now,
                            pnl_pct=round((now / ref - 1) * 100, 2) if ref else None,
                            status="simulated")
            sold.append(item)
            log(f"  {item['name']} {item['code']} 参考价{item['ref_price']} "
                f"卖出价{item.get('sell_price')} 盈亏{item.get('pnl_pct')}%")
        except Exception:
            item.update(sell_price=None, pnl_pct=None, status="error",
                        note=traceback.format_exc()[-200:])
            sold.append(item)
            log(f"  {item['code']} 行情获取失败")

    trades = load_trades()
    trades.append({"sell_date": TODAY, "base_date": pbd, "sold": sold})
    TRADES_FP.write_text(json.dumps(trades, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    wins = [s for s in sold if (s.get("pnl_pct") or 0) > 0]
    log(f"[完成] 模拟卖出 {len(sold)} 只，盈利 {len(wins)} 只 → {TRADES_FP.name}")


if __name__ == "__main__":
    main()
