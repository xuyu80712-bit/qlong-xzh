"""三步首板擒龙 历史回测（基于 TSP 本地日线，无需行情 API）

流程：本地识别涨停/首板/连板 → 择时（大盘指数 + 涨停家数趋势）→ 主线聚合 + 打分 + 风控选股 → 模拟次日买入/持有 N 日卖出。

说明（本地数据的简化）：
- 涨停判定：收盘价 >= round(前收 × 涨跌幅, 2) - 0.005；创业板/科创板 20%，其余 10%（ST 未区分）
- 行业：缓存 var/industry_map.json，首次从 TDX gsgk 补一次；无行业则归「未分类」
- 择时：config["timing"]["index_ma"]（合成全市场等权指数 > MA 才出手）、["breadth_ma"]（涨停家数 > MA 才出手），0=关闭
- 风控：市场情绪 breadth_min / 排除一字板 / 换手率区间 / 流通市值下限
- 资金维度：本地无资金流向，用换手率因子近似
"""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import pandas as pd

from src.data.degrade import is_quota_error
from src.data.tsp_local import TSPLocalDataSource

_GSGK_ENTRY = "TdxSharePCCW.tdxf10_gg_gsgk"
_INDUSTRY_FETCH_WORKERS = 6
_INDUSTRY_FETCH_TIMEOUT = 5.0
_INDUSTRY_FETCH_LIMIT = 80


def _is_20pct(symbol: str) -> bool:
    code = symbol.split(".")[0]
    return code.startswith(("300", "301", "688", "689"))


def _limit_ratio(symbol: str, is_st: bool = False) -> float:
    """涨停幅度：ST 5%、创业板/科创板 20%、北交所 30%、主板 10%。"""
    if is_st:
        return 1.05
    if _is_20pct(symbol):
        return 1.20
    code = symbol.split(".")[0]
    if code.startswith(("4", "8", "920")):
        return 1.30
    return 1.10


def round_trip_return(k: pd.DataFrame, i: int, hold_days: int, symbol: str,
                      is_st: bool = False, cost: float = 0.001,
                      slippage: float = 0.0, stamp_tax: float = 0.0005):
    """按「次日开盘买入、持有 hold_days 后开盘卖出」模拟一笔，返回 (ret, buy_fill, sell_fill)。

    k：该股票按日期升序、reset_index 后的日线（含 open/high/low/close）。
    i：信号日的位置索引；买入日 = i+1，卖出日 = i+1+hold_days。
    不可成交（越界 / 价格<=0 / 买入日一字板或涨停开盘）时返回 None。
    """
    if i + 1 + hold_days >= len(k):
        return None
    buy_row = k.iloc[i + 1]
    sell_row = k.iloc[i + 1 + hold_days]
    buy, sell = buy_row["open"], sell_row["open"]
    if buy <= 0 or sell <= 0:
        return None
    limit_price = round(float(k.iloc[i]["close"]) * _limit_ratio(symbol, is_st), 2)
    buy_is_yizi = (buy_row["open"] == buy_row["high"] == buy_row["low"] == buy_row["close"])
    if buy_is_yizi or buy >= limit_price - 0.005:
        return None
    buy_fill = float(buy) * (1 + slippage)
    sell_fill = float(sell) * (1 - slippage)
    ret = sell_fill / buy_fill - 1 - 2 * cost - stamp_tax
    return ret, buy_fill, sell_fill


_LU_COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount",
            "prev_close", "limit_price", "streak", "kind"]


