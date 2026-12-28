"""短线活股基础池单测：涨停/炸板判定、固定排除、30 日滚动、个股档案、尾盘池内限制。"""
import json

import pandas as pd
import pytest

from src.strategy import active_stock_pool as asp
from src.strategy import endday_flow as ef


def test_classify_bar_limit_up_and_broken():
    assert asp.classify_bar(10.0, 11.0, 11.0) == "limit_up"
    assert asp.classify_bar(10.0, 11.0, 10.6) == "broken"
    assert asp.classify_bar(10.0, 10.5, 10.3) is None
    assert asp.classify_bar(None, 11.0, 11.0) is None
    assert asp.limit_up_price(9.95) == 10.95


def test_is_excluded_fixed_list():
    cfg = asp.load_config()
    assert asp.is_excluded("600868", "梅雁吉祥", "电力", cfg=cfg)[0] is False
    for code, name, sector in [
        ("300123", "正常股", "软件"), ("301123", "正常股", "软件"),
        ("688001", "正常股", "半导体"), ("920097", "正常股", "汽车配件"),
        ("830799", "北交股", "软件"), ("600001", "*ST测试", "综合"),
        ("600002", "S未股改", "综合"), ("600003", "测试退市", "综合"),
        ("600004", "某银行", "银行"), ("600005", "某证券", "证券"),
    ]:
        ok, reason = asp.is_excluded(code, name, sector, cfg=cfg)
        assert ok is True and reason, (code, name, sector)
    ok, reason = asp.is_excluded("600868", "梅雁吉祥", "电力",
                                 risk_flags=["立案调查"], cfg=cfg)
    assert ok is True and "立案调查" in reason


def test_merge_events_prefers_live_and_broken_marker():
    local = [{"code": "600868", "date": "2026-12-28", "kind": "limit_up",
              "price": 8.5, "seal_amount_yi": None, "source": "本地日线"}]
    live = [{"code": "600868", "date": "2026-12-28", "kind": "broken",
             "price": 8.5, "seal_amount_yi": 0.12, "source": "东财炸板池"}]
    merged = asp.merge_events([local, live])
    assert len(merged) == 1
    assert merged[0]["kind"] == "broken" and merged[0]["seal_amount_yi"] == 0.12


def test_build_profiles_rolling_30_days_and_tags(tmp_path):
    cfg = asp.load_config()
    events = [
        {"code": "600868", "name": "梅雁吉祥", "date": "2026-12-01", "kind": "limit_up",
         "price": 7.2, "sector": "电力", "reason": "行业归因：电力", "main_net_wan": 1200.0},
        {"code": "600868", "name": "梅雁吉祥", "date": "2026-12-28", "kind": "broken",
         "price": 8.1, "sector": "电力", "reason": "行业归因：电力", "main_net_wan": None},
        {"code": "000011", "name": "深物业A", "date": "2026-11-01", "kind": "limit_up",
         "price": 6.5, "sector": "房产服务", "reason": "行业归因：房产服务", "main_net_wan": None},
    ]
    active, removed = asp.build_profiles(events, "2026-12-28", cfg, tmp_path)
    assert [p["code"] for p in active] == ["600868"]
    assert [p["code"] for p in removed] == ["000011"]
    prof = active[0]
    assert prof["first_entry_date"] == "2026-12-01"
    assert prof["limit_up_dates"] == ["2026-12-01"]
    assert prof["broken_dates"] == ["2026-12-28"]
    assert prof["tags"] == ["成功涨停", "炸板试盘"]
    assert prof["primary_tag"] == "成功涨停" and prof["tag_weight"] == 1.0
    assert prof["main_net_wan"] == 1200.0
    saved = json.loads((tmp_path / "600868.json").read_text(encoding="utf-8"))
    assert saved["first_entry_date"] == "2026-12-01" and len(saved["events"]) == 2


def test_tail_signal_distinguishes_broken_carry():
    cfg = asp.load_config()
    prof = {"code": "600868", "name": "梅雁吉祥", "primary_tag": "炸板试盘",
            "main_net_wan": 100.0, "sector": "电力"}
    weak = asp.tail_signal(prof, {"price": 8.0, "chg_pct": 3.0, "amount_wan": 20000,
                                  "main_net_wan": 100.0, "close_pos": 0.3, "ma_bull": False}, cfg=cfg)
    strong = asp.tail_signal(prof, {"price": 8.0, "chg_pct": 3.0, "amount_wan": 20000,
                                    "main_net_wan": 800.0, "close_pos": 0.85, "ma_bull": True}, cfg=cfg)
    assert "承接不足" in weak["risk"] and strong["total"] > weak["total"]
    assert strong["tag_weight"] == 0.7
    assert all(0 <= v <= 20 for v in strong["parts"].values())


