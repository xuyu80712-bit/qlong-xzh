"""复盘读回与 review_previous_day 测试（四路通道版）。"""
import json

import pytest

from src.experiment.models import MarketSnapshot, SnapshotQuote
from src.experiment.runner import load_submissions, review_previous_day


def _snap(date, quotes):
    return MarketSnapshot(date=date, snapshot_time="15:30", quotes=quotes)


def _q(code, close):
    return SnapshotQuote(code, f"股票{code}", close=close)


def _write_channel(root, channel, date, picks):
    from src.experiment.config import CHANNEL_PATHS

    tpl = CHANNEL_PATHS[channel]["morning"]
    path = root / tpl.format(date=date.replace("-", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "channel": channel, "trade_date": date, "generated_at": "t",
        "status": "ok", "picks": picks,
    }, ensure_ascii=False), encoding="utf-8")


def test_load_submissions_roundtrip(tmp_path):
    _write_channel(tmp_path, "LocModel", "2026-12-30",
                   [{"code": "600519", "name": "贵州茅台", "reasons": ["强势"]}])
    _write_channel(tmp_path, "RaccoonStocks", "2026-12-30",
                   [{"code": "601318", "name": "中国平安", "reasons": ["低估值"]}])
    subs = load_submissions("2026-12-30", root=tmp_path)
    assert {s.agent for s in subs} == {"LocModel", "RaccoonStocks"}
    loc = next(s for s in subs if s.agent == "LocModel")
    assert loc.picks[0].code == "600519"


def test_load_submissions_missing_date_empty(tmp_path):
    assert load_submissions("1990-01-01", root=tmp_path) == []


def test_review_previous_day_end_to_end(tmp_path, monkeypatch):
    import src.experiment.runner as runner
    import src.experiment.ledger as ledger

    root = tmp_path / "repo"
    _write_channel(root, "LocModel", "2026-12-30",
                   [{"code": "600519", "name": "贵州茅台", "reasons": ["强势"]}])
    _write_channel(root, "QwenGoStocks", "2026-12-30",
                   [{"code": "000858", "name": "五粮液", "reasons": ["打板"]}])
    _write_channel(root, "RaccoonStocks", "2026-12-30",
                   [{"code": "601318", "name": "中国平安", "reasons": ["低估值"]}])
    _write_channel(root, "finance-select", "2026-12-30",
                   [{"code": "600519", "name": "贵州茅台", "reasons": ["事件驱动"]}])

    monkeypatch.setattr(ledger, "LEDGER_DIR", str(tmp_path / "ledger_root"))
    monkeypatch.setattr("src.data.trading_calendar.prev_trading_day", lambda d=None: "20261230")

    def fake_kline(date):
        closes = {
            "2026-12-30": [("600519", 1500.0), ("000858", 120.0), ("601318", 50.0)],
            "2026-12-31": [("600519", 1650.0), ("000858", 114.0), ("601318", 51.0)],
        }[date]
        return _snap(date, [_q(c, p) for c, p in closes])
    monkeypatch.setattr(runner, "snapshot_from_local_kline", fake_kline)

    # 让 load_submissions 默认读 tmp 下的通道档案
    import src.experiment.channels as ch
    monkeypatch.setattr(ch, "ROOT", root)

    r = review_previous_day("2026-12-31", out_dir=tmp_path)
    assert r["status"] == "ok" and r["reviewed"] == "2026-12-30"
    # LocModel / finance-select 茅台 +10% 领先
    assert r["scores"][0]["agent"] in {"LocModel", "finance-select"}
    assert (tmp_path / "四体复盘日报_2026-12-30.md").exists()


def test_review_previous_day_skip_no_submissions(tmp_path, monkeypatch):
    import src.experiment.runner as runner
    import src.experiment.channels as ch

    monkeypatch.setattr(ch, "ROOT", tmp_path / "empty_repo")
    monkeypatch.setattr("src.data.trading_calendar.prev_trading_day", lambda d=None: "20261230")
    r = review_previous_day("2026-12-31")
    assert r["status"] == "skip" and "无四路提交" in r["reason"]
