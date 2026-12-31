"""10:00 卖出价采集器（卖出时点 = 10:00 的唯一数据源）

设计要点：
- 卖出时点是 10:00，这个价格**只能实盘抓**：腾讯分时接口只有最近交易日的数据，
  没有历史分钟线，所以必须每个交易日 10:00 自己落盘，一天一天攒。
- 落盘位置：`finance-select/data/intraday/price_<day>.json`，结构：
    {"day": "20261230", "captured_at": "...", "source": "tencent_minute",
     "rows": {"603969.SH": {"price_1000": 5.65, "price_1000_at": "1000",
                            "open": 5.85, "close": 5.77,
                            "hi_1000": 5.72, "lo_1000": 5.60}},
     "missing": [...], "stale": [...]}
- 校验：分时返回的交易日必须等于请求的 day，否则记入 stale，绝不把昨天的价
  当成今天的价写入。
- 抓取失败/接口异常 → **不写空文件**，报告里如实说缺数据，绝不编造、绝不
  用收盘价冒充 10:00 价。
- 区间高低点 hi_1000 / lo_1000：09:30~10:00 窗口内的最高/最低价，用来判定
  「10:00 前是否触及 +4% / -5%」（持仓窗口只到 10:00，之后不再持有）。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

ROOT = Path(__file__).resolve().parent          # finance-select/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

INTRADAY_DIR = ROOT / "data" / "intraday"
MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={}"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _prefix(ts_code: str) -> str:
    code, _, mkt = ts_code.partition(".")
    mkt = mkt.upper()
    if mkt == "SH":
        return "sh" + code
    if mkt == "SZ":
        return "sz" + code
    return ("sh" if code.startswith(("6", "9")) else "sz") + code


def fetch_minute(ts_code: str, timeout: float = 10.0) -> Optional[Dict[str, Any]]:
    """取单只票的分时，返回 10:00 价、开盘价、09:30~10:00 区间高低点。取不到返回 None。"""
    url = MINUTE_URL.format(_prefix(ts_code))
    try:
        r = httpx.get(url, headers={"User-Agent": _UA}, timeout=timeout)
        if r.status_code != 200:
            return None
        js = r.json()
        d = (js.get("data") or {}).get(_prefix(ts_code)) or {}
        body = d.get("data") or {}
        rows = body.get("data") or []
        day = d.get("date") or body.get("date")
        if not rows:
            return None
        pts: Dict[str, float] = {}
        for row in rows:
            parts = str(row).split()
            if len(parts) < 2:
                continue
            t, px = parts[0], parts[1]
            try:
                pts[t] = float(px)
            except ValueError:
                continue
        if not pts:
            return None
        out: Dict[str, Any] = {"day": str(day) if day else None, "points": pts}
        out["open"] = pts.get("0930")
        out["close"] = pts.get("1500") or pts.get("1457")

        # 10:00 价：只认精确的 10:00 分钟点。盘前提早抓到（分时只到 09:4x）
        # 或 10:00 尚未成交时一律不给价 → 由调用方标记「待补」，绝不拿别的分钟顶替。
        window = sorted(t for t in pts if "0930" <= t <= "1000")
        if "1000" in pts:
            out["price_1000"] = pts["1000"]
            out["price_1000_at"] = "1000"
        if window:
            vals = [pts[t] for t in window]
            out["hi_1000"] = max(vals)
            out["lo_1000"] = min(vals)
        return out
    except Exception:
        return None


def capture(codes: List[str], day: str, timeout: float = 10.0) -> Dict[str, Any]:
    """抓一批票的 10:00 价并落盘。返回 {ok, rows, missing, stale}。"""
    day = str(day)
    rows: Dict[str, Any] = {}
    missing: List[str] = []
    stale: List[Dict[str, str]] = []
    for c in codes:
        info = fetch_minute(c, timeout)
        if not info:
            missing.append(c)
            continue
        got = str(info.get("day") or "").replace("-", "")[:8]
        if got and got != day:
            stale.append({"ts_code": c, "got_day": got, "want_day": day})
            continue
        if info.get("price_1000") is None:
            missing.append(c)
            continue
        rows[c] = {
            "price_1000": info["price_1000"],
            "price_1000_at": info.get("price_1000_at"),
            "open": info.get("open"),
            "close": info.get("close"),
            "hi_1000": info.get("hi_1000"),
            "lo_1000": info.get("lo_1000"),
        }
    payload: Dict[str, Any] = {
        "day": day,
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "source": "tencent_minute",
        "rows": rows,
        "missing": missing,
        "stale": stale,
    }
    if rows or (INTRADAY_DIR / f"price_{day}.json").exists():
        INTRADAY_DIR.mkdir(parents=True, exist_ok=True)
        p = INTRADAY_DIR / f"price_{day}.json"
        if p.exists():
            try:
                old = json.loads(p.read_text(encoding="utf-8"))
                merged = {**(old.get("rows") or {}), **rows}
                payload = {
                    "day": day,
                    "captured_at": payload["captured_at"],
                    "source": "tencent_minute",
                    "rows": merged,
                    "missing": sorted(set(old.get("missing") or []) - set(rows)),
                    "stale": stale,
                }
            except (OSError, json.JSONDecodeError):
                pass
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    return payload


def load_prices(day: str) -> Dict[str, Dict[str, Any]]:
    """读某天的 10:00 价。没有文件返回 {}。"""
    p = INTRADAY_DIR / f"price_{day}.json"
    if not p.exists():
        return {}
    try:
        return (json.loads(p.read_text(encoding="utf-8")).get("rows") or {})
    except (OSError, json.JSONDecodeError):
        return {}


def available_days() -> List[str]:
    if not INTRADAY_DIR.exists():
        return []
    return sorted(f.stem.replace("price_", "") for f in INTRADAY_DIR.glob("price_*.json"))


def settle_targets(day: str) -> List[str]:
    """某天 10:00 需要卖出结算的持仓（统一次日 10:00 卖出）：
    - 上一交易日 09:27 出票（开盘买入 → 次日 10:00 卖出）
    - 上一交易日 14:30 出票（收盘买入 → 次日 10:00 卖出）
    """
    from core import compact_day, prev_trading_day

    day = compact_day(day)
    codes: List[str] = []
    pick_day = prev_trading_day(day)
    if not pick_day:
        return codes
    for mode in ("0927", "1430"):
        p = ROOT / "data" / "picks" / f"{pick_day}_{mode}.json"
        if not p.exists():
            continue
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not rec.get("ok"):
            continue
        codes += [x["ts_code"] for x in (rec.get("picks") or []) if x.get("ts_code")]
    return list(dict.fromkeys(codes))


def main() -> int:
    import argparse
    from core import compact_day

    ap = argparse.ArgumentParser(description="采集 10:00 卖出价")
    ap.add_argument("--day", default=None)
    ap.add_argument("--codes", default=None, help="逗号分隔的 ts_code，默认取当日结算持仓")
    args = ap.parse_args()

    day = compact_day(args.day)
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    else:
        codes = settle_targets(day)
    if not codes:
        print("⚠️ 没有可采集的票（当日 0927 与上一交易日 1430 均无出票档案）")
        return 1
    res = capture(codes, day)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res["missing"]:
        print(f"⚠️ {len(res['missing'])} 只取不到 10:00 价：{res['missing']}")
    if res["stale"]:
        print(f"⚠️ {len(res['stale'])} 只分时交易日与目标日不符（未写入）：{res['stale']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
