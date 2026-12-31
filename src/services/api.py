"""
HTTP 接口（FastAPI）。启动：uvicorn src.services.api:app --port 8002

POST /api/dsl/parse     解析表达式（可选提供变量列表做校验）
POST /api/backtest      滚动回测
POST /api/scoring       股票池评分
POST /api/screening     选股（自然语言条件 / 板块成分股评分）
GET  /api/plugins       列出可用插件
GET/POST/DELETE /api/portfolio  持仓（本地存储 + 实时行情）
GET/POST/DELETE /api/alerts     提醒（价格突破/跌破）
GET  /api/market/review  大盘复盘（取自 Daily Stock Analysis 复盘库）
GET  /api/market/reviews 大盘复盘历史列表
POST /api/market/review/sync  同步最新大盘复盘
GET  /api/stock-news     个股利好细化报告（取自个股利好提取器 v1.3）
GET  /api/stock-news/history 个股利好报告历史列表
POST /api/stock-news/sync 同步 / 可选立即运行提取器
GET  /api/stock-profiles  已建档个股列表
GET  /api/stock-profile/{code} 个股档案（行情/估值/财务/技术/利好）
GET  /api/watchlist       关注池清单 + 快照列表 + 最新快照
GET  /api/watchlist/snapshot[/{date}]  跟踪快照（交易日口径）
POST /api/watchlist/import  从 CSV 重新导入关注池
POST /api/watchlist/refresh 批量取行情并生成当日跟踪快照
GET  /api/tools/catalog   工具发现目录（供 AI Agent 按需发现选股能力）
POST /api/tools/call      按工具名统一分发调用
"""
import json
import logging
import os
import re
import subprocess
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from src.backtest.rolling import RollingBacktestEngine, RollingBacktestParams
from src.core.dsl_parser import DSLContext, parse_dsl
from src.core.event_bus import EventType
from src.core.plugin_manager import discover_plugins
from src.data import legacy_profile, market_review, stock_news, stock_profile, watchlist
from src.strategy import auction_picks, daily_picks
from src.data.mx_client import MXClient
from src.data.tdx_client import TDXClient
from src.scoring.engine import ScoringEngine
from src.services.signalMonitorService import SignalMonitorService
from src.services.store import JsonStore

app = FastAPI(title="QLONG-XZH API", version="0.2.0")

# 可选 API 鉴权令牌：设置环境变量 QLONG_API_TOKEN 后，所有 /api/* 需携带
# Authorization: Bearer <token> 或 X-API-Token: <token>；未设置时不鉴权（默认回环访问）。
_API_AUTH_TOKEN = os.environ.get("QLONG_API_TOKEN", "").strip()


@app.middleware("http")
async def _api_auth(request, call_next):
    if _API_AUTH_TOKEN and request.url.path.startswith("/api") \
            and request.url.path != "/api/health":
        auth = (request.headers.get("authorization") or "").strip()
        supplied = (request.headers.get("x-api-token") or "").strip()
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if supplied != _API_AUTH_TOKEN:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=401, content={"detail": "未授权：缺少或错误的 API Token"})
    return await call_next(request)

_signal_hub = SignalMonitorService()
_tdx_client: Optional[TDXClient] = None
_mx_client: Optional[MXClient] = None
_portfolio_store = JsonStore("var/portfolio.json")
_alerts_store = JsonStore("var/alerts.json")

# 启动时把外部工具产出同步到系统本地存储（源数据不可用时记录日志并继续，不阻断启动）
logger = logging.getLogger(__name__)
try:
    market_review.sync_market_reviews()
except Exception as e:
    logger.warning("启动同步大盘复盘失败：%s", e)
try:
    stock_news.sync_stock_news()
except Exception as e:
    logger.warning("启动同步个股利好失败：%s", e)
try:
    if watchlist.load_watchlist() is None:
        watchlist.import_watchlist()
    if watchlist.get_snapshot() is None:
        watchlist.refresh_snapshot()
except Exception as e:
    logger.warning("启动关注池同步失败：%s", e)


def _get_tdx_client() -> TDXClient:
    global _tdx_client
    if _tdx_client is None:
        _tdx_client = TDXClient()
    return _tdx_client


def _get_mx_client() -> MXClient:
    global _mx_client
    if _mx_client is None:
        _mx_client = MXClient()
    return _mx_client


def _get_quote(code: str) -> dict:
    """实时行情：优先通达信，配额/鉴权失败时回退东方财富妙想"""
    try:
        return _get_tdx_client().quotes(code, setcode=_setcode_for(code))
    except Exception as e:
        logger.warning("通达信行情失败(%s)，回退妙想：%s", code, e)
        return _get_mx_client().quote(code)


def _get_kline(code: str, want_num: int = 250) -> pd.DataFrame:
    """日线：优先通达信，配额/鉴权失败时回退东方财富妙想"""
    try:
        return _get_tdx_client().kline(code, setcode=_setcode_for(code), period="4", want_num=want_num)
    except Exception as e:
        logger.warning("通达信日线失败(%s)，回退妙想：%s", code, e)
        return _get_mx_client().kline(code, want_num=want_num)


def _classify_signal(score: float) -> str:
    """综合分 → 买卖信号"""
    if score >= 0.7:
        return "buy"
    if score >= 0.5:
        return "hold"
    return "sell"


def _setcode_for(code: str) -> str:
    """按代码前缀推断市场代码"""
    if code.startswith("6"):
        return "1"   # 沪市
    if code.startswith(("0", "3")):
        return "0"   # 深市
    if code.startswith(("4", "8")):
        return "2"   # 北交所
    return "1"


def _quote_price(code: str) -> Optional[float]:
    """取最新价（失败返回 None）"""
    try:
        hq = _get_quote(code).get("HQInfo", {})
        price = hq.get("Now") or hq.get("Close")
        return float(price) if price else None
    except Exception:
        return None


_SETTINGS_PATH = "var/settings.json"
_DEFAULT_SETTINGS: Dict[str, Any] = {
    "stock_list": "600519,300750,002594",
    "screening_enabled": False,
    "email_notify": True,
    "tushare_token": "",
    "tickflow_key": "",
    "mx_apikey": "",
}
_SECRET_SETTING_KEYS = ("tushare_token", "tickflow_key", "mx_apikey")


