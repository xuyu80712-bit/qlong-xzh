"""通达信数据服务客户端

通过通达信 MCP 服务（https://txmcp.tdx.com.cn:3001/traemcp）获取行情与数据。
认证：直接把 API Key 作为 Bearer 令牌（TDX 的 API Key 即访问令牌）。

API Key 配置在项目根目录 .env 的 TDX_API_KEY（已 gitignore）。
"""
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd

logger = logging.getLogger(__name__)

TDX_ENDPOINT = "https://txmcp.tdx.com.cn:3001/traemcp"
DEFAULT_TIMEOUT = 60.0


def _load_env(path=None) -> None:
    if path is None:
        path = str(__import__("pathlib").Path(__file__).resolve().parents[2] / ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


def _extract_json_object(text: str) -> Optional[dict]:
    """从工具的文本返回里取出第一个完整的 JSON 对象"""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _parse_sse(text: str) -> List[dict]:
    out = []
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                out.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                pass
    return out


def _to_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dynamic_value(row: Dict[str, Any], prefix: str) -> Optional[float]:
    """提取动态列名（如「换手率(%)<br>2026.12.24」）对应的数值"""
    for key, value in row.items():
        if str(key).startswith(prefix) and value not in (None, ""):
            return _to_float(value)
    return None


def _net_inflow(row: Dict[str, Any]) -> Optional[float]:
    """提取动态列名如「主力净额<br>2026.12.24」对应的净流入金额（元）"""
    return _dynamic_value(row, "主力净额")


_BOARD_RE = re.compile(r"【(\d+)】([^\n]*)\n\s*类型:\s*板块代码\s*\|\s*setcode:\s*(\d+)")


def _should_fallback_screening(exc: BaseException) -> bool:
    """选股通道是否属于可降级的配额 / 连接故障（与 pool.py 口径一致）。"""
    from src.data.degrade import is_quota_error
    return is_quota_error(exc)


def _parse_boards(text: str) -> List[Dict[str, str]]:
    """从 tdx_lookup_stock 的文本结果里提取板块代码"""
    return [{"code": m.group(1), "name": m.group(2).strip(), "setcode": m.group(3)}
            for m in _BOARD_RE.finditer(text)]


class TDXClient:
    """极简 MCP-over-SSE 客户端：initialize → tools/call"""

    def __init__(self, api_key: Optional[str] = None, endpoint: str = TDX_ENDPOINT,
                 timeout: float = DEFAULT_TIMEOUT, verify_ssl: bool = True):
        _load_env()
        self.api_key = api_key or os.environ.get("TDX_API_KEY")
        self.endpoint = endpoint
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self._session: Optional[str] = None
        self._connected = False

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> Dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + (self.api_key or ""),
        }
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

    def _post(self, method: str, params: Optional[dict] = None, mid: int = 1) -> List[dict]:
        body = {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}
        resp = httpx.post(self.endpoint, json=body, headers=self._headers(),
                          timeout=self.timeout, verify=self.verify_ssl)
        resp.raise_for_status()
        sid = resp.headers.get("Mcp-Session-Id")
        if sid and not self._session:
            self._session = sid
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            return _parse_sse(resp.text)
        try:
            return [resp.json()]
        except json.JSONDecodeError:
            return [{"raw": resp.text}]

    def connect(self) -> None:
        if not self.configured:
            raise ValueError("未配置 TDX_API_KEY")
        data = self._post("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "qlong", "version": "0.1"}})
        if not data or "error" in data[0]:
            raise RuntimeError(f"初始化失败: {data[0].get('error') if data else '空响应'}")
        self._post("notifications/initialized", {})
        self._connected = True

    def call(self, tool: str, arguments: dict) -> Any:
        """调用工具，返回结果里 content 的 text（或整个 result）"""
        if not self._connected:
            self.connect()
        data = self._post("tools/call", {"name": tool, "arguments": arguments}, mid=2)
        if not data:
            raise RuntimeError(f"工具 {tool} 返回空响应")
        first = data[0]
        if "error" in first:
            raise RuntimeError(f"工具 {tool} 调用失败: {first['error']}")
        content = first.get("result", {}).get("content", [])
        texts = [c.get("text", "") for c in content if c.get("type") == "text"]
        joined = "\n".join(texts)
        if re.match(r"MCP error\s+-\d+", joined.strip()):
            raise RuntimeError(f"工具 {tool} 调用失败: {joined.strip()}")
        parsed = _extract_json_object(joined)
        return parsed if parsed is not None else joined

    # ---------------------------------------------------------- 常用查询
    def kline(self, code: str, setcode: str = "1", period: str = "4",
              want_num: int = 250, adjust: str = "1") -> pd.DataFrame:
        """历史 K 线 → DataFrame（DatetimeIndex，列 open/high/low/close/volume/amount）"""
        data = self.call("tdx_kline", {
            "code": code, "setcode": setcode, "period": period,
            "wantNum": str(want_num), "tqFlag": adjust})
        if not isinstance(data, dict) or not data.get("Rows"):
            raise ValueError(f"没有取到 {code} 的 K 线数据")
        rows = data["Rows"]
        df = pd.DataFrame([{
            "date": pd.Timestamp(str(r["Data"])),
            "open": float(r["Open"]), "high": float(r["High"]),
            "low": float(r["Low"]), "close": float(r["Close"]),
            "volume": float(r.get("Volume", 0)), "amount": float(r.get("Amount", 0)),
        } for r in rows])
        return df.set_index("date").sort_index()

    def minute(self, code: str, setcode: str = "1", want_num: int = 240) -> pd.DataFrame:
        """盘中 1 分钟线（服务端实时分钟数据，已实测含当日数据）→ DataFrame。

        - period=7 = 1 分钟线；Second 为距零点秒数（34260=09:31:00）。
        - 索引为完整时间戳（保留分钟分辨率），列 open/high/low/close/volume/amount。
        - 尾盘场景：df.loc[df.index[-1] - pd.Timedelta(minutes=30):] 取最后 30 分钟。
        """
        data = self.call("tdx_kline", {
            "code": code, "setcode": setcode, "period": "7",
            "wantNum": str(want_num), "tqFlag": "1"})
        if not isinstance(data, dict) or not data.get("Rows"):
            raise ValueError(f"没有取到 {code} 的 1 分钟数据")
        recs = []
        for r in data["Rows"]:
            d = str(r["Data"])  # YYYYMMDD
            sec = int(float(r.get("Second") or 0))
            ts = pd.Timestamp(f"{d[:4]}-{d[4:6]}-{d[6:8]}") + pd.Timedelta(seconds=sec)
            recs.append({
                "dt": ts,
                "open": float(r["Open"]), "high": float(r["High"]),
                "low": float(r["Low"]), "close": float(r["Close"]),
                "volume": float(r.get("Volume", 0)), "amount": float(r.get("Amount", 0)),
            })
        df = pd.DataFrame(recs).set_index("dt").sort_index()
        return df[~df.index.duplicated(keep="last")]

    def quotes(self, code: str, setcode: Optional[str] = None) -> dict:
        if setcode is None:
            setcode = "1" if code.startswith("6") else ("2" if code.startswith(("4", "8", "9")) else "0")
        """实时行情快照（含十档盘口 BspInfo、财务 CwInfo）"""
        data = self.call("tdx_quotes", {"code": code, "setcode": setcode,
                                        "hasCwInfo": "1", "bspNum": "10"})
        if not isinstance(data, dict):
            raise ValueError(f"没有取到 {code} 的行情数据")
        return data

    def f10(self, entry: str, code: str, **kwargs) -> dict:
        """F10 深度资料（tdx_api_data）"""
        return self.call("tdx_api_data", {"entry": entry, "code": code, **kwargs})

    # 主力资金流向（F10 深度资料，fixedTag=zjlx）
    FUNDS_ENTRY = "TdxSharePCCW.tdxf10_gg_jyds"

    def capital_flow(self, code: str) -> Dict[str, Optional[float]]:
        """主力资金流向（tdxf10_gg_jyds / fixedTag=zjlx）→ {net_inflow, ...}，金额单位元。

        取不到或无记录时抛出 ValueError；字段名以实测为准，缺失字段返回 None。
        """
        data = self.call("tdx_api_data", {"entry": self.FUNDS_ENTRY, "fixedTag": "zjlx", "code": code})
        if not isinstance(data, dict):
            raise ValueError(f"没有取到 {code} 的资金流向数据")
        tables = data.get("response", {}).get("transformed", {}).get("tables", [])
        rows = tables[0].get("rows", []) if tables else []
        if not rows:
            raise ValueError(f"{code} 的资金流向无记录")
        r = rows[0]
        return {
            "net_inflow": _to_float(r.get("主力净额金额(元)")),
            "net_inflow_ratio": _to_float(r.get("主力净占比(%)") or r.get("主力净流入占比(%)")),
            "super_large": _to_float(r.get("超大单净额(元)")),
            "large": _to_float(r.get("大单净额(元)")),
            "medium": _to_float(r.get("中单净额(元)")),
            "small": _to_float(r.get("小单净额(元)")),
        }

    # ---------------------------------------------------------- 板块成分股
    BOARD_ENTRY = "TdxSharePCCW.skef10_bk_cpbd_jczl"
    _MARKET_TO_SETCODE = {0: "0", 1: "1", 2: "2"}

    def board_constituents(self, board_code: str, max_constituents: Optional[int] = None) -> List[Dict[str, str]]:
        """板块成分股 → [{code, name, market, setcode}]"""
        data = self.call("tdx_api_data", {"entry": self.BOARD_ENTRY, "branch": "002", "code": board_code})
        if not isinstance(data, dict):
            raise ValueError(f"没有取到板块 {board_code} 的成分股")
        tables = data.get("response", {}).get("transformed", {}).get("tables", [])
        rows = tables[0].get("rows", []) if tables else []
        if not rows:
            raise ValueError(f"板块 {board_code} 没有返回成分股（部分行业板块如 881xxx 通过该接口不直接给成分股，可改用概念板块 880xxx 代码）")
        out = []
        for r in rows:
            market = int(r.get("市场", 0))
            out.append({
                "code": str(r.get("证券代码")),
                "name": str(r.get("证券简称", "")),
                "market": market,
                "setcode": self._MARKET_TO_SETCODE.get(market, "1"),
            })
        return out[:max_constituents] if max_constituents else out

    def lookup_board(self, name: str) -> Dict[str, str]:
        """板块名称 → {code, name, setcode}（未找到时抛出 ValueError）"""
        text = self.call("tdx_lookup_stock", {"query": name, "range": "AG"})
        if not isinstance(text, str):
            raise ValueError(f"查找板块 {name!r} 失败")
        boards = _parse_boards(text)
        if not boards:
            raise ValueError(f"没有找到板块 {name!r}，可尝试直接传板块代码（如 881135）")
        return boards[0]

    def screener_constituents(self, board_name: str, page_size: int = 100,
                              max_constituents: Optional[int] = None) -> List[Dict[str, str]]:
        """按板块名称用选股接口取成分股（行业板块 881xxx 用此方式，board_detail 取不到）→ [{code, name, market, setcode}]

        自动翻页直到取完（或达到 max_constituents 上限）。
        """
        out: List[Dict[str, str]] = []
        page = 1
        while page <= 1000:  # 安全上限，避免意外死循环
            data = self.call("tdx_screener", {"message": f"{board_name}板块成分股",
                                              "pageNo": str(page), "pageSize": str(page_size)})
            if not isinstance(data, dict) or not data.get("data"):
                break
            batch = data["data"]
            if not batch:
                break
            total = int(data.get("meta", {}).get("total") or 0)
            for r in batch:
                market = int(r.get("market", 0))
                out.append({
                    "code": str(r.get("sec_code")),
                    "name": str(r.get("sec_name", "")).replace(" ", ""),
                    "market": market,
                    "setcode": self._MARKET_TO_SETCODE.get(market, "1"),
                })
            if total and len(out) >= total:
                break
            if max_constituents and len(out) >= max_constituents:
                break
            page += 1
        if not out:
            raise ValueError(f"板块 {board_name!r} 没有筛选到成分股")
        return out[:max_constituents] if max_constituents else out

    def screen_stocks_page(self, query: str, page_size: int = 20,
                           exclude_cold: bool = True) -> Dict[str, Any]:
        """自然语言选股；通达信配额/通道故障时自动降级到妙想条件选股。"""
        try:
            return self._screen_stocks_page_tdx(query, page_size, exclude_cold)
        except Exception as e:
            if not _should_fallback_screening(e):
                raise
            from src.data.screening_fallback import screen_stocks_mx
            logger.warning("通达信选股失败(%s)，回退东方财富妙想条件选股", e)
            mx = screen_stocks_mx(query, page_size=page_size,
                                   exclude_cold=exclude_cold, degrade_reason=str(e))
            return {"total": mx["total"], "as_of": mx["as_of"],
                    "quote_time": mx["quote_time"], "as_of_source": mx["as_of_source"],
                    "provider": mx["provider"], "degraded": True,
                    "degrade_reason": mx["degrade_reason"],
                    "coverage_note": mx["coverage_note"], "notes": mx["notes"],
                    "results": mx["results"]}

    def _screen_stocks_page_tdx(self, query: str, page_size: int = 20,
                                exclude_cold: bool = True) -> Dict[str, Any]:
        """自然语言选股（tdx_screener）→ {total: 上游命中总数, results: [...]}

        exclude_cold=True 时默认剔除创业板/科创板/北交所/B股/银行/证券/保险/ST，
        先由上游「剔除」语句过滤，再对结果做本地双保险，必要时翻页补足条数。
        """
        from src.data.screening_filter import build_query, filter_rows
        from src.data.standard_models import parse_screener_row

        q = build_query(query, exclude_cold)
        # 上游已按「剔除」语句过滤，本地过滤仅作双保险；无需 3 倍冗余拉大页导致耗时翻倍
        fetch_size = max(min(page_size, 100), 60) if exclude_cold else page_size
        total = 0
        as_of = None
        out: List[Dict[str, Any]] = []
        seen = set()
        for page_no in range(1, 6):
            data = self.call("tdx_screener", {
                "message": q, "pageNo": str(page_no), "pageSize": str(fetch_size)})
            if not isinstance(data, dict) or not data.get("data"):
                break
            if page_no == 1:
                meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                try:
                    total = int(meta.get("total") or len(data["data"]))
                except (TypeError, ValueError):
                    total = len(data["data"])
            batch = []
            for r in data["data"]:
                if not isinstance(r, dict):
                    continue
                code = str(r.get("sec_code", ""))
                if not code or code in seen:
                    continue
                seen.add(code)
                quote = parse_screener_row(r, as_of=as_of)
                as_of = as_of or quote.as_of
                batch.append(quote.to_dict())
            out.extend(filter_rows(batch, exclude_cold))
            if len(out) >= page_size or len(batch) < fetch_size:
                break
        return {"total": total, "as_of": as_of, "provider": "tdx",
                "degraded": False, "degrade_reason": None, "quote_time": None,
                "notes": [], "results": out[:page_size]}

    def screen_stocks_raw(self, query: str, page_size: int = 100,
                          exclude_cold: bool = True) -> Dict[str, Any]:
        """自然语言选股（保留动态指标列）；通达信故障时自动降级到妙想条件选股。"""
        try:
            return self._screen_stocks_raw_tdx(query, page_size, exclude_cold)
        except Exception as e:
            if not _should_fallback_screening(e):
                raise
            from src.data.screening_fallback import screen_stocks_mx
            logger.warning("通达信指标选股失败(%s)，回退东方财富妙想条件选股", e)
            mx = screen_stocks_mx(query, page_size=page_size,
                                   exclude_cold=exclude_cold, degrade_reason=str(e),
                                   include_raw=True)
            return {"total": mx["total"], "as_of": mx["as_of"],
                    "quote_time": mx["quote_time"], "as_of_source": mx["as_of_source"],
                    "provider": mx["provider"], "degraded": True,
                    "degrade_reason": mx["degrade_reason"],
                    "coverage_note": mx["coverage_note"], "notes": mx["notes"],
                    "rows": mx["rows"]}

    def _screen_stocks_raw_tdx(self, query: str, page_size: int = 100,
                               exclude_cold: bool = True) -> Dict[str, Any]:
        """自然语言选股，保留上游动态指标列（换手率/量比/流通市值/成交量/主力净额/形态标签）。

        返回 {total: 上游命中总数, rows: [{code, name, price, change, market, sector,
            net_inflow, turnover, volume_ratio, float_mv, volume, ma_bull, stronger,
            price_volume_tag, raw}]}；上游返回 0 条或纯文本提示时 rows=[]。
        """
        from src.data.screening_filter import build_query, filter_rows
        from src.data.standard_models import parse_screener_row

        q = build_query(query, exclude_cold)
        data = self.call("tdx_screener", {
            "message": q, "pageNo": "1", "pageSize": str(page_size)})
        if not isinstance(data, dict) or not data.get("data"):
            return {"total": 0, "as_of": None, "provider": "tdx", "degraded": False,
                    "degrade_reason": None, "quote_time": None, "notes": [], "rows": []}
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        try:
            total = int(meta.get("total") or len(data["data"]))
        except (TypeError, ValueError):
            total = len(data["data"])
        rows: List[Dict[str, Any]] = []
        as_of = None
        for r in data["data"]:
            if not isinstance(r, dict):
                continue
            quote = parse_screener_row(r)
            as_of = as_of or quote.as_of
            rows.append(quote.to_dict(include_raw=True, raw=r))
        return {"total": total, "as_of": as_of, "provider": "tdx", "degraded": False,
                "degrade_reason": None, "quote_time": None, "notes": [],
                "rows": filter_rows(rows, exclude_cold)}

    def screen_stocks(self, query: str, page_size: int = 20,
                      exclude_cold: bool = True) -> List[Dict[str, Any]]:
        """自然语言选股（tdx_screener）→ [{code, name, price, change, market, sector}]"""
        return self.screen_stocks_page(query, page_size, exclude_cold=exclude_cold)["results"]


def get_client() -> TDXClient:
    return TDXClient()
