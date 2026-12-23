"""
HTTP 接口（FastAPI）。启动：uvicorn src.services.api:app --port 8000

POST /api/dsl/parse     解析表达式（可选提供变量列表做校验）
POST /api/backtest      滚动回测
POST /api/scoring       股票池评分
POST /api/screening     选股（自然语言条件 / 板块成分股评分）
GET  /api/plugins       列出可用插件
GET/POST/DELETE /api/portfolio  持仓（本地存储 + 实时行情）
GET/POST/DELETE /api/alerts     提醒（价格突破/跌破）
"""
import json
import os
import re
import uuid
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
from src.services.store import JsonStore

app = FastAPI(title="QLONG-XZH API", version="0.2.0")
_signal_hub = SignalMonitorService()
_tdx_client: Optional[TDXClient] = None
_portfolio_store = JsonStore("var/portfolio.json")
_alerts_store = JsonStore("var/alerts.json")


def _get_tdx_client() -> TDXClient:
    global _tdx_client
    if _tdx_client is None:
        _tdx_client = TDXClient()
    return _tdx_client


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
        q = _get_tdx_client().quotes(code, setcode=_setcode_for(code))
        close = q.get("HQInfo", {}).get("Close")
        return float(close) if close else None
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


class BacktestRunRequest(BaseModel):
    scope: str = Field("board", description="board=板块成分股回测，codes=指定代码列表回测")
    board: Optional[str] = Field(None, description="scope=board 时的板块名称或代码")
    codes: Optional[List[str]] = Field(None, description="scope=codes 时的股票代码列表")
    signal_window: int = Field(20, description="均线窗口（信号：收盘价 > N 日均线则持有）")
    rolling_window: int = Field(60, description="样本内窗口（交易日）")
    sample_out_sizes: List[int] = Field([60], description="样本外长度（可多个）")
    initial_capital: float = 100_000.0
    transaction_cost: float = 0.001
    want_num: int = Field(250, description="每只股票拉取的历史 K 线数量")


class DecisionsRequest(BaseModel):
    board: Optional[str] = Field(None, description="板块名称或代码（与 codes 二选一）")
    codes: Optional[List[str]] = Field(None, description="股票代码列表（与 board 二选一）")
    top_n: int = Field(50, description="最多返回的信号数量（按分数降序）")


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
            cons = TDXPoolDataSource().get_board_constituents(req.board)
            name_map = {c["code"]: c["name"] for c in cons}
            pool_results = backtest_board(
                req.board, signal_fn=signal_fn, rolling_window=req.rolling_window,
                sample_out_sizes=req.sample_out_sizes, initial_capital=req.initial_capital,
                transaction_cost=req.transaction_cost, want_num=req.want_num)
        else:
            if not req.codes:
                raise HTTPException(400, "scope=codes 时需要提供 codes")
            name_map = {c: c for c in req.codes}
            pool_results = backtest_pool(
                req.codes, signal_fn=signal_fn, rolling_window=req.rolling_window,
                sample_out_sizes=req.sample_out_sizes, initial_capital=req.initial_capital,
                transaction_cost=req.transaction_cost, want_num=req.want_num)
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


@app.post("/api/signals/decisions")
def decisions(req: DecisionsRequest) -> Dict[str, Any]:
    """决策信号：对板块/代码池评分，按分数分类为买入/持有/卖出"""
    from src.data.pool import TDXPoolDataSource, score_pool
    try:
        if req.board:
            ds = TDXPoolDataSource()
            cons = ds.get_board_constituents(req.board)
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
    """数据驱动的智能问答：识别消息中的股票代码，返回真实行情摘要"""
    codes = re.findall(r"\b(\d{6})\b", req.message)
    if not codes:
        return {"reply": "我可以帮你查个股行情。请发送股票代码（如 600519 贵州茅台），"
                         "我会返回最新价、估值和近期走势。"}
    lines = []
    for code in codes[:5]:
        try:
            q = _get_tdx_client().quotes(code, setcode=_setcode_for(code))
            name = q.get("BaseInfo", {}).get("Name") or code
            close = q.get("HQInfo", {}).get("Close")
            ext = q.get("ExtInfo", {})
            pe = ext.get("SYL")
            zsz = ext.get("ZSZ")
            trend = None
            try:
                k = _get_tdx_client().kline(code, setcode=_setcode_for(code), period="4", want_num=21)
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
    return {"reply": "\n".join(lines)}


@app.get("/api/settings")
def get_settings() -> Dict[str, Any]:
    return _load_settings()


@app.post("/api/settings")
def update_settings(req: SettingsUpdate) -> Dict[str, Any]:
    s = _load_settings()
    for field in ("stock_list", "screening_enabled", "email_notify",
                  "tushare_token", "tickflow_key", "mx_apikey"):
        value = getattr(req, field)
        if value is not None:
            s[field] = value
    _save_settings(s)
    return s