def _load_settings() -> Dict[str, Any]:
    try:
        with open(_SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return {**_DEFAULT_SETTINGS, **data}
    except (OSError, json.JSONDecodeError):
        return dict(_DEFAULT_SETTINGS)


def _save_settings(data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(_SETTINGS_PATH), exist_ok=True)
    with open(_SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


class DslRequest(BaseModel):
    expression: str
    variables: Optional[List[str]] = None


class BacktestRequest(BaseModel):
    dates: List[str] = Field(..., description="交易日，ISO 日期，升序")
    close: List[float]
    signals: List[float] = Field(..., description="与 dates 对齐，取值 1 持有 / 0 空仓 / -1 卖出")
    sample_out_sizes: List[int] = [100, 150, 200]
    rolling_window: int = 250
    initial_capital: float = 100_000.0
    transaction_cost: float = 0.001
    lot_size: int = Field(100, ge=1, description="A 股整手（股），默认 100")
    slippage: float = Field(0.0, ge=0, lt=1, description="成交滑点（比例），默认 0")
    stamp_tax: float = Field(0.0005, ge=0, lt=1, description="卖出印花税（比例），默认 0.0005")


class ScoringRow(BaseModel):
    date: str
    stock: str
    close: float
    volume: Optional[float] = None
    market_cap: Optional[float] = None
    shares: Optional[float] = None


class ScoringRequest(BaseModel):
    model_config = {"populate_by_name": True}
    rows: List[ScoringRow]
    universe: List[str]
    as_of: str = Field(alias="asOf")


class ScreeningRequest(BaseModel):
    query: str = Field("主力净流入", description="自然语言选股条件，如 '涨停'、'主力净流入'、'MACD金叉'")
    scope: str = Field("market", description="market=条件选股，board=板块成分股评分")
    board: Optional[str] = Field(None, description="scope=board 时的板块名称或代码，如 '白酒' 或 880766")
    page_size: int = Field(20, description="返回条数（market 模式）")
    exclude_cold: bool = Field(True, description="默认剔除创业板/科创板/北交所/B股/银行/证券/保险/ST")


class BacktestRunRequest(BaseModel):
    scope: str = Field("board", description="board=板块成分股回测，codes=指定代码列表回测")
    board: Optional[str] = Field(None, description="scope=board 时的板块名称或代码")
    codes: Optional[List[str]] = Field(None, description="scope=codes 时的股票代码列表")
    signal_window: int = Field(20, description="均线窗口（信号：收盘价 > N 日均线则持有）")
    rolling_window: int = Field(60, description="样本内窗口（交易日）")
    sample_out_sizes: List[int] = Field([60], description="样本外长度（可多个）")
    initial_capital: float = 100_000.0
    transaction_cost: float = 0.001
    lot_size: int = Field(100, ge=1, description="A 股整手（股），默认 100")
    slippage: float = Field(0.0, ge=0, lt=1, description="成交滑点（比例），默认 0")
    stamp_tax: float = Field(0.0005, ge=0, lt=1, description="卖出印花税（比例），默认 0.0005")
    want_num: int = Field(250, description="每只股票拉取的历史 K 线数量")


class StrategyBacktestRequest(BaseModel):
    start: str = Field(..., description="回测起始日，ISO 日期")
    end: str = Field(..., description="回测结束日，ISO 日期")
    hold_days: int = Field(1, description="持有交易日数（次日开盘买入，hold_days 后开盘卖出）")
    top_per_day: int = Field(5, description="每日按分数选出的股票数量")
    config_path: str = Field("config/strategy.json", description="策略配置路径")


class DecisionsRequest(BaseModel):
    board: Optional[str] = Field(None, description="板块名称或代码（与 codes 二选一）")
    codes: Optional[List[str]] = Field(None, description="股票代码列表（与 board 二选一）")
    top_n: int = Field(50, ge=1, le=500, description="最多返回的信号数量（按分数降序，1~500）")


class PositionRequest(BaseModel):
    code: str = Field(..., description="股票代码")
    name: str = Field("", description="名称（可留空，用代码代替）")
    quantity: int = Field(..., gt=0, description="持仓数量（股）")
    cost: float = Field(..., gt=0, description="成本价")


class AlertRequest(BaseModel):
    code: str = Field(..., description="股票代码")
    name: str = Field("", description="名称（可留空）")
    direction: str = Field("above", description="above=突破价，below=跌破价")
    threshold: float = Field(..., gt=0, description="触发价")


class ChatRequest(BaseModel):
    message: str = Field(..., description="用户问题")


class SettingsUpdate(BaseModel):
    stock_list: Optional[str] = None
    screening_enabled: Optional[bool] = None
    email_notify: Optional[bool] = None
    tushare_token: Optional[str] = None
    tickflow_key: Optional[str] = None
    mx_apikey: Optional[str] = None


@app.get("/api/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}


@app.get("/api/plugins")
def plugins() -> List[Dict[str, str]]:
    return [{"name": p.name, "version": p.version, "class": type(p).__name__} for p in discover_plugins().get_all_plugins()]


@app.get("/api/boards")
def boards(include_local: bool = True) -> Dict[str, Any]:
    """板块目录（行业/概念/本地板块），供回测、决策信号等页面的板块选择器使用"""
    from src.data.board_catalog import list_boards
    return list_boards(include_local=include_local)


@app.get("/api/signals")
def signals(limit: int = 20) -> Dict[str, Any]:
    """最近收到的信号（通过 start_signal_hub() 启动后开始记录）"""
    if limit <= 0:
        raise HTTPException(400, "limit 必须为正整数")
    recent = _signal_hub.get_recent_signals(limit=limit)
    return {"total": len(recent), "summary": _signal_hub.get_signal_summary(),
            "signals": [vars(s) | {"timestamp": s.timestamp.isoformat()} for s in recent]}


def start_signal_hub(event_bus) -> "SignalMonitorService":
    """用事件总线启动信号记录（供 uvicorn 启动时调用）"""
    _signal_hub.event_bus = event_bus
    event_bus.subscribe(EventType.SIGNAL_GENERATED, _signal_hub._on_bus_event)
    return _signal_hub


@app.post("/api/dsl/parse")
def dsl_parse(req: DslRequest) -> Dict[str, Any]:
    context = DSLContext({v: "" for v in req.variables}) if req.variables is not None else None
    parsed = parse_dsl(req.expression, context)
    return parsed.to_dict()


@app.post("/api/backtest")
def backtest(req: BacktestRequest) -> Dict[str, Any]:
    if not (len(req.dates) == len(req.close) == len(req.signals)):
        raise HTTPException(400, "dates、close、signals 的长度必须一致")
    try:
        index = pd.DatetimeIndex([pd.Timestamp(d) for d in req.dates])
        data = pd.DataFrame({"close": req.close}, index=index)
        signals = pd.Series(req.signals, index=index, dtype=float)
        engine = RollingBacktestEngine(RollingBacktestParams(list(req.sample_out_sizes), req.rolling_window))
        engine.run(data, signals, req.initial_capital, req.transaction_cost,
                   lot_size=req.lot_size, slippage=req.slippage, stamp_tax=req.stamp_tax)
        summary = engine.aggregate_results()
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"回测失败：{e}") from e
    return {"count": summary["count"], "by_sample_out": summary["by_sample_out"], "results": summary["results"]}


@app.post("/api/scoring")
def scoring(req: ScoringRequest) -> Dict[str, Any]:
    if not req.rows:
        raise HTTPException(400, "rows 不能为空")
    try:
        rows = pd.DataFrame([r.model_dump() for r in req.rows])
        data = rows.set_index(pd.DatetimeIndex(pd.to_datetime(rows["date"])))
        results = ScoringEngine().score_universe(data, req.universe, datetime.fromisoformat(req.as_of))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"评分失败：{e}") from e
    return {"count": len(results), "results": [r.to_dict() for r in results]}


@app.post("/api/screening")
def screening(req: ScreeningRequest) -> Dict[str, Any]:
    """选股：scope=market 走通达信自然语言选股；scope=board 对板块成分股评分排序"""
    try:
        if req.scope == "board":
            if not req.board:
                raise HTTPException(400, "scope=board 时需要提供 board")
            from src.data.pool import TDXPoolDataSource, score_board
            ds = TDXPoolDataSource()
            try:
                cons = ds.get_board_constituents(req.board)
            except ValueError as e:
                raise HTTPException(400, f"无效板块：{e}") from e
            name_map = {c["code"]: c["name"] for c in cons}
            r = score_board(req.board)
            from src.data.screening_filter import filter_rows
            rows = []
            for s in r.ranked():
                cap = s.factor_scores.get("market_cap")
                rows.append({
                    "code": s.universe_id,
                    "name": name_map.get(s.universe_id, s.universe_id),
                    "price": None, "change": None, "sector": None, "market": None,
                    "score": s.score, "percentile": s.percentile,
                    "market_cap": cap,
                })
            results = filter_rows(rows, req.exclude_cold)
            return {"total": len(results), "results": results,
                    "as_of": r.as_of.isoformat(), "exclude_cold": req.exclude_cold}
        page = _get_tdx_client().screen_stocks_page(
            req.query, req.page_size, exclude_cold=req.exclude_cold)
        from src.data.screening_filter import filter_rows
        results = filter_rows(page["results"], req.exclude_cold)
        for r in results:
            r.update({"score": None, "percentile": None, "market_cap": None})
        out = {"total": len(results), "match_total": page["total"],
               "results": results, "exclude_cold": req.exclude_cold}
        # 通达信配额耗尽时透传降级元信息，前端展示来源/时点而不是笼统报错
        for key in ("provider", "degraded", "degrade_reason", "as_of", "quote_time",
                    "as_of_source", "coverage_note", "notes"):
            if key in page:
                out[key] = page[key]
        return out
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"选股失败：{e}") from e


