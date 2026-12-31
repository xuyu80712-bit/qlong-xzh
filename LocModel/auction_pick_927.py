# -*- coding: utf-8 -*-
"""
LocModel 并行选股 —— 每天 9:27 竞价后推荐 3 只（1板/2板，主板，4~15 元）

与 qlong-xzh 调度器（09:24 采样 / 09:27 出票）并行、独立出票：
  数据源 1：Tushare Pro（用户 Daily Stock Analysis 应用的 token）
            daily + stk_limit 重构涨停池 → 连板数判定（1板/2板）
            top_list 龙虎榜（可选加分）
  数据源 2：TDX 云服务 TDXClient.quotes()（竞价/实时：开盘价、量比、涨幅）

口径：
  - 剔除创业板(300/301)、科创板(688/689)、北交所(8xx/4xx/92x) → 只留 60x/000/001/002/003 主板
  - 昨收 4~15 元 且 竞价现价 4~15 元
  - 连板数 ∈ {1, 2}
  - 竞价一字板（open == up_limit）单独标记：可排板但不追高
  - 排序：主线热度（若有快照）> 竞价强度（高开幅度+量比）> 龙虎榜加分

输出：G:\\qlong-xzh\\LocModel\\picks\\{date}_927.json + 控制台报告
用法：
  python LocModel\\auction_pick_927.py            # 正常跑（今天为基准）
  python LocModel\\auction_pick_927.py --date 20261225   # 指定基准日（复盘/测试）
"""
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent          # G:\qlong-xzh
PICKS_DIR = Path(__file__).resolve().parent / "picks"  # LocModel\picks
PICKS_DIR.mkdir(parents=True, exist_ok=True)

TUSHARE_URL = "http://api.tushare.pro"
PRICE_MIN, PRICE_MAX = 4.0, 15.0
TOP_N = 3

# ---------------------------------------------------------------- Tushare
def _tushare_token() -> str:
    env = Path(r"G:\Daily Stock Analysis\.env")
    text = env.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"^TUSHARE_TOKEN=(\S+)", text, re.M)
    if not m:
        raise RuntimeError("未在 Daily Stock Analysis\\.env 中找到 TUSHARE_TOKEN")
    return m.group(1)

_TOKEN = None

def ts_query(api: str, params: dict, retries: int = 2) -> list[dict]:
    global _TOKEN
    if _TOKEN is None:
        _TOKEN = _tushare_token()
    body = {"api_name": api, "token": _TOKEN, "params": params, "fields": ""}
    last_err = None
    for _ in range(retries + 1):
        try:
            r = requests.post(TUSHARE_URL, json=body, timeout=20)
            j = r.json()
            if j.get("code") != 0:
                raise RuntimeError(f"{api}: {j.get('msg')}")
            fields, items = j["data"]["fields"], j["data"]["items"]
            return [dict(zip(fields, row)) for row in items]
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(1.5)
    raise RuntimeError(f"tushare {api} 失败: {last_err}")

# ---------------------------------------------------------------- 涨停池重构
MAINBOARD_PREFIX = ("600", "601", "603", "605", "000", "001", "002", "003")

def is_mainboard(ts_code: str) -> bool:
    return ts_code[:3] in MAINBOARD_PREFIX

def _recent_trade_dates(n: int, end_date: str) -> list[str]:
    """向前探测 n 个交易日（含 end_date）。用 daily 是否有数据判定。"""
    dates: list[str] = []
    d = datetime.strptime(end_date, "%Y%m%d")
    probe = 0
    while len(dates) < n and probe < 20:
        ds = d.strftime("%Y%m%d")
        if ts_query("daily", {"trade_date": ds}) and ds <= end_date:
            dates.append(ds)
        d = d - __import__("datetime").timedelta(days=1)
        probe += 1
    dates.sort()
    return dates