def test_update_pool_local_parquet_and_fail_closed(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    df = pd.DataFrame([
        {"ts_code": "600868.SH", "pre_close": 7.0, "high": 7.7, "close": 7.7,
         "pct_chg": 10.0, "amount": 300000.0, "turnover_rate": 5.0, "circ_mv": 400000.0},
        {"ts_code": "300123.SZ", "pre_close": 7.0, "high": 7.7, "close": 7.7,
         "pct_chg": 10.0, "amount": 300000.0, "turnover_rate": 5.0, "circ_mv": 400000.0},
        {"ts_code": "600001.SH", "pre_close": 7.0, "high": 7.3, "close": 7.2,
         "pct_chg": 2.86, "amount": 300000.0, "turnover_rate": 5.0, "circ_mv": 400000.0},
    ])
    df.to_parquet(raw / "20261228.parquet", index=False)
    monkeypatch.setattr(asp, "RAW_KLINE_DIR", raw)
    monkeypatch.setattr(asp, "POOL_DIR", tmp_path / "pool")
    monkeypatch.setattr(asp, "PROFILE_DIR", tmp_path / "pool" / "profiles")
    monkeypatch.setattr(asp, "BASIC_PATH", tmp_path / "missing_basic.parquet")
    monkeypatch.setattr(asp, "INDUSTRY_MAP_PATH", tmp_path / "missing_ind.json")
    monkeypatch.setattr(asp, "STOCK_NEWS_PATH", tmp_path / "missing_news.json")
    monkeypatch.setattr(asp, "HOT_MAINLINE_DIR", tmp_path / "no_ml")
    monkeypatch.setattr(asp, "LIMITUP_ARCHIVE_DIR", tmp_path / "no_arch")
    monkeypatch.setattr(asp, "INTRADAY_FLOW_DIR", tmp_path / "no_flow")
    monkeypatch.setattr(asp, "OUTPUT_DIR", tmp_path / "out")
    (tmp_path / "out").mkdir()
    res = asp.update_pool("2026-12-28", fetch_live=False, with_checklist=False)
    assert res["status"] == "ok" and res["active_count"] == 1
    assert res["success_limit_up_count"] == 1 and res["broken_try_count"] == 0
    pool = asp.load_pool("2026-12-28", tmp_path / "pool")
    assert pool["codes"] == ["600868"]
    assert (tmp_path / "pool" / "profiles" / "600868.json").exists()
    assert (tmp_path / "out" / "短线活股基础池_2026-12-28.md").exists()
    # 池与核对清单缺失时 endday_flow 必须 fail-closed，不池外选股
    from src.strategy import active_pool_checklist as apc
    monkeypatch.setattr(asp, "load_pool", lambda as_of=None: {"codes": [], "profiles": []})
    monkeypatch.setattr(apc, "load_checklist", lambda as_of=None: {"status": "missing", "retained_codes": []})
    out = ef.pick_endday_flow("20261228")
    assert out["results"] == []
    assert out["final_gate"]["status"] == "active_pool_missing"


def test_parse_ulist_fund_and_secid():
    assert asp._ulist_secid("600868") == "1.600868"
    assert asp._ulist_secid("000555") == "0.000555"
    payload = {"data": {"diff": [
        {"f12": "000555", "f14": "神州信息", "f2": 14.14, "f3": 10.04, "f62": 768902064.0, "f184": 25.27},
        {"f12": "600868", "f14": "梅雁吉祥", "f2": "-", "f3": 3.0, "f62": "-", "f184": "-"},
    ]}}
    parsed = asp.parse_ulist_fund(payload)
    assert parsed["000555"]["main_net_wan"] == 76890.21
    assert parsed["000555"]["net_ratio_pct"] == 25.27
    assert parsed["600868"]["main_net_wan"] is None
    assert parsed["600868"]["price"] is None


def test_fetch_em_fund_flow_enriches_current_day_events(tmp_path, monkeypatch):
    monkeypatch.setattr(asp, "fetch_em_fund_flow", lambda codes, **k: {
        c: {"main_net_wan": 1200.0, "net_ratio_pct": 6.5} for c in codes})
    events = [
        {"code": "600868", "date": "2026-12-28", "kind": "limit_up", "main_net_wan": None},
        {"code": "600868", "date": "2026-12-20", "kind": "broken", "main_net_wan": None},
    ]
    monkeypatch.setattr(asp, "HOT_MAINLINE_DIR", tmp_path / "no_ml")
    monkeypatch.setattr(asp, "LIMITUP_ARCHIVE_DIR", tmp_path / "no_arch")
    monkeypatch.setattr(asp, "INTRADAY_FLOW_DIR", tmp_path / "no_flow")
    gaps = asp._enrich_reason_and_fund(
        events, "2026-12-28",
        em_fund={"600868": {"main_net_wan": 1200.0, "net_ratio_pct": 6.5}},
        fetch_fund=True)
    assert events[0]["main_net_wan"] == 1200.0
    assert events[0]["main_net_ratio_pct"] == 6.5
    assert "东财" in events[0]["main_net_source"]
    assert events[0]["main_net_as_of"]
    assert events[1].get("main_net_wan") is None
    assert not any("批量主力资金覆盖" in g for g in gaps)


def test_render_tail_candidates_includes_logic_and_risk():
    pool = {"as_of": "2026-12-28", "generated_at": "2026-12-28 15:40:00",
            "codes": ["600868"], "success_limit_up_count": 1, "broken_try_count": 0,
            "profiles": [{"code": "600868", "name": "梅雁吉祥", "primary_tag": "成功涨停",
                          "main_net_wan": 1200.0, "sector": "电力"}]}
    result = {
        "as_of": "20261228", "window": "13:30–14:57（14:30 集中出票）",
        "data_gaps": [], "final_gate": {"note": "测试放行"},
        "results": [{"code": "600868", "name": "梅雁吉祥", "price": 10.4, "change": 3.0,
                     "amount_wan": 20000.0, "main_net_wan": 1200.0, "sector_score": 60.0,
                     "n_shape": {"ma5_gt_ma20": True}, "risk_notes": ["尾盘量能需复核"]}],
    }
    txt = ef.render_tail_candidates(result, pool)
    assert "尾盘候选清单" in txt and "【成功涨停】" in txt
    assert "逻辑" in txt and "风险点" in txt and "均线多头共振" in txt
    assert "| 600868 | 梅雁吉祥 | 成功涨停 | 1.0 |" in txt