@app.get("/api/screening/smart")
def screening_smart(top_n: int = 3, price_min: float = 4.0,
                    price_max: float = 15.0) -> Dict[str, Any]:
    """按大盘情绪自动选股：主线资金跟随 + 不追高 + 冷门排除，默认 4~15 元取 3 只"""
    from src.data.screening_filter import EXCLUDE_DESCRIPTION
    from src.strategy.emotion_picker import pick_stocks

    try:
        out = pick_stocks(top_n=max(1, min(top_n, 20)),
                          price_min=price_min, price_max=price_max)
    except Exception as e:
        raise HTTPException(502, f"智能选股失败：{e}") from e
    for r in out["results"]:
        r.update({"score": None, "percentile": None, "market_cap": None})
    out["exclude_cold"] = True
    out["exclude_description"] = EXCLUDE_DESCRIPTION
    return out


@app.get("/api/screening/tech")
def screening_tech(top_n: int = 3, price_min: float = 4.0,
                   price_max: float = 15.0) -> Dict[str, Any]:
    """8 条件技术形态选股：涨幅/市值/换手/量比/量价/均线/强于大盘/主力流入"""
    from src.data.screening_filter import EXCLUDE_DESCRIPTION
    from src.strategy.tech_picker import pick_technical_stocks

    try:
        out = pick_technical_stocks(top_n=max(1, min(top_n, 20)),
                                    price_min=price_min, price_max=price_max)
    except Exception as e:
        raise HTTPException(502, f"技术形态选股失败：{e}") from e
    for r in out["results"]:
        r.update({"score": None, "percentile": None, "market_cap": None})
    out["exclude_cold"] = True
    out["exclude_description"] = EXCLUDE_DESCRIPTION
    return out


@app.get("/api/screening/endday")
def screening_endday(top_n: int = 5, price_min: float = 4.0,
                     price_max: float = 15.0) -> Dict[str, Any]:
    """尾盘选股（14:30~14:55）：涨幅2~5% + 量比>1.5 + 换手3~15% + 4~15元 + 排除低价值股"""
    from src.data.screening_filter import EXCLUDE_DESCRIPTION
    from src.strategy.endday_picker import pick_endday_stocks

    try:
        out = pick_endday_stocks(top_n=max(1, min(top_n, 20)),
                                 price_min=price_min, price_max=price_max,
                                 use_active_pool=True)
    except Exception as e:
        raise HTTPException(502, f"尾盘选股失败：{e}") from e
    for r in out["results"]:
        r.update({"score": None, "percentile": None, "market_cap": None})
    out["exclude_cold"] = True
    out["exclude_description"] = EXCLUDE_DESCRIPTION
    return out


@app.post("/api/backtest/run")
def backtest_run(req: BacktestRunRequest) -> Dict[str, Any]:
    """板块/代码池回测：拉 K 线 → 均线信号 → 滚动样本外回测"""
    from src.data.pool import TDXPoolDataSource, backtest_board, backtest_pool, default_ma_signal

    signal_fn = lambda kline: default_ma_signal(kline, req.signal_window)  # noqa: E731
    name_map: Dict[str, str] = {}
    try:
        if req.scope == "board":
            if not req.board:
                raise HTTPException(400, "scope=board 时需要提供 board")
            ds = TDXPoolDataSource()
            try:
                cons = ds.get_board_constituents(req.board)
            except ValueError as e:
                raise HTTPException(400, f"无效板块：{e}") from e
            name_map = {c["code"]: c["name"] for c in cons}
            pool_results = backtest_board(
                req.board, signal_fn=signal_fn, rolling_window=req.rolling_window,
                sample_out_sizes=req.sample_out_sizes, initial_capital=req.initial_capital,
                transaction_cost=req.transaction_cost, lot_size=req.lot_size,
                slippage=req.slippage, stamp_tax=req.stamp_tax, want_num=req.want_num)
        else:
            if not req.codes:
                raise HTTPException(400, "scope=codes 时需要提供 codes")
            name_map = {c: c for c in req.codes}
            pool_results = backtest_pool(
                req.codes, signal_fn=signal_fn, rolling_window=req.rolling_window,
                sample_out_sizes=req.sample_out_sizes, initial_capital=req.initial_capital,
                transaction_cost=req.transaction_cost, lot_size=req.lot_size,
                slippage=req.slippage, stamp_tax=req.stamp_tax, want_num=req.want_num)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"回测失败：{e}") from e

    results = []
    for r in pool_results:
        folds = []
        if r.ok and r.results:
            for f in r.results:
                folds.append({
                    "start_date": f.start_date.date().isoformat(),
                    "end_date": f.end_date.date().isoformat(),
                    "sample_out_days": f.sample_out_days,
                    "total_return": f.total_return,
                    "sharpe_ratio": f.sharpe_ratio,
                    "max_drawdown": f.max_drawdown,
                    "win_rate": f.win_rate,
                    "n_trades": len(f.trades),
                })
        results.append({"code": r.code, "name": name_map.get(r.code, r.code),
                        "ok": r.ok, "error": r.error, "folds": folds})
    return {"total": len(results), "results": results}


@app.post("/api/strategy/backtest")
def strategy_backtest(req: StrategyBacktestRequest) -> Dict[str, Any]:
    """三步首板擒龙策略：用 TSP 本地日线跑历史回测（无需行情 API）"""
    from src.strategy import load_config
    from src.strategy.backtest import run_historical_backtest
    from src.data.tsp_local import TSPLocalDataSource
    base = os.path.abspath("config")
    resolved = os.path.abspath(req.config_path)
    if not (resolved == base or resolved.startswith(base + os.sep)):
        raise HTTPException(400, "config_path 仅允许 config/ 目录下的 JSON 文件")
    try:
        tsp = TSPLocalDataSource()
        if not tsp.available():
            raise HTTPException(502, "TSP 本地数据不可用（G:/TSP/data/kline_daily 不存在）")
        cfg = load_config(req.config_path)
        result = run_historical_backtest(
            tsp, req.start, req.end, cfg, hold_days=req.hold_days, top_per_day=req.top_per_day)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"策略回测失败：{e}") from e
    return result


@app.post("/api/signals/decisions")
def decisions(req: DecisionsRequest) -> Dict[str, Any]:
    """决策信号：对板块/代码池评分，按分数分类为买入/持有/卖出"""
    from src.data.pool import TDXPoolDataSource, score_pool
    try:
        if req.board:
            ds = TDXPoolDataSource()
            try:
                cons = ds.get_board_constituents(req.board)
            except ValueError as e:
                raise HTTPException(400, f"无效板块：{e}") from e
            name_map = {c["code"]: c["name"] for c in cons}
            codes = [c["code"] for c in cons]
            setcode = {c["code"]: c["setcode"] for c in cons}
            r = score_pool(codes, setcode=setcode, client=ds.client)
        elif req.codes:
            name_map = {c: c for c in req.codes}
            r = score_pool(req.codes)
        else:
            raise HTTPException(400, "需要提供 board 或 codes")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"决策信号生成失败：{e}") from e

    signals = []
    for s in r.ranked():
        if s.score is None:
            continue
        signals.append({
            "code": s.universe_id,
            "name": name_map.get(s.universe_id, s.universe_id),
            "signal": _classify_signal(s.score),
            "score": s.score,
            "percentile": s.percentile,
            "market_cap": s.factor_scores.get("market_cap"),
            "factors": s.factor_scores,
            "factor_errors": s.factor_errors,
        })
    return {"as_of": r.as_of.isoformat(), "total": len(signals), "signals": signals[:req.top_n]}


