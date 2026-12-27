"""通达信本地日线 HTTP 适配服务（127.0.0.1:8777）

为 TSP 自定义数据源 tdx.yaml 提供上游接口：
- POST /daily ：body {"symbols": ["000001.SZ", ...], "start_time": "YYYY-MM-DD", "end_time": "YYYY-MM-DD"}
                响应 {"data": [{"symbol", "date", "open", "high", "low", "close", "volume", "amount"}, ...]}
- POST /minute：本地无对应分钟分区，返回 {"data": []}
- GET  /health：服务与分区状态

数据来自 G:/TSP/data/kline_daily/date=YYYY-MM-DD/part.parquet（未复权、手/元），
按日期分区懒加载并缓存，不修改任何原始数据。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
PORT = 8777
DATA_DIR = Path(r"G:/TSP/data/kline_daily")
FIELDS = ("symbol", "date", "open", "high", "low", "close", "volume", "amount")
_PARTITION_RE = re.compile(r"^date=(\d{4}-\d{2}-\d{2})$")
MAX_BODY = 1_000_000   # 请求体上限，防止超大 body 耗尽内存
MAX_ROWS = 300_000     # 单次查询返回行数上限，防止空查询拖回全库

_cache: Dict[str, pd.DataFrame] = {}
_partitions: Dict[str, Path] = {}
_lock = threading.Lock()


def scan_partitions() -> Dict[str, Path]:
    result: Dict[str, Path] = {}
    if DATA_DIR.is_dir():
        for item in DATA_DIR.iterdir():
            m = _PARTITION_RE.match(item.name)
            parquet = item / "part.parquet"
            if m and parquet.is_file():
                result[m.group(1)] = parquet
    return result


def load_partition(date: str) -> pd.DataFrame:
    if date not in _cache:
        path = _partitions.get(date)
        if path is None:
            _cache[date] = pd.DataFrame(columns=list(FIELDS))
        else:
            df = pd.read_parquet(path)
            _cache[date] = df[[c for c in FIELDS if c in df.columns]]
    return _cache[date]


def normalize_symbol(raw: str) -> str:
    s = str(raw).strip().upper()
    if "." in s:
        code, suffix = s.split(".", 1)
        return f"{code}.{suffix}"
    if s.startswith(("SH", "SZ", "BJ")):
        return f"{s[2:]}.{s[:2]}"
    suffix = "SH" if s.startswith("6") else ("BJ" if s.startswith(("4", "8")) else "SZ")
    return f"{s}.{suffix}"


def parse_date(raw: Any) -> Optional[str]:
    if raw is None or raw == "":
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        if len(s) == 8:
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        if len(s) >= 13:
            return datetime.fromtimestamp(int(s) / 1000).strftime("%Y-%m-%d")
        return None
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def extract_symbols(body: Dict[str, Any]) -> List[str]:
    raw = body.get("symbols") or body.get("symbol") or []
    if isinstance(raw, str):
        items = [x for x in re.split(r"[,\s]+", raw) if x]
    elif isinstance(raw, list):
        items = [str(x) for x in raw if x is not None]
    else:
        items = []
    return [normalize_symbol(x) for x in items]


def query_daily(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    global _partitions
    with _lock:
        _partitions = scan_partitions()
        symbols = set(extract_symbols(body))
        start = parse_date(body.get("start_time") or body.get("start"))
        end = parse_date(body.get("end_time") or body.get("end"))
        dates = [d for d in sorted(_partitions) if (start is None or d >= start) and (end is None or d <= end)]
        rows: List[Dict[str, Any]] = []
        for d in dates:
            df = load_partition(d)
            if df.empty:
                continue
            if symbols:
                df = df[df["symbol"].isin(symbols)]
            for rec in df.to_dict("records"):
                out = {"symbol": rec.get("symbol"), "date": str(rec.get("date"))}
                for field in ("open", "high", "low", "close", "volume", "amount"):
                    val = rec.get(field)
                    out[field] = None if pd.isna(val) else (int(val) if field == "volume" else float(val))
                rows.append(out)
                if len(rows) > MAX_ROWS:
                    raise ValueError(f"查询结果超过 {MAX_ROWS} 行，请缩小日期范围或指定 symbols")
        return rows


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.split("?")[0] in ("/health", "/"):
            with _lock:
                n = len(_partitions)
            self._send(200, {"ok": True, "partitions": n})
        else:
            self._send(404, {"detail": "Not Found"})

    def do_POST(self) -> None:
        path = self.path.split("?")[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(400, {"detail": "invalid Content-Length"})
            return
        if length < 0 or length > MAX_BODY:
            self._send(413, {"detail": "request body too large"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"detail": "invalid JSON body"})
            return
        if path == "/daily":
            try:
                rows = query_daily(body)
                self._send(200, {"data": rows})
            except ValueError as exc:
                self._send(400, {"detail": str(exc)})
            except Exception:
                logger.exception("daily query failed")
                self._send(500, {"detail": "daily query failed"})
        elif path == "/minute":
            self._send(200, {"data": []})
        else:
            self._send(404, {"detail": "Not Found"})


def main() -> None:
    global _partitions
    _partitions = scan_partitions()
    print(f"tdx_local_http listening on {HOST}:{PORT}, partitions={len(_partitions)}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