def build_limit_pool(base_date: str) -> list[dict]:
    """重构 base_date 涨停股并计算连板数（连板 = 截至 base_date 连续涨停天数）。"""
    dates = _recent_trade_dates(6, base_date)  # 6 天足够判定 ≤6 连板
    print(f"[pool] 回看交易日: {dates}")
    # 每日 close 和 up_limit
    close_map: dict[str, dict[str, float]] = {}    # date -> code -> close
    up_map: dict[str, dict[str, float]] = {}       # date -> code -> up_limit
    name_map: dict[str, str] = {}
    for d in dates:
        daily = ts_query("daily", {"trade_date": d})
        limit = ts_query("stk_limit", {"trade_date": d})
        close_map[d] = {r["ts_code"]: float(r["close"]) for r in daily if r["close"]}
        up_map[d] = {r["ts_code"]: float(r["up_limit"]) for r in limit if r["up_limit"]}
        # 名称从 stk_limit 没有；从 daily 无 name，用 daily_basic 太贵 —— 用 quotes 后补
    # base_date 涨停判定（close 四舍五入到分后等于 up_limit）
    def is_limit(d: str, code: str) -> bool:
        c, u = close_map[d].get(code), up_map[d].get(code)
        return c is not None and u is not None and abs(round(c, 2) - round(u, 2)) < 0.005

    pool: list[dict] = []
    for code in close_map[base_date]:
        if not is_limit(base_date, code):
            continue
        streak = 0
        for d in reversed(dates):
            if d <= base_date and is_limit(d, code):
                streak += 1
            else:
                break
        pool.append({"ts_code": code, "close": close_map[base_date][code], "streak": streak})
    print(f"[pool] base_date={base_date} 涨停 {len(pool)} 只，"
          f"1板 {sum(1 for p in pool if p['streak']==1)}，2板 {sum(1 for p in pool if p['streak']==2)}")
    return pool

def fetch_dragon_tiger(base_date: str) -> dict[str, float]:
    """龙虎榜净买额（元）→ code -> net_amount。无数据/无权限返回 {}。"""
    try:
        rows = ts_query("top_list", {"trade_date": base_date})
    except RuntimeError:
        return {}
    result: dict[str, float] = {}
    for r in rows:
        code, amt = r.get("ts_code"), r.get("net_amount")
        if code and amt is not None:
            result[code] = result.get(code, 0.0) + float(amt)
    return result