@app.get("/api/portfolio")
def get_portfolio() -> Dict[str, Any]:
    """持仓列表 + 实时行情 + 盈亏"""
    positions = _portfolio_store.all()
    items = []
    total_cost = total_value = 0.0
    for p in positions:
        price = _quote_price(p["code"])
        qty = int(p["quantity"])
        cost = float(p["cost"])
        value = price * qty if price is not None else None
        pnl = (price - cost) * qty if price is not None else None
        if value is not None:
            total_value += value
        total_cost += cost * qty
        items.append({**p, "price": price, "value": value, "pnl": pnl})
    return {"total": len(items), "positions": items,
            "total_cost": total_cost, "total_value": total_value,
            "total_pnl": total_value - total_cost}


@app.post("/api/portfolio")
def add_position(req: PositionRequest) -> Dict[str, Any]:
    """新增或更新持仓（按代码）"""
    item = {"code": req.code, "name": req.name or req.code,
            "quantity": req.quantity, "cost": req.cost}
    return _portfolio_store.upsert(item, "code")


@app.delete("/api/portfolio/{code}")
def delete_position(code: str) -> Dict[str, Any]:
    _portfolio_store.delete("code", code)
    return {"deleted": code}


@app.get("/api/alerts")
def get_alerts() -> Dict[str, Any]:
    """提醒列表 + 实时价 + 是否触发"""
    alerts = _alerts_store.all()
    items = []
    for a in alerts:
        price = _quote_price(a["code"])
        threshold = float(a["threshold"])
        triggered = False
        if price is not None:
            triggered = (price >= threshold) if a.get("direction") == "above" else (price <= threshold)
        items.append({**a, "price": price, "triggered": triggered})
    return {"total": len(items), "alerts": items}


@app.post("/api/alerts")
def add_alert(req: AlertRequest) -> Dict[str, Any]:
    if req.direction not in ("above", "below"):
        raise HTTPException(400, "direction 必须是 above 或 below")
    item = {"id": uuid.uuid4().hex[:8], "code": req.code, "name": req.name or req.code,
            "direction": req.direction, "threshold": req.threshold}
    return _alerts_store.upsert(item, "id")


@app.delete("/api/alerts/{alert_id}")
def delete_alert(alert_id: str) -> Dict[str, Any]:
    _alerts_store.delete("id", alert_id)
    return {"deleted": alert_id}


@app.post("/api/chat")
def chat(req: ChatRequest) -> Dict[str, Any]:
    """数据驱动的智能问答：识别股票代码返回真实行情；单只代码返回综合分析报告，多只返回摘要"""
    codes = re.findall(r"\b(\d{6})\b", req.message)
    if not codes:
        return {"reply": "我可以帮你查个股行情。请发送股票代码（如 600519 贵州茅台），"
                         "我会返回最新价、估值和近期走势。"}

    unique = list(dict.fromkeys(codes))  # 去重保序
    # 单只股票 → 综合分析报告
    if len(unique) == 1:
        code = unique[0]
        try:
            from src.data.stock_analysis import analyze_stock
            r = analyze_stock(code)
            return {"reply": r["report"], "code": code, "name": r["name"], "verdict": r["verdict"]}
        except Exception as e:
            return {"reply": f"{code}：综合分析生成失败（{type(e).__name__}：{e}），"
                             f"可能上游行情暂不可用，请稍后重试。"}

    # 多只股票 → 紧凑摘要
    lines = []
    for code in unique[:5]:
        try:
            q = _get_quote(code)
            name = q.get("BaseInfo", {}).get("Name") or code
            hq = q.get("HQInfo", {})
            close = hq.get("Now") or hq.get("Close")
            ext = q.get("ExtInfo", {})
            pe = ext.get("SYL")
            zsz = ext.get("ZSZ")
            trend = None
            try:
                k = _get_kline(code, want_num=21)
                if len(k) >= 21:
                    trend = float(k["close"].iloc[-1] / k["close"].iloc[-21] - 1)
            except Exception:
                pass
            parts = [f"{name}（{code}）"]
            if close is not None:
                parts.append(f"最新价 {float(close):.2f}")
            if pe is not None:
                parts.append(f"市盈率 {float(pe):.2f}")
            if zsz is not None:
                parts.append(f"总市值 {float(zsz) / 1e8:.0f} 亿")
            if trend is not None:
                parts.append(f"20 日 {trend:+.1%}")
            lines.append(" · ".join(parts))
        except Exception as e:
            lines.append(f"{code}：取数失败（{e}）")
    lines.append("\n> 提示：发送单个股票代码可获取完整综合分析报告。")
    return {"reply": "\n".join(lines)}


def _redact_settings(s: Dict[str, Any]) -> Dict[str, Any]:
    """对外返回配置时把凭据字段脱敏，避免明文泄露。"""
    out = dict(s)
    for k in _SECRET_SETTING_KEYS:
        if out.get(k):
            out[k] = "***"
    return out


@app.get("/api/settings")
def get_settings() -> Dict[str, Any]:
    return _redact_settings(_load_settings())


@app.post("/api/settings")
def update_settings(req: SettingsUpdate) -> Dict[str, Any]:
    s = _load_settings()
    for field in ("stock_list", "screening_enabled", "email_notify",
                  "tushare_token", "tickflow_key", "mx_apikey"):
        value = getattr(req, field)
        if value is None:
            continue
        if field in _SECRET_SETTING_KEYS and value == "***":
            continue  # 前端回传的掩码表示「保持现有值不变」
        s[field] = value
    _save_settings(s)
    return _redact_settings(s)


# ---------------------------------------------------------------- 大盘复盘
@app.get("/api/market/review")
def get_market_review(date: Optional[str] = None) -> Dict[str, Any]:
    """取大盘复盘（默认最新交易日，可传 date=YYYY-MM-DD）"""
    item = market_review.get_review(date)
    if item is None:
        raise HTTPException(404, "未找到大盘复盘" + (f"：{date}" if date else ""))
    return item


@app.get("/api/market/reviews")
def get_market_reviews() -> Dict[str, Any]:
    """大盘复盘历史列表（不含正文，供日期切换）"""
    items = market_review.load_reviews()
    return {
        "total": len(items),
        "reviews": [
            {
                "date": it.get("date"),
                "title": it.get("title"),
                "generated_at": it.get("generated_at"),
                "score": (it.get("market_light") or {}).get("score"),
                "label": (it.get("market_light") or {}).get("label"),
                "market_status": (it.get("summary") or {}).get("market_status"),
                "source": it.get("source"),
            }
            for it in items
        ],
    }


@app.post("/api/market/review/sync")
def sync_market_review() -> Dict[str, Any]:
    """从 Daily Stock Analysis 复盘库同步最新大盘复盘到本系统"""
    return market_review.sync_market_reviews()


@app.post("/api/market/review/generate")
def generate_market_review() -> Dict[str, Any]:
    """本地自算大盘复盘（通达信主要指数日线，不依赖 Daily Stock Analysis 外部工具）"""
    from src.data.market_review_generator import generate_market_review as _gen
    try:
        return _gen()
    except Exception as e:
        raise HTTPException(502, f"大盘复盘生成失败：{e}") from e


# ---------------------------------------------------------------- 个股利好提取器
class StockNewsSyncRequest(BaseModel):
    run_extractor: bool = False


@app.get("/api/stock-news")
def get_stock_news(date: Optional[str] = None) -> Dict[str, Any]:
    """取个股利好细化报告（默认最新交易日，可传 date=YYYY-MM-DD）"""
    item = stock_news.get_report(date)
    if item is None:
        raise HTTPException(404, "未找到个股利好报告" + (f"：{date}" if date else ""))
    return item


