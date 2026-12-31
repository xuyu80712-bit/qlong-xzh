# -*- coding: utf-8 -*-
"""LocModel 独立选股系统 -- 实时行情（主：腾讯 qt.gtimg.cn；备：MX 妙想/TDX）。

腾讯接口 1 次 HTTP 可批量 60+ 只，字段齐（现价/昨收/开/高/低/量/额/换手/流通市值），
无鉴权、无限频；东财 push2 在本机曾出现 RemoteDisconnected，故降为备用。
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Dict, Iterable

import requests

from config import UA

_QT_FIELDS = 88


def _qt_symbol(code: str) -> str:
    c = code.split(".")[0].zfill(6)
    if c.startswith(("6", "9")):
        return "sh" + c
    if c.startswith(("4", "8")) or c.startswith("920"):
        return "bj" + c
    return "sz" + c


def fetch_qt_quotes(codes: Iterable[str], chunk: int = 60, timeout: int = 8) -> Dict[str, dict]:
    """腾讯行情批量。返回 {6位代码: {...}}。"""
    out: Dict[str, dict] = {}
    codes = [c.split(".")[0].zfill(6) for c in codes]
    for i in range(0, len(codes), chunk):
        part = codes[i:i + chunk]
        syms = ",".join(_qt_symbol(c) for c in part)
        try:
            r = requests.get(f"https://qt.gtimg.cn/q={syms}", timeout=timeout,
                             headers={"User-Agent": UA})
            r.encoding = "gbk"
            text = r.text
        except Exception:  # noqa: BLE001
            continue
        for line in text.strip().split(";"):
            line = line.strip()
            if not line or "~" not in line:
                continue
            f = line.split("~")
            if len(f) < 50:
                continue
            code = (f[2] or "").zfill(6)
            price = _f(f[3])
            prev = _f(f[4])
            if price <= 0 or prev <= 0 or code in out:
                continue
            out[code] = {
                "code": code,
                "name": f[1] or "",
                "price": price,
                "prev_close": prev,
                "open": _f(f[5]),
                "high": _f(f[33]),
                "low": _f(f[34]),
                "pct": _f(f[32]),
                "volume": _f(f[6]),            # 手
                "amount": _f(f[37]) * 10000.0,  # 万元 -> 元
                "turnover": _f(f[38]),
                "pe": _f(f[39]),
                "float_mv": _f(f[44]) * 1e8,   # 亿元 -> 元
                "total_mv": _f(f[45]) * 1e8,
                "source": "tencent",
            }
        time.sleep(0.05)
    return out


def _f(v: str) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- 备用：东财 push2（可能被限）
def fetch_em_quotes(codes: Iterable[str], chunk: int = 80) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    codes = [c.split(".")[0].zfill(6) for c in codes]
    for i in range(0, len(codes), chunk):
        part = codes[i:i + chunk]
        secids = ",".join(("1." if c.startswith(("6", "9")) else "0.") + c for c in part)
        url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2"
               "&fields=f43,f44,f45,f46,f47,f48,f50,f57,f58,f60,f169,f170"
               f"&secids={urllib.parse.quote(secids)}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=8) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            continue
        for r in (j.get("data") or {}).get("diff") or []:
            c = str(r.get("f57") or "").zfill(6)
            price = _f(str(r.get("f43")))
            prev = _f(str(r.get("f60")))
            if price <= 0 or prev <= 0:
                continue
            out[c] = {"code": c, "name": r.get("f58") or "", "price": price, "prev_close": prev,
                      "open": _f(str(r.get("f46"))), "high": _f(str(r.get("f44"))),
                      "low": _f(str(r.get("f45"))), "pct": _f(str(r.get("f170"))),
                      "volume": _f(str(r.get("f47"))), "amount": _f(str(r.get("f48"))),
                      "turnover": _f(str(r.get("f50"))), "float_mv": 0.0, "source": "eastmoney_push2"}
        time.sleep(0.05)
    return out


def fetch_quotes(codes: Iterable[str]) -> Dict[str, dict]:
    """主入口：腾讯优先；拿不到时尝试东财；再不行返回空（由调用方 fail-closed）。"""
    codes = list(codes)
    out = fetch_qt_quotes(codes)
    if not out:
        out = fetch_em_quotes(codes)
    return out
