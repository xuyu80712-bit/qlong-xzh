"""30 交易日滚动活股池、板块龙头判定与固定模板核对清单单测。"""
import json

from src.strategy import active_pool_checklist as apc
from src.strategy import active_stock_pool as asp
from src.strategy import endday_flow as ef


def _profile(code, name, sector, tag="成功涨停", net=1000.0, ratio=5.0,
             events=None, limit_up_dates=None, broken_dates=None, last_active="2026-12-28"):
    return {
        "code": code, "name": name, "sector": sector,
        "primary_tag": tag, "tag_weight": 1.0 if tag == "成功涨停" else 0.7,
        "main_net_wan": net, "main_net_ratio_pct": ratio,
        "limit_up_dates": limit_up_dates or [], "broken_dates": broken_dates or [],
        "last_active_date": last_active, "events": events or [],
        "main_net_history": [],
    }


def _payload(profiles, removed=None):
    return {
        "as_of": "2026-12-28", "generated_at": "2026-12-28 16:05:00",
        "trading_days": ["2026-12-24", "2026-12-25", "2026-12-28"],
        "profiles": profiles, "removed": removed or [], "data_gaps": [],
    }


def test_trading_days_upto_returns_30_trading_days():
    days = asp.trading_days_upto("2026-12-28", 30)
    assert len(days) == 30
    assert days[-1] == "2026-12-28"
    assert days[0] == "2026-11-17"


def test_build_profiles_rolling_by_trading_days_and_main_net_history(tmp_path):
    cfg = asp.load_config()
    tdays = asp.trading_days_upto("2026-12-28", 40)
    stale_day = tdays[0]  # 位于最近 30 交易日窗口之外
    events = [
        {"code": "600868", "name": "梅雁吉祥", "date": "2026-12-28", "kind": "limit_up",
         "price": 7.7, "sector": "电力", "reason": "行业归因：电力"},
        {"code": "000011", "name": "深物业A", "date": stale_day, "kind": "limit_up",
         "price": 6.5, "sector": "房产服务", "reason": "行业归因：房产服务"},
    ]
    active, removed = asp.build_profiles(
        events, "2026-12-28", cfg, tmp_path,
        fund_map={"600868": {"main_net_wan": 1200.0, "net_ratio_pct": 6.5}},
        fund_time="2026-12-28 16:05")
    assert [p["code"] for p in active] == ["600868"]
    assert [p["code"] for p in removed] == ["000011"]
    assert active[0]["main_net_history"][0]["date"] == "2026-12-28"
    assert active[0]["main_net_history"][0]["main_net_wan"] == 1200.0
    # 同日重跑只覆盖同日资金，不重复追加
    active2, _ = asp.build_profiles(
        events, "2026-12-28", cfg, tmp_path,
        fund_map={"600868": {"main_net_wan": 1500.0, "net_ratio_pct": 7.0}},
        fund_time="2026-12-28 16:10")
    assert len(active2[0]["main_net_history"]) == 1
    assert active2[0]["main_net_history"][0]["main_net_wan"] == 1500.0


def test_assign_leaders_priority_and_no_cross_sector_mixing():
    tdays = ["2026-12-24", "2026-12-25", "2026-12-28"]
    profiles = [
        _profile("600001", "甲早封", "电力", events=[
            {"date": "2026-12-28", "kind": "limit_up", "first_seal_time": "09:31:00"}]),
        _profile("600002", "乙晚封高连板", "电力", events=[
            {"date": "2026-12-28", "kind": "limit_up", "first_seal_time": "14:20:00"}],
            limit_up_dates=["2026-12-24", "2026-12-25", "2026-12-28"]),
        _profile("600003", "丙炸板", "电力", tag="炸板试盘", events=[
            {"date": "2026-12-28", "kind": "broken"}]),
        _profile("000001", "丁他板块", "软件", events=[
            {"date": "2026-12-28", "kind": "limit_up", "first_seal_time": "09:35:00"}]),
    ]
    lookup = {
        "电力": {"name": "电力", "flow_wan": 50000.0, "rank": 1, "strength": 100.0, "top": True},
        "软件": {"name": "软件", "flow_wan": 10000.0, "rank": 5, "strength": 80.0, "top": True},
    }
    leaders = apc.assign_leaders(profiles, "2026-12-28", lookup, tdays)
    assert leaders["600001"]["title"] == "龙一"   # 09:31 先于 14:20，涨停时间第一优先
    assert leaders["600002"]["title"] == "龙二"   # 虽连板更高，但首封更晚
    assert leaders["600003"]["title"] == "龙三"   # 炸板参与板块内排序
    assert leaders["600003"]["is_broken"] is True
    assert leaders["000001"]["title"] == "龙一"   # 跨板块不混排，各自板块内部独立排名


def test_volume_health_and_mainline_match():
    flt = asp.load_config()["checklist_filter"]
    assert apc.volume_health({"vol_ratio": 1.4, "turnover_pct": 6.0}, flt)[1] is True
    assert apc.volume_health({"vol_ratio": 3.5, "turnover_pct": 20.0}, flt)[0].startswith("异常放量")
    assert apc.volume_health(None, flt) == ("未覆盖", False)
    lookup = {"电力": {"flow_wan": 50000.0, "rank": 1, "strength": 100.0, "top": True}}
    ml = {"stock_mainline": {"600001": {"best_strength": 85}}}
    assert apc.mainline_match(_profile("600001", "甲", "电力"), ml, lookup, flt)[1] is True
    assert apc.mainline_match(_profile("600002", "乙", "未分类"), ml, lookup, flt)[1] is False