@app.get("/api/stock-news/history")
def get_stock_news_history() -> Dict[str, Any]:
    """个股利好报告历史列表（不含明细，供日期切换）"""
    items = stock_news.load_reports()
    return {
        "total": len(items),
        "reports": [
            {
                "date": it.get("date"),
                "title": it.get("title"),
                "generated_at": it.get("generated_at"),
                "mode": it.get("mode"),
                "stats": it.get("stats"),
                "source": it.get("source"),
            }
            for it in items
        ],
    }


@app.post("/api/stock-news/sync")
def sync_stock_news(req: Optional[StockNewsSyncRequest] = None) -> Dict[str, Any]:
    """同步最新个股利好报告；run_extractor=true 时先调用提取器无界面抓取一次"""
    if req and req.run_extractor:
        try:
            return stock_news.run_extractor()
        except subprocess.TimeoutExpired:
            raise HTTPException(504, "提取器超时（超过 180 秒），请稍后重试")
        except Exception as e:
            raise HTTPException(502, f"提取器执行失败：{e}")
    return stock_news.sync_stock_news()


# ---------------------------------------------------------------- 个股档案
class ProfileBuildRequest(BaseModel):
    codes: Optional[List[str]] = None
    limit: Optional[int] = None
    fetch: bool = False


@app.get("/api/stock-profiles")
def get_stock_profiles() -> Dict[str, Any]:
    """返回已建档个股列表（var/stock_profiles）"""
    items = stock_profile.list_stock_profiles()
    return {"count": len(items), "profiles": items}


@app.post("/api/stock-profiles/build")
def build_stock_profiles_batch(req: ProfileBuildRequest) -> Dict[str, Any]:
    """批量建档：传 codes 清单，或 fetch=true 从选股器按档案建立范围取候选。"""
    from src.data.profile_universe import fetch_profile_universe_codes
    if req.fetch:
        codes = fetch_profile_universe_codes()
    elif req.codes:
        codes = req.codes
    else:
        raise HTTPException(400, "需要提供 codes 或 fetch=true")
    return stock_profile.build_profiles_batch(codes, req.limit)


@app.get("/api/stock-profile/{code}")
def get_stock_profile(code: str, cached: bool = False) -> Dict[str, Any]:
    """建立或读取单只个股档案；cached=true 时仅读本地缓存"""
    if not re.match(r"^\d{6}$", str(code).strip()):
        raise HTTPException(400, "股票代码须为 6 位数字")
    if cached:
        p = stock_profile.load_stock_profile(code)
        if p is None:
            raise HTTPException(404, f"个股 {code} 尚未建档")
        return p
    try:
        return stock_profile.build_stock_profile(code)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"个股档案建立失败：{e}") from e


@app.get("/api/stock-profile/{code}/history")
def get_stock_profile_history(code: str) -> Dict[str, Any]:
    """读取个股历史档案（资金画像 / 股性快照 / 摘帽标记 / 历史事件，只读本地库）"""
    if not re.match(r"^\d{6}$", str(code).strip()):
        raise HTTPException(400, "股票代码须为 6 位数字")
    return legacy_profile.get_legacy_profile(code)


@app.get("/api/stock-analysis/{code}")
def get_stock_analysis(code: str) -> Dict[str, Any]:
    """个股综合分析报告：技术面 + 量价 + 估值财务 + 风险排查 + 操作建议 + 一句话总结"""
    from src.data.stock_analysis import analyze_stock
    if not re.match(r"^\d{6}$", str(code).strip()):
        raise HTTPException(400, "股票代码须为 6 位数字")
    try:
        return analyze_stock(code)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"个股综合分析失败：{e}") from e


# ---------------------------------------------------------------- 每日选股归档
class DailyPicksGenerateRequest(BaseModel):
    date: Optional[str] = None
    top_n: int = 3
    price_min: float = 4.0
    price_max: float = 15.0


@app.get("/api/daily-picks")
def get_daily_picks_archive() -> Dict[str, Any]:
    """每日选股归档：日期列表 + 最新一日入选股票"""
    return {
        **daily_picks.list_daily_picks(),
        "latest": daily_picks.get_daily_picks(),
    }


@app.get("/api/daily-picks/{date}")
def get_daily_picks_by_date(date: str) -> Dict[str, Any]:
    """按交易日读取每日选股归档"""
    try:
        item = daily_picks.get_daily_picks(date)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if item is None:
        raise HTTPException(404, f"未找到 {date} 的每日选股归档")
    return item


@app.post("/api/daily-picks/generate")
def generate_daily_picks(req: Optional[DailyPicksGenerateRequest] = None) -> Dict[str, Any]:
    """执行当日选股（大盘情绪 + 8 条件技术形态）并落盘展示"""
    r = req or DailyPicksGenerateRequest()
    try:
        return daily_picks.generate_daily_picks(
            date=r.date, top_n=r.top_n, price_min=r.price_min, price_max=r.price_max)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"每日选股生成失败：{e}") from e


# ---------------------------------------------------------------- 关注池跟踪
class WatchlistImportRequest(BaseModel):
    csv_path: Optional[str] = None


class WatchlistRefreshRequest(BaseModel):
    date: Optional[str] = None


def _check_csv_path(path: str) -> str:
    if not path.lower().endswith(".csv"):
        raise HTTPException(400, "csv_path 须为 .csv 文件")
    resolved = os.path.abspath(path)
    if not os.path.isfile(resolved):
        raise HTTPException(400, "csv_path 文件不存在")
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    default_csv = os.path.abspath(watchlist.DEFAULT_CSV) if watchlist.DEFAULT_CSV else ""
    under_root = False
    try:
        under_root = os.path.commonpath([root, resolved]) == root
    except ValueError:
        under_root = False
    if not under_root and (not default_csv or resolved != default_csv):
        raise HTTPException(400, "csv_path 仅允许项目目录内或默认关注池 CSV")
    return resolved


@app.get("/api/watchlist")
def get_watchlist() -> Dict[str, Any]:
    """关注池清单 + 快照列表 + 最新一份跟踪快照"""
    wl = watchlist.load_watchlist() or watchlist.import_watchlist()
    return {**wl, "snapshots": watchlist.list_snapshots(),
            "latest": watchlist.get_snapshot()}


@app.get("/api/watchlist/snapshot")
def get_watchlist_snapshot() -> Dict[str, Any]:
    """最新跟踪快照（含板块聚合、异动清单、利好命中）"""
    s = watchlist.get_snapshot()
    if s is None:
        raise HTTPException(404, "尚无跟踪快照，请先调用 /api/watchlist/refresh")
    return s


@app.get("/api/watchlist/snapshot/{date}")
def get_watchlist_snapshot_by_date(date: str) -> Dict[str, Any]:
    try:
        s = watchlist.get_snapshot(date)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if s is None:
        raise HTTPException(404, f"未找到 {date} 的跟踪快照")
    return s


@app.post("/api/watchlist/import")
def import_watchlist_api(req: Optional[WatchlistImportRequest] = None) -> Dict[str, Any]:
    """从 CSV 重新导入关注池（源文件只读）"""
    r = req or WatchlistImportRequest()
    try:
        return watchlist.import_watchlist(_check_csv_path(r.csv_path) if r.csv_path else None)
    except (OSError, ValueError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/watchlist/refresh")
def refresh_watchlist_snapshot(req: Optional[WatchlistRefreshRequest] = None) -> Dict[str, Any]:
    """批量取最近交易日行情并生成/覆盖当日跟踪快照"""
    r = req or WatchlistRefreshRequest()
    try:
        return watchlist.refresh_snapshot(date=r.date)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"跟踪快照生成失败：{e}") from e


