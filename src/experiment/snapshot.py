"""15:40 统一数据快照（GOV-006 官方时点）：主系统每日下发，四个选股智能体共享同一时点数据。

复用现有数据层：可交易池来自活股池（active_stock_pool，已剔除 ST/停牌/创业板/科创板/北交所/
银行证券等），行情快照来自本地日线 + 东财批量资金。仅使用收盘后统一时点（15:40 快照口径），禁止盘中数据。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SNAPSHOT_TIME
from .models import MarketSnapshot, SnapshotQuote

ROOT = Path(__file__).resolve().parents[2]
SNAP_DIR = ROOT / "var" / "experiment" / "snapshots"


def build_snapshot(date: str, quotes: List[Dict[str, Any]], source: str = "",
                   snapshot_time: str = SNAPSHOT_TIME,
                   generated_at: Optional[str] = None) -> MarketSnapshot:
    """由行情行列表构造统一快照。quotes 每行需含 code/name，其余字段尽力填充。"""
    rows: List[SnapshotQuote] = []
    for q in quotes:
        if not q.get("code"):
            continue
        rows.append(SnapshotQuote(
            code=str(q["code"]), name=str(q.get("name") or q["code"]),
            close=_num(q.get("close")), prev_close=_num(q.get("prev_close")),
            pct_chg=_num(q.get("pct_chg")), turnover=_num(q.get("turnover")),
            volume_ratio=_num(q.get("volume_ratio")), float_mv=_num(q.get("float_mv")),
            sector=str(q.get("sector") or "")))
    return MarketSnapshot(
        date=date, snapshot_time=snapshot_time, quotes=rows,
        generated_at=generated_at or datetime.now().isoformat(timespec="seconds"),
        source=source)


def snapshot_from_active_pool(as_of: Optional[str] = None) -> MarketSnapshot:
    """复用活股池（可交易池）生成统一快照：池内个股 + 最新价/板块/流通市值。

    这是 DEC-001「统一股票池」的首选来源：活股池已剔除 ST/停牌/创业板/科创板/北交所/银行证券。
    """
    from src.strategy.active_stock_pool import load_pool

    pool = load_pool(as_of)
    date = pool.get("as_of") or (as_of or datetime.now().strftime("%Y-%m-%d"))
    rows: List[Dict[str, Any]] = []
    for p in pool.get("profiles") or []:
        if p.get("status") == "removed":
            continue
        rows.append({
            "code": p["code"], "name": p.get("name") or p["code"],
            "close": p.get("last_price"),
            "float_mv": _mv_from_yi(p.get("float_mv_yi")),
            "sector": p.get("sector") or "",
            "pct_chg": None, "turnover": None, "volume_ratio": None,
        })
    return build_snapshot(date, rows, source="活股池 var/active_stock_pool/active_pool.json")


def snapshot_from_local_kline(date: str) -> MarketSnapshot:
    """从本地日线面板（var/factor_cache/raw/<YYYYMMDD>.parquet）构建统一快照。

    相比活股池，本地日线含完整字段（pct_chg/turnover_rate/circ_mv），四体策略依赖的
    动量/反转/基本面/事件驱动标签都有数据可算。统一股票池 = 全市场剔除 ST/停牌/创业板/
    科创板/北交所/银行证券/风险股（复用 screening_filter 的排除规则 + 价格/流通市值过滤）。
    """
    import pandas as pd

    from src.data.screening_filter import is_excluded

    raw_path = ROOT / "var" / "factor_cache" / "raw" / f"{date.replace('-', '')}.parquet"
    if not raw_path.exists():
        raise FileNotFoundError(f"本地日线快照不存在：{raw_path}")

    df = pd.read_parquet(raw_path)
    basic = _load_basic()
    rows: List[Dict[str, Any]] = []
    for rec in df.itertuples(index=False):
        code = str(rec.ts_code).split(".")[0].zfill(6)
        name = basic.get(code, {}).get("name", code)
        sector = basic.get(code, {}).get("industry", "")
        close = _num(rec.close)
        amount = _num(rec.amount)
        # 停牌：无成交额或无有效收盘价
        if close is None or (amount is not None and amount <= 0):
            continue
        if is_excluded(code, name, sector):
            continue
        rows.append({
            "code": code, "name": name, "sector": sector,
            "close": close, "prev_close": _num(rec.pre_close),
            "pct_chg": _num(rec.pct_chg), "turnover": _num(rec.turnover_rate),
            "volume_ratio": None, "float_mv": _num(rec.circ_mv),
        })
    return build_snapshot(date, rows, source=f"本地日线 {raw_path.name}")


def _load_basic() -> Dict[str, Dict[str, str]]:
    """代码 → {name, industry}，来自本地 stock_basic.parquet。"""
    import pandas as pd

    path = ROOT / "var" / "factor_cache" / "stock_basic.parquet"
    out: Dict[str, Dict[str, str]] = {}
    if not path.exists():
        return out
    try:
        df = pd.read_parquet(path, columns=["ts_code", "name", "industry"])
        for rec in df.itertuples(index=False):
            code = str(rec.ts_code).split(".")[0].zfill(6)
            out[code] = {"name": str(rec.name or ""), "industry": str(rec.industry or "")}
    except Exception:
        return out
    return out


def save_snapshot(snap: MarketSnapshot, base_dir: Optional[str] = None) -> Path:
    """落盘快照（带哈希），供四体只读引用。"""
    d = Path(base_dir) if base_dir else SNAP_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{snap.date}.json"
    path.write_text(json.dumps({
        "date": snap.date, "snapshot_time": snap.snapshot_time,
        "generated_at": snap.generated_at, "source": snap.source,
        "hash": snap.hash,
        "quotes": [q.__dict__ for q in snap.quotes],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_snapshot(date: str, base_dir: Optional[str] = None) -> Optional[MarketSnapshot]:
    """读取已落盘的快照（复盘/四体只读）。"""
    d = Path(base_dir) if base_dir else SNAP_DIR
    path = d / f"{date}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return MarketSnapshot(
        date=data["date"], snapshot_time=data.get("snapshot_time", SNAPSHOT_TIME),
        quotes=[SnapshotQuote(**q) for q in data.get("quotes", [])],
        generated_at=data.get("generated_at", ""), source=data.get("source", ""))


def _num(v: Any) -> Optional[float]:
    try:
        return float(v) if v not in (None, "", "-") else None
    except (TypeError, ValueError):
        return None


def _mv_from_yi(v: Any) -> Optional[float]:
    """活股池的 float_mv_yi 单位为亿元，转元。"""
    n = _num(v)
    return n * 1e8 if n is not None else None