def detect_limit_up(pool: pd.DataFrame, st_codes: Optional[set] = None) -> pd.DataFrame:
    """识别涨停/首板/连板。pool 长表需含 symbol/date/open/high/low/close/volume/amount

    向量化实现：per-symbol 计算前收/涨停价，连续涨停计数得到首板/连板。
    涨停幅度按 ST(5%) / 创业板科创板(20%) / 北交所(30%) / 主板(10%) 四档。
    """
    if pool.empty:
        return pd.DataFrame(columns=_LU_COLS)
    p = pool.sort_values(["symbol", "date"]).copy()
    st = set(st_codes or ())
    ratio = p["symbol"].map(lambda s: _limit_ratio(s, s.split(".")[0] in st))
    # 前收取 TSP 未复权上一交易日收盘；除权日应以交易所除权后前收为准（当前数据无，近似处理）
    p["prev_close"] = p.groupby("symbol")["close"].shift(1)
    p["limit_price"] = (p["prev_close"] * ratio).round(2)
    is_limit = p["close"] >= (p["limit_price"] - 0.005)
    s = is_limit.astype(int)
    grp = (s == 0).groupby(p["symbol"]).cumsum()
    p["streak"] = s.groupby([p["symbol"], grp]).cumsum()
    p["kind"] = p["streak"].map(lambda x: "首板" if x == 1 else ("连板" if x >= 2 else ""))
    return p[is_limit].reset_index(drop=True)


def _turnover_score(t: float, lo: float, hi: float) -> float:
    """换手率因子：区间中点最优（健康放量），两端递减"""
    mid = (lo + hi) / 2.0
    half = max((hi - lo) / 2.0, 1e-6)
    return max(0.0, 1.0 - abs(t - mid) / half)


def _tech_score(streak: int) -> float:
    """技术维度：连板趋势加分，高位（>=4板）折价防追高"""
    if streak == 1:
        return 0.6
    if streak == 2:
        return 0.8
    if streak == 3:
        return 1.0
    return 0.7


def _market_index(pool: pd.DataFrame) -> pd.Series:
    """合成全市场等权指数净值：每日全市场个股涨跌幅均值累计。

    返回 index=date、值为累计净值 的 Series（用于大盘择时，MA 之上视为多头环境）。
    """
    p = pool.sort_values(["symbol", "date"])
    prev = p.groupby("symbol")["close"].shift(1)
    ret = p["close"] / prev - 1.0
    daily = ret.groupby(p["date"]).mean()
    return (1.0 + daily).cumprod()


def load_industry_map(codes: List[str], cache_path: str = "var/industry_map.json",
                      allow_fetch: bool = True,
                      max_fetch: int = _INDUSTRY_FETCH_LIMIT,
                      timeout: float = _INDUSTRY_FETCH_TIMEOUT) -> Dict[str, str]:
    """行业映射：读缓存，缺失的限量并发用 TDX gsgk 补并写回。

    - 单次最多补 max_fetch 只，避免把上游配额打满；
    - 遇配额错误立即熔断，剩余缺失在内存中按「未分类」兜底；
    - 仅把成功取到的行业写回缓存，不用「未分类」污染已有真实映射。
    """
    m: Dict[str, str] = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            m = json.load(f)
    missing = sorted(set(codes) - set(m))
    if not (allow_fetch and missing and max_fetch > 0):
        return {**m, **{c: "未分类" for c in missing}}

    from src.data.tdx_client import TDXClient
    target = missing[:max_fetch]
    stop = threading.Event()
    local = threading.local()

    def client_for_thread() -> TDXClient:
        client = getattr(local, "client", None)
        if client is None:
            client = TDXClient(timeout=timeout)
            local.client = client
        return client

    def fetch_one(code: str):
        if stop.is_set():
            return code, None
        try:
            d = client_for_thread().call("tdx_api_data", {"entry": _GSGK_ENTRY, "fixedTag": "0", "code": code})
            tables = d.get("response", {}).get("transformed", {}).get("tables", []) if isinstance(d, dict) else []
            rows = tables[0].get("rows", []) if tables else []
            if not rows:
                return code, None
            return code, str(rows[0].get("通达信研究行业", "") or "未分类")
        except Exception as e:
            if is_quota_error(e):
                stop.set()
            return code, None

    fetched: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(_INDUSTRY_FETCH_WORKERS, len(target))) as pool:
        for code, industry in pool.map(fetch_one, target):
            if industry is not None:
                fetched[code] = industry

    if fetched:
        m = {**m, **fetched}
        parent = os.path.dirname(cache_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=2)
    return {**m, **{c: "未分类" for c in missing if c not in m}}