# ---------------------------------------------------------------- 集合竞价双方案选股
@app.get("/api/auction-picks")
def get_auction_picks(date: Optional[str] = None, universe: Optional[str] = "first_board") -> Dict[str, Any]:
    """读取当日集合竞价双方案选股结果；默认昨日首板口径，universe=watchlist 为 27 只对照口径"""
    d = date or datetime.now().strftime("%Y-%m-%d")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        raise HTTPException(400, "date 须为 YYYY-MM-DD 格式")
    suffix = "" if universe == "watchlist" else "_first_board"
    p = auction_picks.PICK_DIR / f"{d}{suffix}.json"
    if not p.exists():
        raise HTTPException(404, f"尚无 {d} 竞价选股结果（universe={universe}）")
    return json.loads(p.read_text(encoding="utf-8"))


@app.get("/api/first-board-pool")
def get_first_board_pool() -> Dict[str, Any]:
    """读取昨日首板池及连板剔除依据（连续涨停天数）"""
    from src.strategy import first_board
    pool = first_board.load_pool()
    if not pool:
        raise HTTPException(404, "尚无首板池，请先刷新")
    return pool


@app.get("/api/auction-picks/track")
def get_auction_track(date: Optional[str] = None) -> Dict[str, Any]:
    """读取全天跟踪摘要：两方案等权收益、胜率、超额、回撤与结论"""
    d = date or datetime.now().strftime("%Y-%m-%d")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        raise HTTPException(400, "date 须为 YYYY-MM-DD 格式")
    p = auction_picks.PICK_DIR / f"{d}_track.json"
    if not p.exists():
        raise HTTPException(404, f"尚无 {d} 盘中跟踪采样")
    return json.loads(p.read_text(encoding="utf-8"))


@app.post("/api/auction-picks/evaluate")
def evaluate_auction_picks() -> Dict[str, Any]:
    """立即采样一次并生成收盘评估快报（含哪套方案更合适的量化结论）"""
    try:
        return auction_picks.run_evaluate()
    except Exception as e:
        raise HTTPException(502, f"竞价方案评估失败：{e}") from e


@app.get("/api/gain4-pick")
def get_gain4_pick(as_of: Optional[str] = None, top_n: int = 10,
                   with_gate: bool = True) -> Dict[str, Any]:
    """次日 4% 候选选股（追涨停强势股），推荐出口默认经妙想互查终审后放行"""
    from src.strategy.gain4_pick import pick_gain4_stocks
    from src.strategy.mx_final_gate import run_final_gate
    try:
        raw = pick_gain4_stocks(as_of=as_of, top_n=max(1, min(top_n, 30)))
        return run_final_gate(raw, as_of=as_of, with_mx=with_gate) if with_gate else raw
    except Exception as e:
        raise HTTPException(502, f"次日4%候选选股失败：{e}") from e


@app.get("/api/gain4-pick/final-gate")
def get_gain4_final_gate(as_of: Optional[str] = None) -> Dict[str, Any]:
    """读取妙想互查终审留痕（放行/拦截清单与证据来源）"""
    from src.strategy.mx_final_gate import GATE_DIR, _read_json
    if as_of:
        if not str(as_of).isdigit() or len(str(as_of)) != 8:
            raise HTTPException(400, "as_of 须为 YYYYMMDD")
        data = _read_json(GATE_DIR / f"gate_{as_of}.json", None)
        if not data:
            raise HTTPException(404, f"未生成 {as_of} 的妙想互查终审记录")
        return data
    files = sorted(GATE_DIR.glob("gate_*.json"))
    if not files:
        return {"available": False, "note": "暂无妙想互查终审记录"}
    return _read_json(files[-1], None) or {"available": False}


@app.get("/api/mainline-intel")
def get_mainline_intel(as_of: Optional[str] = None) -> Dict[str, Any]:
    """短线主线情报验证结果（只读缓存；只做复盘与人工观察，不干预 gain4_pick 出票排序）"""
    from src.strategy.mainline_intel import INTEL_DIR, _read_json
    if as_of:
        if not str(as_of).isdigit() or len(str(as_of)) != 8:
            raise HTTPException(400, "as_of 须为 YYYYMMDD")
        data = _read_json(INTEL_DIR / f"intel_{as_of}.json")
        if not data:
            raise HTTPException(404, f"未生成 {as_of} 的主线情报")
        return data
    files = sorted(INTEL_DIR.glob("intel_*.json"))
    if not files:
        return {"available": False, "note": "暂无主线情报缓存"}
    return _read_json(files[-1]) or {"available": False}


@app.get("/api/hot-mainline")
def get_hot_mainline(as_of: Optional[str] = None) -> Dict[str, Any]:
    """热点主线快照（接入根目录 热点主线.html 同源四路数据与 100 分主线评分，只读）。"""
    from src.data.hot_mainline import load_snapshot
    if as_of:
        token = str(as_of).replace("-", "")
        if not token.isdigit() or len(token) != 8:
            raise HTTPException(400, "as_of 须为 YYYYMMDD 或 YYYY-MM-DD")
        data = load_snapshot(token)
        if not data:
            raise HTTPException(404, f"未生成 {token} 的热点主线快照")
        return data
    data = load_snapshot()
    if not data:
        return {"available": False, "note": "暂无热点主线快照，可执行 POST /api/hot-mainline/refresh 生成"}
    return data


@app.post("/api/hot-mainline/refresh")
def refresh_hot_mainline(as_of: Optional[str] = None, days: int = 5) -> Dict[str, Any]:
    """刷新热点主线快照（与 15:12 收盘定时快照同源，不改任何核心选股门槛）。"""
    from src.data.hot_mainline import build_snapshot
    data = build_snapshot(as_of=as_of, n_days=max(1, min(int(days), 10)))
    if data.get("status") != "ok":
        raise HTTPException(502, f"热点主线快照生成失败：{data}")
    return {k: data.get(k) for k in ("status", "date", "generated_at", "n_days",
                                     "source", "mainline_count", "data_gaps", "snapshot_path")}


@app.get("/hot-mainline", include_in_schema=False)
def hot_mainline_dashboard():
    """托管 热点主线.html 看板（系统统一入口，与 /api/hot-mainline 共用数据口径）。"""
    from src.data.hot_mainline import DASHBOARD_PATH
    if not DASHBOARD_PATH.is_file():
        raise HTTPException(404, "热点主线.html 不存在")
    return FileResponse(DASHBOARD_PATH, media_type="text/html; charset=utf-8")


@app.get("/api/active-pool")
def get_active_pool(as_of: Optional[str] = None, code: Optional[str] = None) -> Dict[str, Any]:
    """短线活股基础池（只读）：近 30 自然日涨停/炸板活股，每日尾盘选股唯一候选范围。"""
    from src.strategy.active_stock_pool import load_pool
    data = load_pool(as_of)
    if code:
        prof = next((p for p in (data.get("profiles") or []) if p.get("code") == str(code).zfill(6)), None)
        if not prof:
            raise HTTPException(404, f"代码 {code} 不在活股池内或档案不存在")
        return prof
    if not data.get("codes"):
        return {"available": False, "note": "活股池缺失或为空，尾盘选股按纪律 fail-closed，不池外选股",
                "as_of": data.get("as_of")}
    return data


@app.get("/api/cold-pool")
def get_cold_pool(as_of: Optional[str] = None) -> Dict[str, Any]:
    """冷门低价股池每日档案与累计进度（只读研究层，不干预 gain4_pick 出票排序）"""
    from src.strategy.cold_pool import CACHE_DIR, DAILY_DIR, _read_json
    if as_of:
        if not str(as_of).isdigit() or len(str(as_of)) != 8:
            raise HTTPException(400, "as_of 须为 YYYYMMDD")
        data = _read_json(DAILY_DIR / f"{as_of}.json", None)
        if not data:
            raise HTTPException(404, f"未生成 {as_of} 的冷门池档案")
        return data
    files = sorted(DAILY_DIR.glob("*.json"))
    ledger = _read_json(CACHE_DIR / "ledger.json", {})
    return {
        "available": bool(files),
        "latest_date": files[-1].stem if files else None,
        "latest": _read_json(files[-1], None) if files else None,
        "ledger": ledger,
    }


