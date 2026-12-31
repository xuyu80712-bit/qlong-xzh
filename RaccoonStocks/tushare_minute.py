"""Tushare 1 分钟线回填 10:00 卖出价（标准库实现；token 仅在运行时读取）。"""
from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

ENDPOINT = "http://api.tushare.pro"


def load_token(root: Path):
    token = os.environ.get("TUSHARE_TOKEN")
    if token:
        return token.strip()
    try:
        return str(json.loads((root / "var/settings.json").read_text(encoding="utf-8")).get("tushare_token") or "").strip() or None
    except (OSError, ValueError):
        return None


def _ts_code(code):
    code = str(code).zfill(6)
    return code + (".SH" if code.startswith("6") else ".SZ")


def fetch_1000(code, day, root: Path, timeout=25):
    """返回 (price, quote_time)；10:00 无数据时抛错。"""
    token = load_token(root)
    if not token:
        raise RuntimeError("未配置 TUSHARE_TOKEN")
    date = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    body = {"api_name": "stk_mins", "token": token,
            "params": {"ts_code": _ts_code(code), "freq": "1min",
                       "start_date": f"{date} 09:59:00", "end_date": f"{date} 10:01:00"},
            "fields": "ts_code,trade_time,close"}
    request = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    if payload.get("code") != 0:
        raise RuntimeError(f"Tushare 分钟接口失败：{payload.get('msg')}")
    data = payload.get("data") or {}
    fields = data.get("fields") or []
    items = data.get("items") or []
    target = f"{date} 10:00:00"
    for item in items:
        row = dict(zip(fields, item))
        if str(row.get("trade_time")) == target and row.get("close") is not None:
            return float(row["close"]), target
    raise RuntimeError(f"{code} 在 {target} 没有 1 分钟收盘价")
