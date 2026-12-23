"""
HTTP 接口（FastAPI）。启动：uvicorn src.services.api:app --port 8000

POST /api/dsl/parse     解析表达式（可选提供变量列表做校验）
POST /api/backtest      滚动回测
POST /api/scoring       股票池评分
POST /api/screening     选股（自然语言条件 / 板块成分股评分）
GET  /api/plugins       列出可用插件
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.backtest.rolling import RollingBacktestEngine, RollingBacktestParams
from src.core.dsl_parser import DSLContext, parse_dsl
from src.core.event_bus import EventType
from src.core.plugin_manager import discover_plugins
from src.data.tdx_client import TDXClient
from src.scoring.engine import ScoringEngine
from src.services.signalMonitorService import SignalMonitorService

app = FastAPI(title="QLONG-XZH API", version="0.2.0")
_signal_hub = SignalMonitorService()
_tdx_client: Optional[TDXClient] = None


def _get_tdx_client() -> TDXClient:
    global _tdx_client
    if _tdx_client is None:
        _tdx_client = TDXClient()
    return _tdx_client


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


class ScoringRow(BaseModel):
    date: str
    stock: str
    close: float
    volume: Optional[float] = None
    market_cap: Optional[float] = None
    shares: Optional[float] = None


class ScoringRequest(BaseModel):
    rows: List[ScoringRow]
    universe: List[str]
    as_of: str


class ScreeningRequest(BaseModel):
    query: str = Field("主力净流入", description="自然语言选股条件，如 '涨停'、'主力净流入'、'MACD金叉'")
    scope: str = Field("market", description="market=条件选股，board=板块成分股评分")
    board: Optional[str] = Field(None, description="scope=board 时的板块名称或代码，如 '白酒' 或 880766")
    page_size: int = Field(20, description="返回条数（market 模式）")


@app.get("/api/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}


@app.get("/api/plugins")
def plugins() -> List[Dict[str, str]]:
    return [{"name": p.name, "version": p.version, "class": type(p).__name__} for p in discover_plugins().get_all_plugins()]


@app.get("/api/signals")
def signals(limit: int = 20) -> Dict[str, Any]:
    """最近收到的信号（通过 start_signal_hub() 启动后开始记录）"""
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
        engine.run(data, signals, req.initial_capital, req.transaction_cost)
        summary = engine.aggregate_results()
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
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
            name_map = {c["code"]: c["name"] for c in ds.get_board_constituents(req.board)}
            r = score_board(req.board)
            results = []
            for s in r.ranked():
                cap = s.factor_scores.get("market_cap")
                results.append({
                    "code": s.universe_id,
                    "name": name_map.get(s.universe_id, s.universe_id),
                    "price": None, "change": None, "sector": None, "market": None,
                    "score": s.score, "percentile": s.percentile,
                    "market_cap": cap,
                })
            return {"total": len(results), "results": results, "as_of": r.as_of.isoformat()}
        results = _get_tdx_client().screen_stocks(req.query, req.page_size)
        for r in results:
            r.update({"score": None, "percentile": None, "market_cap": None})
        return {"total": len(results), "results": results}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"选股失败：{e}") from e