def test_render_checklist_fixed_template_and_filter(monkeypatch, tmp_path):
    profiles = [
        _profile("600001", "甲涨停", "电力", net=5000.0, ratio=8.0,
                 events=[{"date": "2026-12-28", "kind": "limit_up", "first_seal_time": "09:31:00"}]),
        _profile("600002", "乙炸板出货", "电力", tag="炸板试盘", net=-3000.0, ratio=-4.0,
                 events=[{"date": "2026-12-28", "kind": "broken"}]),
    ]
    payload = _payload(profiles, removed=[{"code": "000011", "name": "深物业A"}])
    ml = {"mainline_count": 0,
          "em_plates": [{"name": "电力", "flow": 5e8}],
          "stock_mainline": {"600001": {"best_strength": 85}}}
    main_net_5d = {
        "600001": {"2026-12-24": 1000.0, "2026-12-25": 2000.0, "2026-12-28": 5000.0},
        "600002": {"2026-12-24": -1000.0, "2026-12-25": -2000.0, "2026-12-28": -3000.0},
    }
    kline = {
        "600001": {"vol_ratio": 1.3, "turnover_pct": 6.0, "close_pos": 0.9},
        "600002": {"vol_ratio": 3.2, "turnover_pct": 20.0, "close_pos": 0.15},
    }
    monkeypatch.setattr(apc, "HOT_MAINLINE_DIR", tmp_path)
    monkeypatch.setattr(apc, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(apc, "POOL_DIR", tmp_path / "pool")
    (tmp_path / "out").mkdir()
    (tmp_path / "pool").mkdir()
    (tmp_path / "hot_mainline_20261228.json").write_text(json.dumps(ml, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(apc, "fetch_main_net_5d", lambda as_of: (main_net_5d, []))
    monkeypatch.setattr(apc, "load_kline_metrics", lambda as_of, tdays: (kline, []))
    res = apc.build_checklist(payload, "2026-12-28")
    text = (tmp_path / "out" / "活股池资金覆盖核对清单_20261228.md").read_text(encoding="utf-8")
    assert text.startswith("# 活股池资金覆盖核对清单 20261228")
    for section in ("## 池子规则回顾", "## 核对项目（每只池内标的逐项校验）",
                    "## 今日过滤标准", "## 校验结论"):
        assert section in text
    header = "| " + " | ".join(apc.COLUMNS) + " |"
    assert header in text
    assert "| 600001 | 甲涨停 | 涨停 | 电力 | 龙一 |" in text
    assert "炸板烂板，风险抬高" in text
    assert "龙一 600001 甲涨停" in text
    chk = json.loads((tmp_path / "pool" / "checklist_20261228.json").read_text(encoding="utf-8"))
    assert chk["retained_codes"] == ["600001"]
    assert res["retained_count"] == 1 and res["leader_count"] == 2  # 炸板参与板块内排序（龙二）


def test_endday_flow_restricts_to_retained_codes(monkeypatch, tmp_path):
    class _FakeMX:
        configured = True

        def call_tool(self, *args, **kwargs):
            return {}

    monkeypatch.setattr(apc, "POOL_DIR", tmp_path / "pool")
    (tmp_path / "pool").mkdir()
    monkeypatch.setattr(ef, "MXClient", lambda: _FakeMX())
    monkeypatch.setattr(ef, "_fetch_live_sectors", lambda client, d: [])
    monkeypatch.setattr(ef, "load_sector_funds_cache", lambda as_of: None)
    monkeypatch.setattr(ef, "build_code_to_boards", lambda: {})
    monkeypatch.setattr(ef, "_sector_amount_by_board", lambda codes: {})
    monkeypatch.setattr(asp, "load_pool", lambda as_of=None: {"codes": ["600001", "600002"], "profiles": []})
    # 清单缺失 → fail-closed
    out = ef.pick_endday_flow("20261228")
    assert out["results"] == []
    assert out["final_gate"]["status"] == "active_pool_missing"
    # 清单只保留 600001 → 硬限制为 1 只，池内 600002 也不得进入候选
    (tmp_path / "pool" / "checklist_20261228.json").write_text(
        json.dumps({"as_of": "2026-12-28", "retained_codes": ["600001"], "rows": []}, ensure_ascii=False),
        encoding="utf-8")
    from src.strategy import endday_picker
    monkeypatch.setattr(endday_picker, "pick_endday_stocks", lambda **kw: {"results": [
        {"code": "600001", "name": "甲涨停", "price": 8.0, "change": 3.0, "turnover": 6.0,
         "volume_ratio": 2.0, "float_mv": 50.0, "sector": "电力"},
        {"code": "600002", "name": "乙炸板", "price": 8.0, "change": 3.0, "turnover": 6.0,
         "volume_ratio": 2.0, "float_mv": 50.0, "sector": "电力"},
    ]})
    out2 = ef.pick_endday_flow("20261228")
    assert out2["active_pool"]["size"] == 1
    assert out2["active_pool"]["selector_outside_excluded"] == 1
    assert out2["active_pool"]["selector_overlap"] == 1
    assert out2["pre_pool_size"] == 1

