import json

import pytest

import src.data.trading_calendar as cal


@pytest.fixture
def cache(tmp_path, monkeypatch):
    path = tmp_path / "trading_calendar.json"
    monkeypatch.setattr(cal, "CACHE", path)
    return path


def test_is_trading_day_uses_exchange_calendar(cache, monkeypatch):
    fetched = []

    def fake_fetch(year):
        fetched.append(year)
        return {"20261231": 1, "20270101": 0, "20270104": 1, "20270127": 0}  # 1/1 元旦、1/27 春节休市

    monkeypatch.setattr(cal, "_fetch_year", fake_fetch)
    assert cal.is_trading_day("20270104") is True
    assert cal.is_trading_day("20270101") is False      # 周五但休市
    assert cal.is_trading_day("20270127") is False
    assert fetched == [2027]
    assert json.loads(cache.read_text(encoding="utf-8")) == {"2027": {"20261231": 1, "20270101": 0, "20270104": 1, "20270127": 0}}


def test_calendar_cached_across_calls(cache, monkeypatch):
    monkeypatch.setattr(cal, "_fetch_year", lambda year: {"20260504": 0})
    assert cal.is_trading_day("20260504") is False
    cache.write_text(json.dumps({"2026": {"20260506": 1}}), encoding="utf-8")
    monkeypatch.setattr(cal, "_fetch_year", lambda year: pytest.fail("同年已有缓存，不应再次拉取"))
    assert cal.is_trading_day("20260506") is True


def test_calendar_unavailable_returns_unknown(cache, monkeypatch):
    monkeypatch.setattr(cal, "_fetch_year", lambda year: {})
    assert cal.is_trading_day("20260506") is None
    assert cal.prev_trading_day("20260506") is None
    assert not cache.exists()                      # 取不到日历时不写空缓存


def test_prev_trading_day_skips_weekend_and_crosses_year(cache, monkeypatch):
    def fake_fetch(year):
        if year == 2026:
            return {"20261230": 1, "20261231": 1}
        return {"20270101": 0, "20270104": 1}

    monkeypatch.setattr(cal, "_fetch_year", fake_fetch)
    assert cal.prev_trading_day("20270105") == "20270104"
    assert cal.prev_trading_day("20270104") == "20261231"    # 年初跨年
    assert cal.prev_trading_day("20270101") == "20261231"