@app.get("/api/strategy-catalog")
def strategy_catalog(category: Optional[str] = None) -> Dict[str, Any]:
    """9 大类选股策略目录（源自益盟操盘手策略库），可按 category 过滤"""
    from src.strategy import catalog
    cats = catalog.list_categories()
    if category:
        cats = [c for c in cats if c["id"] == category or c["name"] == category]
        if not cats:
            raise HTTPException(404, f"未知策略大类：{category}")
    return {"name": "选股策略目录", "count": len(cats), "categories": cats}


# ---------------------------------------------------------------- 工具发现接口
# 借鉴 OpenBB MCP Server 的 tool discovery：只暴露少量工具目录与统一分发入口，
# 让 AI Agent 用「发现 → 调用」两步使用选股能力，避免暴露全量 OpenAPI 造成上下文膨胀。
TOOL_CATALOG: List[Dict[str, Any]] = [
    {"name": "screen_stocks", "label": "自然语言选股", "method": "POST", "path": "/api/screening",
     "description": "按自然语言条件选股（通达信配额耗尽时自动降级到东方财富妙想条件选股，响应带 provider/degraded/quote_time），默认剔除创业板/科创板/北交所/B股/银行/证券/保险/ST",
     "arguments": {"query": "字符串，如「股价4到15元 主力净流入」", "scope": "market 或 board",
                   "board": "板块名（scope=board 时必填）", "page_size": "整数，默认 20",
                   "exclude_cold": "布尔值，默认 true"}},
    {"name": "screen_smart", "label": "大盘情绪智能选股", "method": "GET", "path": "/api/screening/smart",
     "description": "读最新大盘复盘判档，按主线资金跟随 + 不追高规则选股",
     "arguments": {"top_n": "整数，默认 3", "price_min": "浮点数，默认 4", "price_max": "浮点数，默认 15"}},
    {"name": "screen_tech", "label": "8 条件技术形态选股", "method": "GET", "path": "/api/screening/tech",
     "description": "按涨幅/市值/换手/量比/成交量/量价齐升/均线多头/强于大盘/主力流入分层选股",
     "arguments": {"top_n": "整数，默认 3", "price_min": "浮点数，默认 4", "price_max": "浮点数，默认 15"}},
    {"name": "screen_endday", "label": "尾盘选股（14:30）", "method": "GET", "path": "/api/screening/endday",
     "description": "尾盘 14:30 全市场选股：涨幅2~5% + 量比>1.5 + 换手3~15% + 4~15元 + 排除科创/创业/ST/银行/证券/保险",
     "arguments": {"top_n": "整数，默认 5", "price_min": "浮点数，默认 4", "price_max": "浮点数，默认 15"}},
    {"name": "market_review", "label": "大盘复盘", "method": "GET", "path": "/api/market/review",
     "description": "取最新或指定交易日的大盘复盘（盘面信号、宽度、主线）",
     "arguments": {"date": "可选，YYYY-MM-DD"}},
    {"name": "market_review_generate", "label": "本地生成大盘复盘", "method": "POST", "path": "/api/market/review/generate",
     "description": "从通达信主要指数日线本地自算大盘复盘（6大指数/市场温度/风格轮动/仓位建议），不依赖 Daily Stock Analysis 外部工具",
     "arguments": {}},
    {"name": "stock_news", "label": "个股利好报告", "method": "GET", "path": "/api/stock-news",
     "description": "取最新或指定交易日的个股利好细化报告",
     "arguments": {"date": "可选，YYYY-MM-DD"}},
    {"name": "stock_profile", "label": "个股档案", "method": "GET", "path": "/api/stock-profile/{code}",
     "description": "建立或读取单只个股档案（行情/估值/财务/技术/利好）",
     "arguments": {"code": "6 位股票代码", "cached": "可选布尔值，默认 false 实时建档"}},
    {"name": "stock_profile_history", "label": "个股历史档案", "method": "GET",
     "path": "/api/stock-profile/{code}/history",
     "description": "读取迁移自 qilong-next 的历史资金画像、股性快照与涨停事件",
     "arguments": {"code": "6 位股票代码"}},
    {"name": "stock_analysis", "label": "个股综合分析报告", "method": "GET", "path": "/api/stock-analysis/{code}",
     "description": "生成个股综合分析报告：技术面(MA/MACD/RSI/乖离率) + 量价 + 估值财务 + 风险排查 + 操作建议 + 一句话总结（拿不到的数据显式标注不可用，不编造）",
     "arguments": {"code": "6 位股票代码"}},
    {"name": "build_stock_profiles", "label": "批量建档", "method": "POST", "path": "/api/stock-profiles/build",
     "description": "按档案建立范围批量建档：codes 传代码清单，或 fetch=true 从选股器按 4~15元/流通市值<250亿/剔除ST与低价值板块 取候选",
     "arguments": {"codes": "6 位代码列表", "limit": "本次建档数量上限", "fetch": "布尔值，true 时按范围自动取候选"}},
    {"name": "daily_picks", "label": "每日选股", "method": "GET", "path": "/api/daily-picks",
     "description": "读取每日选股归档（大盘情绪 + 8 条件技术形态）",
     "arguments": {"date": "可选，YYYY-MM-DD；不传返回最新一日"}},
    {"name": "watchlist", "label": "关注池跟踪", "method": "GET", "path": "/api/watchlist",
     "description": "读取 CSV 导入的关注池清单、快照列表与最新跟踪快照（板块聚合/异动/利好命中）",
     "arguments": {"date": "可选，YYYY-MM-DD；指定时返回该日跟踪快照"}},
    {"name": "auction_picks", "label": "竞价双方案选股", "method": "GET", "path": "/api/auction-picks",
     "description": "读取集合竞价 A 强势动量 / B 温和高开性价比 两套方案的 Top 名单、因子打分与板块共振；候选池默认昨日首板",
     "arguments": {"date": "可选，YYYY-MM-DD；不传返回当日", "universe": "可选，first_board(默认) 或 watchlist(27 只对照)"}},
    {"name": "first_board_pool", "label": "昨日首板池", "method": "GET", "path": "/api/first-board-pool",
     "description": "读取上一交易日涨停股中连续涨停天数=1 的首板池，以及被剔除的连板股与判定依据",
     "arguments": {}},
    {"name": "auction_track", "label": "竞价方案全天跟踪", "method": "GET", "path": "/api/auction-picks/track",
     "description": "读取全天逐时点采样摘要：两方案自开盘价等权收益、胜率、超额、回撤与优劣结论",
     "arguments": {"date": "可选，YYYY-MM-DD；不传返回当日"}},
    {"name": "gain4_pick", "label": "次日4%候选选股（妙想互查终审）", "method": "GET", "path": "/api/gain4-pick",
     "description": "追当日涨停强势股（涨停判定区分板块10/20/30/5% + 剔除一字板 + 换手>=2% + 流通市值<80亿 + 剔除ST），按封板质量(low/close)分层优先排序；推荐出口默认经东方财富妙想互查终审，行情/公告/新闻/本地利空无阻断问题才放行，附放行与拦截证据；严格可买进池排序top10次日>=4%胜率34.70%、可买进封死46.74%（非保证）",
     "arguments": {"as_of": "可选，交易日 YYYYMMDD，默认最新", "top_n": "整数，默认 10",
                   "with_gate": "布尔，默认 true（推荐出口强制互查；false 仅供研究对照）"}},
    {"name": "strategy_catalog", "label": "选股策略目录", "method": "GET", "path": "/api/strategy-catalog",
     "description": "读取 9 大类选股策略目录（拐点抄底/顺势中继/强势突破/基本面初选/三剑客/长波突进/基本面优选/量价异动/资金异动）及其子策略与系统模块映射",
     "arguments": {"category": "可选，大类 id 或名称，不传返回全部"}},
    {"name": "hot_mainline", "label": "热点主线看板数据", "method": "GET", "path": "/api/hot-mainline",
     "description": "接入根目录 热点主线.html 的四路上游（选股宝涨停池/东财 push2ex 涨停池/东财概念+行业板块行情/东财题材热度）与 100 分主线评分体系，产出主线板块、题材热度榜与个股题材归因；只读参照，不改 gain4_pick 与 14:30 核心门槛；看板入口 /hot-mainline",
     "arguments": {"as_of": "可选，交易日 YYYYMMDD 或 YYYY-MM-DD，不传返回最新"}},
    {"name": "active_pool", "label": "短线活股基础池", "method": "GET", "path": "/api/active-pool",
     "description": "近 30 自然日涨停/炸板活股与逐只个股档案（首次入池、涨停/炸板日期、涨停原因代理、主力资金、板块），固定剔除创业板/科创板/北交所/ST/银行证券/风险股；每日尾盘选股唯一候选范围，池外不选股；不改 gain4_pick 与 14:30 核心打分门槛",
     "arguments": {"as_of": "可选，YYYYMMDD 或 YYYY-MM-DD，不传返回当前池；code 可选，传则返回单只个股档案"}},
    {"name": "mainline_intel", "label": "短线主线情报验证", "method": "GET", "path": "/api/mainline-intel",
     "description": "只读情报层：板块资金持续/脉冲/逆势/回流判定 × 公开催化交叉核验、主线分级、避雷清单与收盘档案校验；仅作复盘与人工观察池，不自动送入 gain4_pick 主选股、不改出票排序",
     "arguments": {"as_of": "可选，交易日 YYYYMMDD，不传返回最新"}},
    {"name": "cold_pool", "label": "冷门低价股池档案", "method": "GET", "path": "/api/cold-pool",
     "description": "只读研究层：4-15元银行/证券/保险/多元金融冷门池逐日个股档案（行情/估值/技术/资金/利空/缺失字段）、T+1验证与一个月积累台账；不干预 gain4_pick 主选股与冷门排除规则",
     "arguments": {"as_of": "可选，交易日 YYYYMMDD，不传返回最新档案与累计台账"}},
    {"name": "mx_final_gate", "label": "妙想互查终审留痕", "method": "GET", "path": "/api/gain4-pick/final-gate",
     "description": "只读终审层：读取推荐前妙想互查的放行清单、拦截清单与逐条证据来源（行情身份核对、公告/新闻风险词、本地利空库）；妙想不可用一律 fail-closed，不改 gain4_pick 打分与排序",
     "arguments": {"as_of": "可选，交易日 YYYYMMDD，不传返回最新"}},
]