# ---------------------------------------------------------------- 名称缓存
def load_stock_names() -> dict[str, str]:
    """Tushare stock_basic → {纯代码6位: 名称}，本地缓存 7 天。"""
    cache_dir = Path(__file__).resolve().parent / "data"
    cache_dir.mkdir(exist_ok=True)
    cache = cache_dir / "stock_names.json"
    if cache.exists():
        import json as _json
        age_h = (time.time() - cache.stat().st_mtime) / 3600
        if age_h < 24 * 7:
            return _json.loads(cache.read_text(encoding="utf-8"))
    rows = ts_query("stock_basic", {"exchange": "", "list_status": "L"},
                    )
    mapping = {r["ts_code"][:6]: r["name"] for r in rows}
    import json as _json
    cache.write_text(_json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    print(f"[names] 已更新名称缓存 {len(mapping)} 条")
    return mapping


# ---------------------------------------------------------------- TDX 实时行情
def fetch_quotes(codes: list[str]) -> dict[str, dict]:
    """TDX 云服务批量实时行情。返回 {纯代码6位: {...}}。"""
    sys.path.insert(0, str(ROOT))
    from src.data.tdx_client import TDXClient
    client = TDXClient()
    out: dict[str, dict] = {}
    for code in codes:  # 逐票（quotes 接口按单票验证过，稳）
        try:
            rows = client.quotes(code)  # 返回 dict 或 list 均兼容
            if isinstance(rows, dict):
                rows = [rows]
            if not rows:
                continue
            hq = rows[0].get("HQInfo", rows[0]) if isinstance(rows[0], dict) else {}
            ext = rows[0].get("ExtInfo", {}) if isinstance(rows[0], dict) else {}
            now = float(hq.get("Now") or 0)
            close = float(hq.get("Close") or 0)
            out[code] = {
                "name": hq.get("Name") or ext.get("ZWCode", ""),
                "now": now, "prev_close": close,
                "open": float(hq.get("Open") or 0),
                "high": float(hq.get("MaxP") or 0), "low": float(hq.get("MinP") or 0),
                "volume": float(hq.get("Volume") or 0),
                "amount": float(hq.get("Amount") or 0),
                "lb": float(hq.get("LB") or 0),          # 量比
                "zt_price": float(ext.get("ZTPrice") or 0),   # ZTPrice 在 ExtInfo
                "belong_hy": ext.get("BelongHY", ""),
            }
        except Exception as e:  # noqa: BLE001
            print(f"[quote] {code} 失败: {e}")
    return out

# ---------------------------------------------------------------- 主线热度（可选）
def load_mainline_heat() -> dict[str, float]:
    """qlong-xzh 热点主线快照 → {纯代码: 热度分}。缺失时返回 {}。"""
    try:
        sys.path.insert(0, str(ROOT))
        from src.data import hot_mainline as hm
        snap = hm.load_latest()
        if not snap:
            return {}
        heat: dict[str, float] = {}
        for row in snap.get("stocks", []):
            code = str(row.get("code", "")).zfill(6)
            heat[code] = float(row.get("strength", 0))
        return heat
    except Exception:  # noqa: BLE001
        return {}

# ---------------------------------------------------------------- 主流程
def run(base_date: str) -> None:
    print(f"=== LocModel 并行选股 base_date={base_date} 运行于 {datetime.now():%F %T} ===")
    pool = build_limit_pool(base_date)
    dragon = fetch_dragon_tiger(base_date)
    heat = load_mainline_heat()

    # 过滤：主板 + 1板/2板 + 昨收 4~15
    cand = [p for p in pool
            if p["streak"] in (1, 2)
            and is_mainboard(p["ts_code"])
            and PRICE_MIN <= p["close"] <= PRICE_MAX]
    cand.sort(key=lambda p: p["ts_code"])
    print(f"[filter] 主板+连板1/2+价格4~15 → {len(cand)} 只: "
          f"{[(c['ts_code'], c['streak'], c['close']) for c in cand]}")
    if not cand:
        print("[result] 无符合口径的候选 —— 今日推荐空仓（纪律优先）")
        _write_picks(base_date, [], note="无候选")
        return

    codes = [c["ts_code"][:6] for c in cand]
    quotes = fetch_quotes(codes)
    names = load_stock_names()
    for code6, q in quotes.items():
        if not q.get("name"):
            q["name"] = names.get(code6, code6)

    scored = []
    for c in cand:
        code6 = c["ts_code"][:6]
        q = quotes.get(code6)
        if not q:
            continue
        # 竞价现价过滤
        if q["now"] <= 0 or not (PRICE_MIN <= q["now"] <= PRICE_MAX):
            continue
        gap_pct = (q["now"] / q["prev_close"] - 1) * 100 if q["prev_close"] else 0.0
        is_yizi = bool(q["zt_price"]) and q["open"] >= q["zt_price"] - 0.005 and q["now"] >= q["zt_price"] - 0.005
        # 排序分：主线热度(0-30) + 高开(0-25，封顶10%) + 量比(0-25，封顶5) + 连板2板加分10 + 龙虎榜(0-10)
        h = heat.get(code6, 0.0)
        s_main = min(h, 30)
        s_gap = max(0.0, min(gap_pct, 10)) * 2.5
        s_lb = min(q["lb"], 5) * 5
        s_streak = 10 if c["streak"] == 2 else 0
        s_dtg = min(max(dragon.get(c["ts_code"], 0.0), 0.0) / 5e7 * 10, 10)
        total = s_main + s_gap + s_lb + s_streak + s_dtg
        scored.append({
            "ts_code": c["ts_code"], "name": q["name"], "streak": c["streak"],
            "yest_close": c["close"], "now": q["now"], "gap_pct": round(gap_pct, 2),
            "lb": q["lb"], "yizi": is_yizi,
            "heat": h, "dtg_net": round(dragon.get(c["ts_code"], 0.0), 0),
            "score": round(total, 1),
            "parts": {"mainline": round(s_main, 1), "gap": round(s_gap, 1),
                      "lb": round(s_lb, 1), "streak": s_streak, "dragon": round(s_dtg, 1)},
        })
    scored.sort(key=lambda x: x["score"], reverse=True)
    for i, s in enumerate(scored, 1):
        s["rank"] = i

    picks = scored[:TOP_N]
    # 一字板降权标注：排板票不追
    _write_picks(base_date, scored, quotes_count=len(quotes))

    print("\n===== 推荐（竞价后 9:27 口径）=====")
    if not picks:
        print("候选经实时过滤后为空 —— 不硬凑，今日空仓")
        return
    for p in picks:
        flag = " [一字板·仅排板]" if p["yizi"] else ""
        print(f"  {p['rank']}. {p['name']} {p['ts_code']} {p['streak']}板 "
              f"现价{p['now']} 高开{p['gap_pct']}% 量比{p['lb']} "
              f"分{p['score']}{flag}")

def _write_picks(base_date: str, scored: list[dict], **extra) -> None:
    out = {
        "base_date": base_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "LocModel-parallel (Tushare daily+stk_limit+top_list / TDX quotes)",
        "criteria": "streak in (1,2), mainboard only, price 4~15, top3 by score",
        **extra,
        "picks": scored,
    }
    TODAY_STR = datetime.now().strftime("%Y%m%d")
    fp = PICKS_DIR / f"{TODAY_STR}_927.json"
    fp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[save] {fp}")

if __name__ == "__main__":
    args = sys.argv[1:]
    bd = None
    if "--date" in args:
        bd = args[args.index("--date") + 1]
    else:
        bd = datetime.now().strftime("%Y%m%d")
    run(bd)