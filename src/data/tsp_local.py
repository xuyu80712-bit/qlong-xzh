"""TSP 本地数据源

读取 TSP（G:/TSP/data）积累的本地 Parquet 数据：
- kline_daily/  ：日线，按 date=YYYY-MM-DD 分区（每分区 part.parquet，含全市场）
- instruments/  ：股票元数据（代码/名称/股本等）
- financials/   ：财报（balance_sheet / income / cash_flow / metrics / shares）
- adj_factor/   ：复权因子

相比 TDX MCP 云服务，本地数据更快、且无需网络。
"""
from pathlib import Path
from typing import List, Optional

import os

import pandas as pd

_KLINE_DIR = "kline_daily"
_INSTRUMENTS = "instruments/instruments.parquet"
_ADJ_FACTOR = "adj_factor/all.parquet"


def _symbol_suffix(code: str) -> str:
    if code.startswith("6"):
        return "SH"
    if code.startswith(("0", "3")):
        return "SZ"
    if code.startswith(("4", "8")):
        return "BJ"
    return "SH"


class TSPLocalDataSource:
    def __init__(self, base_path: Optional[str] = None):
        self.base = Path(base_path or os.getenv("TSP_DATA_DIR", r"G:/TSP/data"))
        self._instruments: Optional[pd.DataFrame] = None
        self._kline: Optional[pd.DataFrame] = None

    def available(self) -> bool:
        return (self.base / _KLINE_DIR).is_dir()

    def resolve_symbol(self, code: str) -> str:
        return code if "." in code else f"{code}.{_symbol_suffix(code)}"

    def get_instruments(self) -> pd.DataFrame:
        if self._instruments is None:
            self._instruments = pd.read_parquet(self.base / _INSTRUMENTS)
        return self._instruments

    def list_dates(self) -> List[str]:
        kdir = self.base / _KLINE_DIR
        dates = []
        for d in kdir.iterdir():
            if d.is_dir() and d.name.startswith("date="):
                dates.append(d.name.split("=", 1)[1])
        return sorted(dates)

    def _load_kline(self) -> pd.DataFrame:
        if self._kline is None:
            kdir = self.base / _KLINE_DIR
            files = sorted(d / "part.parquet" for d in kdir.iterdir()
                           if d.is_dir() and (d / "part.parquet").exists())
            if not files:
                return pd.DataFrame(columns=["symbol", "date", "open", "high", "low", "close", "volume", "amount"])
            self._kline = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
        return self._kline

    def get_kline(self, code: str, start: Optional[str] = None, end: Optional[str] = None) -> pd.DataFrame:
        """单只股票的日线 → DataFrame（DatetimeIndex，open/high/low/close/volume/amount）"""
        symbol = self.resolve_symbol(code)
        df = self._load_kline()
        df = df[df["symbol"] == symbol]
        if start:
            df = df[df["date"] >= pd.Timestamp(start).date()]
        if end:
            df = df[df["date"] <= pd.Timestamp(end).date()]
        df = df.sort_values("date").drop_duplicates("date")
        cols = [c for c in ("open", "high", "low", "close", "volume", "amount") if c in df.columns]
        if df.empty or not cols:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "amount"])
        idx = pd.DatetimeIndex(pd.to_datetime(df["date"]))
        return df[cols].set_index(idx)

    def get_pool_kline(self, codes: List[str], start: Optional[str] = None,
                       end: Optional[str] = None) -> pd.DataFrame:
        """多只股票日线（长表）→ 列 symbol/open/high/low/close/volume/amount"""
        symbols = {self.resolve_symbol(c) for c in codes}
        df = self._load_kline()
        df = df[df["symbol"].isin(symbols)]
        if start:
            df = df[df["date"] >= pd.Timestamp(start).date()]
        if end:
            df = df[df["date"] <= pd.Timestamp(end).date()]
        return df.sort_values("date").reset_index(drop=True)

    def get_adj_factor(self, code: str) -> pd.DataFrame:
        symbol = self.resolve_symbol(code)
        p = self.base / _ADJ_FACTOR
        if not p.exists():
            return pd.DataFrame()
        df = pd.read_parquet(p)
        return df[df["symbol"] == symbol] if "symbol" in df.columns else df

    def get_float_shares(self) -> pd.DataFrame:
        """历史流通股本长表（symbol, date, float_shares）。TSP 无此数据时返回空表。"""
        p = self.base / "financials" / "shares"
        if not p.is_dir():
            return pd.DataFrame(columns=["symbol", "date", "float_shares"])
        files = sorted(f for f in p.glob("*.parquet"))
        if not files:
            return pd.DataFrame(columns=["symbol", "date", "float_shares"])
        try:
            return pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
        except Exception:
            return pd.DataFrame(columns=["symbol", "date", "float_shares"])

    def float_shares_for(self, frame: pd.DataFrame) -> pd.Series:
        """返回与 frame（含 symbol、date 列）逐行对齐的流通股本 Series。

        优先 financials/shares 的历史股本（按 symbol+date 精确对齐），
        缺失时回退当前 instruments 的 float_shares，并保持 frame 原行序。
        """
        instruments = self.get_instruments()
        current = instruments.set_index("symbol")["float_shares"]
        out = frame["symbol"].map(current).astype(float)
        hist = self.get_float_shares()
        if not hist.empty and {"symbol", "date", "float_shares"} <= set(hist.columns):
            h = hist.copy()
            h["date"] = pd.to_datetime(h["date"])
            key = frame[["symbol", "date"]].copy()
            key["date"] = pd.to_datetime(key["date"])
            merged = key.merge(h, on=["symbol", "date"], how="left")
            out = merged["float_shares"].fillna(out).astype(float)
        return out