def _compound_daily_equal_weight(trades: List[Dict[str, Any]]) -> float:
    """按信号日分组，当日入选交易收益等权平均后再逐日复利，得到组合累计收益。

    对应「每日最多 top_per_day 只等权」的资金口径，避免把每笔交易当作满仓单笔连乘。
    """
    if not trades:
        return 0.0
    daily_ret = pd.DataFrame(trades).groupby("date")["return"].mean()
    return float((daily_ret + 1).prod() - 1)


def run_historical_backtest(
    tsp: TSPLocalDataSource,
    start: str,
    end: str,
    cfg: Dict[str, Any],
    hold_days: int = 1,
    top_per_day: int = 5,
    fetch_industry: bool = True,
) -> Dict[str, Any]:
    instruments = tsp.get_instruments()
    instruments["code"] = instruments["code"].astype(str)
    code_to_name = dict(zip(instruments["code"], instruments["name"]))
    st_codes = set(instruments.loc[instruments["name"].astype(str).str.contains("ST", case=False, na=False), "code"])

    pool = tsp.get_pool_kline(instruments["symbol"].tolist(), start, end)
    pool["date"] = pd.to_datetime(pool["date"])
    pool = pool.sort_values(["symbol", "date"])

    lu = detect_limit_up(pool, st_codes=st_codes)
    if lu.empty:
        return {"trades": 0, "total_return": 0.0, "avg_return": None, "win_rate": None, "results": []}

    lu["code"] = lu["symbol"].str.split(".").str[0]
    industry = load_industry_map(lu["code"].unique().tolist(), allow_fetch=fetch_industry)
    lu["sector"] = lu["code"].map(lambda c: industry.get(c, "未分类"))

    # 市场情绪：当日全市场涨停家数（过滤前统计，反映市场温度）
    lu["breadth"] = lu["date"].map(lu.groupby("date").size())

    # 择时开关：大盘指数（合成等权指数）与涨停家数趋势，均在过滤前基于全市场计算
    timing = cfg.get("timing", {})
    mask = pd.Series(True, index=lu.index, dtype=bool)
    index_ma = int(timing.get("index_ma", 0))
    if index_ma > 0:
        idx = _market_index(pool)
        ok = idx > idx.rolling(index_ma).mean()
        mask &= lu["date"].map(ok).fillna(False).astype(bool)
    breadth_ma = int(timing.get("breadth_ma", 0))
    if breadth_ma > 0:
        b = lu.groupby("date").size()
        ok = b > b.rolling(breadth_ma).mean()
        mask &= lu["date"].map(ok).fillna(False).astype(bool)
    lu = lu[mask]

    # 增强特征（纯本地可算）：换手率 / 封板比 / 流通市值 / 一字板
    fs = tsp.float_shares_for(lu)   # 优先历史流通股本，缺失回退当前股本
    lu["turnover"] = lu["volume"] * 100.0 / fs
    lu["seal_ratio"] = lu["close"] / lu["limit_price"].replace(0, float("nan"))
    lu["float_mcap"] = lu["close"] * fs
    lu["is_yizi"] = ((lu["open"] == lu["high"]) & (lu["high"] == lu["low"])
                     & (lu["low"] == lu["close"]))

    # 风控硬过滤（提升胜率的主力）
    risk = cfg.get("risk", {})
    breadth_min = float(risk.get("breadth_min", 0.0))
    if breadth_min > 0:
        lu = lu[lu["breadth"] >= breadth_min]
    if risk.get("exclude_yizi", True):
        lu = lu[~lu["is_yizi"]]
    if risk.get("only_first_board", False):
        lu = lu[lu["kind"] == "首板"]
    tmin = float(risk.get("turnover_min", 0.0))
    tmax = float(risk.get("turnover_max", 1.0))
    lu = lu[(lu["turnover"] >= tmin) & (lu["turnover"] <= tmax)]
    lu = lu[lu["seal_ratio"] >= float(risk.get("seal_ratio_min", 0.0))]
    mcap_min = float(risk.get("float_mcap_min", 0.0))
    lu = lu[lu["float_mcap"] >= mcap_min]
    mcap_max = risk.get("float_mcap_max")
    if mcap_max:
        lu = lu[lu["float_mcap"] <= float(mcap_max)]
    if lu.empty:
        return {"trades": 0, "total_return": 0.0, "avg_return": None, "win_rate": None, "results": []}

    # 预分组：symbol → 排序后的日线（reset_index 使 k.iloc 用位置索引，而非被 sort 打乱的标签索引）
    by_symbol = {s: g.sort_values("date").reset_index(drop=True) for s, g in pool.groupby("symbol", sort=False)}
    sc = cfg["scoring"]
    w = sc["weights"]
    cost = cfg.get("transaction_cost", 0.001)
    slippage = cfg.get("slippage", 0.0)
    stamp_tax = cfg.get("stamp_tax", 0.0005)

    trades: List[Dict[str, Any]] = []
    for T, day in lu.groupby("date"):
        sector_count = day["sector"].value_counts()
        rows = []
        for _, r in day.iterrows():
            tech = _tech_score(int(r["streak"]))
            main = min(1.0, int(sector_count.get(r["sector"], 0)) / 10.0)
            safety = 1.0 if sc["price_min"] <= r["close"] <= sc["price_max"] else 0.0
            funds = _turnover_score(float(r["turnover"]), tmin, tmax)
            score = w["mainline"] * main + w["technical"] * tech + w["funds"] * funds + w["safety"] * safety
            rows.append({"symbol": r["symbol"], "code": r["code"], "sector": r["sector"],
                         "price": r["close"], "tech": tech, "safety": safety, "score": score})
        rows.sort(key=lambda x: (-x["score"], -(x["tech"])))
        picks = [x for x in rows if x["safety"] > 0][:top_per_day]

        for p in picks:
            k = by_symbol.get(p["symbol"])
            if k is None:
                continue
            day_positions = k.index[k["date"] == T]
            if len(day_positions) == 0:
                continue
            i = int(day_positions[0])
            is_st = p["symbol"].split(".")[0] in st_codes
            rt = round_trip_return(k, i, hold_days, p["symbol"], is_st, cost, slippage, stamp_tax)
            if rt is None:
                continue
            ret, buy_fill, sell_fill = rt
            trades.append({"date": str(T.date()), "code": p["code"],
                           "name": code_to_name.get(p["code"], p["code"]),
                           "sector": p["sector"], "buy": round(buy_fill, 2),
                           "sell": round(sell_fill, 2), "return": round(ret, 4),
                           "score": round(float(p["score"]), 3)})

    if not trades:
        return {"trades": 0, "total_return": 0.0, "avg_return": None, "win_rate": None, "results": []}
    rets = [t["return"] for t in trades]
    win = sum(1 for r in rets if r > 0) / len(rets)
    equity = _compound_daily_equal_weight(trades)
    return {"trades": len(trades), "avg_return": float(pd.Series(rets).mean()),
            "win_rate": win, "total_return": equity, "results": trades,
            "caveats": ["流通股本优先取 TSP 历史股本（financials/shares），缺失时回退当前 instruments 近似口径"]}


if __name__ == "__main__":
    import argparse

    from src.strategy import load_config

    ap = argparse.ArgumentParser(description="三步首板擒龙 历史回测（TSP 本地数据）")
    ap.add_argument("--start", required=True, help="起始日 YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="结束日 YYYY-MM-DD")
    ap.add_argument("--hold", type=int, default=1, help="持有交易日数")
    ap.add_argument("--top", type=int, default=5, help="每日出票数")
    ap.add_argument("--config", default="config/strategy.json", help="策略配置路径")
    args = ap.parse_args()

    tsp = TSPLocalDataSource()
    if not tsp.available():
        raise SystemExit("TSP 本地数据不可用（G:/TSP/data/kline_daily 不存在）")
    result = run_historical_backtest(
        tsp, args.start, args.end, load_config(args.config),
        hold_days=args.hold, top_per_day=args.top)
    print(json.dumps({k: v for k, v in result.items() if k != "results"},
                     ensure_ascii=False, indent=2))
    for t in result.get("results", []):
        print(f"{t['date']} {t['code']} {t['name']} [{t['sector']}] "
              f"买{t['buy']} 卖{t['sell']} 收益{t['return']:+.2%} 分{t['score']}")
