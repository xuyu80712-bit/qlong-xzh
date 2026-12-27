"""冷门低价股池模块纯函数与只读接口单测。"""
import pandas as pd
from fastapi.testclient import TestClient

from src.services import api
from src.strategy import cold_pool


def _make_panel():
    dates = [d.strftime("%Y%m%d") for d in pd.bdate_range("2026-01-05", periods=65)]
    specs = [
        ("600001.SH", "银行", 10.0, 1.0),
        ("600030.SH", "证券", 12.0, 1.0),
        ("601318.SH", "保险", 8.0, 1.0),
        ("000001.SZ", "证券", 20.0, 1.0),
    ]
    rows = []
    for d in dates:
        for code, _, base, vol in specs:
            rows.append({
                "ts_code": code, "trade_date": d,
                "open": base, "high": base * 1.01, "low": base * 0.99,
                "close": base, "pre_close": base, "pct_chg": 0.0,
                "vol": vol * 1e5, "amount": base * vol * 1e5 / 10.0,
                "turnover_rate": 0.5, "pe_ttm": 6.0, "pb": 0.6,
                "total_mv": 1e7, "circ_mv": 5e6,
            })
    df = pd.DataFrame(rows)
    # 最后一天：保险 ST、证券停牌，验证硬过滤
    last = dates[-1]
    df.loc[(df.trade_date == last) & (df.ts_code == "601318.SH"), "close"] = 8.0
    df.loc[(df.trade_date == last) & (df.ts_code == "600030.SH"), "vol"] = 0.0
    basic = pd.DataFrame([
        {"ts_code": "600001.SH", "name": "测试银行", "industry": "银行", "market": "沪市", "list_date": "20100101"},
        {"ts_code": "600030.SH", "name": "测试证券", "industry": "证券", "market": "沪市", "list_date": "20100101"},
        {"ts_code": "601318.SH", "name": "ST测试保险", "industry": "保险", "market": "沪市", "list_date": "20100101"},
        {"ts_code": "000001.SZ", "name": "高价证券", "industry": "证券", "market": "深市", "list_date": "20100101"},
    ])
    return df, basic, dates


def test_select_pool_applies_price_industry_st_and_suspended():
    panel, basic, dates = _make_panel()
    pool = cold_pool.select_pool(panel, basic, dates[-1])
    assert [r["ts_code"] for r in pool] == ["600001.SH"]
    assert pool[0]["close"] == 10.0


def test_technical_snapshot_uses_six_digit_codes():
    panel, _, dates = _make_panel()
    # 在 60 日窗口内制造一个高点，使 60 日位置可计算
    panel.loc[(panel.trade_date == dates[-30]) & (panel.ts_code == "600001.SH"), "close"] = 12.0
    tech = cold_pool.technical_snapshot(panel, dates[-1], ["600001"])
    assert tech["600001"]["bars"] == 65
    assert tech["600001"]["ma20"] == 10.0
    assert tech["600001"]["high_60d"] == 12.0
    assert tech["600001"]["pos_in_60d"] == 0.0
    assert tech["600001"]["vol_ratio_20d"] == 1.0


def test_aggregate_funds_uses_main_net_and_amount_ratio():
    dates = ["20261223", "20261224", "20261225"]
    funds = {
        "20261223": {"600001": {"elg_net_wan": 100.0, "lg_net_wan": 50.0, "main_net_wan": 150.0}},
        "20261224": {"600001": {"elg_net_wan": 80.0, "lg_net_wan": -20.0, "main_net_wan": 60.0}},
        "20261225": {"600001": {"elg_net_wan": -10.0, "lg_net_wan": 30.0, "main_net_wan": 20.0}},
    }
    agg = cold_pool.aggregate_funds(funds, dates, ["600001"], {"600001": 1000.0})
    a = agg["600001"]
    assert a["elg_net_wan"] == -10.0 and a["lg_net_wan"] == 30.0
    assert a["main_net_wan"] == 20.0
    assert a["main_net_ratio"] == 2.0
    assert a["net_5d_wan"] == 230.0
    assert a["consecutive_days"] == 3
    assert a["main_buy_net_wan"] is None


def test_verify_pool_performance_computes_next_day_metrics():
    panel, _, dates = _make_panel()
    prev_date, next_date = dates[-2], dates[-1]
    # 让次日 600001 高开 2%、最高 +5%、收盘 +1%；600030 收盘 -2%
    panel.loc[(panel.trade_date == next_date) & (panel.ts_code == "600001.SH"),
              ["open", "high", "close"]] = [10.2, 10.5, 10.1]
    panel.loc[(panel.trade_date == next_date) & (panel.ts_code == "600030.SH"),
              ["open", "high", "close"]] = [11.8, 11.9, 11.76]
    prev_archive = {
        "as_of": prev_date,
        "records": [
            {"code": "600001", "ts_code": "600001.SH", "name": "测试银行", "industry": "银行",
             "quote": {"close": 10.0}, "funds": {"main_net_wan": 20.0, "consecutive_days": 2}},
            {"code": "600030", "ts_code": "600030.SH", "name": "测试证券", "industry": "证券",
             "quote": {"close": 12.0}, "funds": {"main_net_wan": -5.0, "consecutive_days": 0}},
        ],
    }
    v = cold_pool.verify_pool_performance(panel, next_date, prev_archive)
    assert v["status"] == "verified" and v["size"] == 2
    assert v["high_reach_4pct_rate"] == 50.0
    assert v["close_not_negative_rate"] == 50.0
    assert v["avg_open_gap_pct"] == 0.17
    assert "不覆盖" in v["auction_volume_note"]


def test_monthly_assessment_requires_20_sessions():
    sessions = [{"date": f"2026{s:02d}01", "verify_next_day": {"size": 10,
                "high_reach_4pct_rate": 10.0, "close_not_negative_rate": 50.0,
                "avg_open_gap_pct": 0.0, "avg_close_pct": 0.0}} for s in range(1, 19)]
    a = cold_pool.monthly_assessment({"sessions": sessions})
    assert a["ready"] is False
    assert a["accumulated_sessions"] == 18
    sessions += [{"date": f"2026{s:02d}01", "verify_next_day": {"size": 10,
                 "high_reach_4pct_rate": 20.0, "close_not_negative_rate": 60.0,
                 "avg_open_gap_pct": 0.0, "avg_close_pct": 0.0}} for s in range(19, 21)]
    a2 = cold_pool.monthly_assessment({"sessions": sessions})
    assert a2["ready"] is True
    assert a2["high_reach_4pct_rate"] == 11.0


def test_cold_pool_readonly_api_endpoint():
    r = TestClient(api.app).get("/api/cold-pool")
    assert r.status_code == 200
    d = r.json()
    assert d["available"] is True and d["latest_date"] == "20261225"
    assert d["latest"]["pool_size"] == 83
    assert d["ledger"]["accumulated_sessions"] >= 2
    r2 = TestClient(api.app).get("/api/cold-pool?as_of=20261225")
    assert r2.status_code == 200 and r2.json()["pool_size"] == 83
    r3 = TestClient(api.app).post("/api/tools/call", json={"name": "cold_pool"})
    assert r3.status_code == 200 and r3.json()["latest_date"] == "20261225"