class ToolCallRequest(BaseModel):
    name: str = Field(..., description="工具目录中的工具名")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="工具入参")


@app.get("/api/tools/catalog")
def tools_catalog() -> Dict[str, Any]:
    """返回选股系统工具目录（工具发现入口）"""
    return {"discovery": "catalog", "version": 1,
            "count": len(TOOL_CATALOG), "tools": TOOL_CATALOG}


@app.post("/api/tools/call")
def tools_call(req: ToolCallRequest) -> Dict[str, Any]:
    """按工具名分发到既有选股/复盘/利好逻辑，统一参数校验与错误出口"""
    args = req.arguments or {}
    try:
        if req.name == "screen_stocks":
            keys = set(ScreeningRequest.model_fields)
            return screening(ScreeningRequest(**{k: v for k, v in args.items() if k in keys}))
        if req.name == "screen_smart":
            return screening_smart(**{k: v for k, v in args.items()
                                      if k in ("top_n", "price_min", "price_max")})
        if req.name == "screen_tech":
            return screening_tech(**{k: v for k, v in args.items()
                                     if k in ("top_n", "price_min", "price_max")})
        if req.name == "screen_endday":
            return screening_endday(**{k: v for k, v in args.items()
                                       if k in ("top_n", "price_min", "price_max")})
        if req.name == "market_review":
            return get_market_review(date=args.get("date"))
        if req.name == "market_review_generate":
            return generate_market_review()
        if req.name == "stock_news":
            return get_stock_news(date=args.get("date"))
        if req.name == "stock_profile":
            code = str(args.get("code") or "").strip()
            if not code:
                raise HTTPException(400, "缺少参数 code")
            cached = args.get("cached", False)
            if isinstance(cached, str):
                cached = cached.strip().lower() in ("1", "true", "yes", "on")
            return get_stock_profile(code, cached=bool(cached))
        if req.name == "stock_profile_history":
            code = str(args.get("code") or "").strip()
            if not code:
                raise HTTPException(400, "缺少参数 code")
            return get_stock_profile_history(code)
        if req.name == "stock_analysis":
            code = str(args.get("code") or "").strip()
            if not code:
                raise HTTPException(400, "缺少参数 code")
            return get_stock_analysis(code)
        if req.name == "build_stock_profiles":
            return build_stock_profiles_batch(ProfileBuildRequest(
                **{k: v for k, v in args.items() if k in ("codes", "limit", "fetch")}))
        if req.name == "watchlist":
            date = args.get("date")
            return get_watchlist_snapshot_by_date(str(date)) if date else get_watchlist()
        if req.name == "daily_picks":
            return get_daily_picks_by_date(str(args["date"])) if args.get("date") else get_daily_picks_archive()
        if req.name == "auction_picks":
            return get_auction_picks(args.get("date"), args.get("universe", "first_board"))
        if req.name == "first_board_pool":
            return get_first_board_pool()
        if req.name == "auction_track":
            return get_auction_track(args.get("date"))
        if req.name == "gain4_pick":
            top_n = args.get("top_n", 10)
            return get_gain4_pick(as_of=args.get("as_of"),
                                  top_n=int(top_n) if str(top_n).isdigit() else 10,
                                  with_gate=bool(args.get("with_gate", True)))
        if req.name == "strategy_catalog":
            return strategy_catalog(category=args.get("category"))
        if req.name == "hot_mainline":
            return get_hot_mainline(as_of=args.get("as_of"))
        if req.name == "active_pool":
            return get_active_pool(as_of=args.get("as_of"), code=args.get("code"))
        if req.name == "mainline_intel":
            return get_mainline_intel(as_of=args.get("as_of"))
        if req.name == "cold_pool":
            return get_cold_pool(as_of=args.get("as_of"))
        if req.name == "mx_final_gate":
            return get_gain4_final_gate(as_of=args.get("as_of"))
    except HTTPException:
        raise
    except ValidationError as e:
        raise HTTPException(400, f"工具 {req.name} 参数不合法：{e}") from e
    except Exception as e:
        raise HTTPException(502, f"工具 {req.name} 调用失败：{e}") from e
    raise HTTPException(404, f"未知工具：{req.name}")


# ---------------------------------------------------------------- 前端 UI 静态托管
# 前端构建产物在 src/frontend/dist，由后端单端口托管，双击根目录 start_ui.bat 即可打开面板。
_FRONTEND_DIST = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend", "dist"))
if os.path.isdir(_FRONTEND_DIST):
    _assets_dir = os.path.join(_FRONTEND_DIST, "assets")
    if os.path.isdir(_assets_dir):
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_frontend(full_path: str):
        # 未注册的 /api/* 路径返回 404，避免前端误把 HTML 当成接口 JSON
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        if full_path:
            candidate = os.path.abspath(os.path.join(_FRONTEND_DIST, full_path))
            if (os.path.commonpath([_FRONTEND_DIST, candidate]) == _FRONTEND_DIST
                    and os.path.isfile(candidate)):
                return FileResponse(candidate)
        index = os.path.join(_FRONTEND_DIST, "index.html")
        if os.path.isfile(index):
            return FileResponse(index)
        raise HTTPException(status_code=404, detail="Frontend not built")
