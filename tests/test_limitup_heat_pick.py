"""涨停股首板/2板热度三选单测：收盘建档字段解析、热度分解、硬门槛与 fail-closed。"""
import json
from datetime import datetime

import pytest

from src import auction_scheduler
from src.strategy import limitup_heat_pick as lp


def _screener_payload():
    cols = [
        "序号", "代码", "名称", "最新价(元)-14:51", "涨跌幅(%)-14:51",
        "涨停-2026.12.28", "股票简称", "收盘价(日线不复权)(元)-2026.12.28",
        "涨跌幅(%)-2026.12.28", "成交额(元)-2026.12.28", "换手率(%)-2026.12.28",
        "流通市值(元)-2026.12.28", "量比-2026.12.28",
        "主力净额(不含暗盘)(元)-2026.12.28", "连续涨停天数(天)-2026.12.28",
        "首板-2026.12.28", "涨停封单额(元)-2026.12.28",
        "涨停首次封板时间-2026.12.28", "申万行业分类", "东财行业总分类", "概念",
    ]
    items = [
        ["1", "002733", "雄韬股份", "14.93", "3.04", "涨停", "雄韬股份",
         "14.93", "10.02", "5.13亿", "9.39", "80.00亿", "4.14",
         "1.20亿", "1", "首板", "1.06亿", "09:35:12",
         "电力设备-电池-电池化学品", "电力设备-电池", "东方财富热股、锂电池概念"],
        ["2", "000837", "秦川机床", "14.62", "10.01", "涨停", "秦川机床",
         "14.62", "10.01", "7.80亿", "8.20", "147.28亿", "3.02",
         "2.78亿", "2", "-", "3.37亿", "09:30:00",
         "机械设备-通用设备-机床工具", "机械设备-机床制造", "工业母机、东方财富热股"],
        ["3", "603221", "爱丽家居", "18.77", "-10.02", "涨停", "爱丽家居",
         "18.77", "10.02", "5.08亿", "11.55", "45.47亿", "3.65",
         "-3155.85万", "3", "-", "3259.16万", "09:35:33",
         "轻工制造-家居用品", "轻工制造", "题材股"],
    ]
    return {"data": [{"columns": cols, "items": items}]}


def test_parse_screener_prefers_close_date_columns():
    rows = lp.parse_screener(_screener_payload(), "2026-12-28")
    assert len(rows) == 3
    a, b, c = rows
    assert a["code"] == "002733" and a["price"] == 14.93 and a["chg_pct"] == 10.02
    assert a["streak_days"] == 1 and a["board_stage"] == "首板"
    assert a["main_net_wan"] == pytest.approx(12000.0)
    assert a["seal_amount_yi"] == pytest.approx(1.06)
    assert a["first_seal_time"] == "09:35:12" and a["hot_tag"] is True
    assert b["streak_days"] == 2 and b["board_stage"] == "2板"
    assert c["board_stage"] == "高位连板"


def test_archive_eligible_filters():
    rule = lp.load_rule()
    rows = lp.parse_screener(_screener_payload(), "2026-12-28")
    assert lp.archive_eligible(rows[0], rule)[0] is True
    assert lp.archive_eligible(rows[1], rule)[0] is True
    ok, reason = lp.archive_eligible(rows[2], rule)
    assert ok is False and "非首板/2板" in reason
    bad = dict(rows[0], code="300123", name="创业板股")
    assert lp.archive_eligible(bad, rule)[0] is False
    bad = dict(rows[0], price=3.9)
    assert lp.archive_eligible(bad, rule)[0] is False
    bad = dict(rows[0], float_mv_yi=300.0)
    assert lp.archive_eligible(bad, rule)[0] is False
    bad = dict(rows[0], sw_industry="银行-国有大型银行", em_industry="银行")
    assert lp.archive_eligible(bad, rule)[0] is False


def test_heat_breakdown_rewards_resonance_hot_tag_auction_and_two_board():
    rule = lp.load_rule()
    low = {
        "code": "000001", "streak_days": 1, "main_net_wan": 1000.0,
        "net_ratio_pct": 1.0, "seal_amount_yi": 0.1, "first_seal_time": "14:50:00",
        "sw_industry": "轻工制造-家居", "hot_tag": False,
    }
    high = dict(low, code="000002", streak_days=2, main_net_wan=20000.0,
                net_ratio_pct=20.0, seal_amount_yi=2.0, first_seal_time="09:31:00",
                sw_industry="电力设备-电池", hot_tag=True)
    pool = [low, high]
    archive = [dict(low, sw_industry="轻工制造-家居")] + [
        dict(high, sw_industry="电力设备-电池") for _ in range(5)
    ]
    h_low = lp.heat_breakdown(low, pool, archive, {"gap_pct": -1.0}, rule)
    h_high = lp.heat_breakdown(high, pool, archive, {"gap_pct": 4.0}, rule)
    assert h_high["total"] > h_low["total"]
    assert h_high["components"]["board_resonance"] == pytest.approx(20.0)
    assert h_high["components"]["seal_quality"] == pytest.approx(20.0)
    assert h_high["components"]["auction_heat"] == pytest.approx(25.0)
    assert h_high["components"]["hot_tag"] == 5.0
    assert h_high["components"]["streak_stage"] == 10.0
    assert any("东方财富热股" in g for g in h_low["gaps"])
    assert sum(rule["heat_weights"].values()) == 100


class FakeMX:
    configured = True

    def __init__(self, quotes=None, fail=False, screener=None):
        self.quotes = quotes or {}
        self.fail = fail
        self.screener = screener
        self.calls = 0

    def call_tool(self, tool_name, query, extra=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("mx down")
        if tool_name == "mx_comprehensive_finance_data":
            return self.quotes
        return self.screener if self.screener is not None else {"data": []}


def _quote_payload(rows):
    labels = [f"{n}({c}.{'SH' if c.startswith('6') else 'SZ'})" for c, n, *_ in rows]
    items = [
        ["开盘价"] + [f"{r[2]}元" for r in rows],
        ["最新价"] + [f"{r[3]}元" for r in rows],
        ["涨跌幅"] + [f"{r[4]}%" for r in rows],
        ["换手率"] + [f"{r[5]}%" for r in rows],
        ["流通市值"] + [f"{r[6]}亿元" for r in rows],
        ["主力净流入资金"] + [f"{r[7]}万元" for r in rows],
    ]
    return {"data": [{"columns": ["2026-12-28(日)"] + labels, "items": items}]}


def test_pick_top3_heat_rank_and_short_fill(tmp_path, monkeypatch):
    monkeypatch.setattr(lp, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(lp, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(lp, "is_trading_day", lambda compact: True)
    monkeypatch.setattr(lp, "prev_trading_day", lambda compact: "20261225")
    monkeypatch.setattr(lp, "_check_session", lambda kind, now, force: (True, "测试"))
    rows = lp.parse_screener(_screener_payload(), "2026-12-25")
    for i, r in enumerate(rows[:2]):
        r["code"] = ["002733", "000837"][i]
    (tmp_path / "2026-12-25.json").write_text(
        json.dumps({"date": "2026-12-25", "rows": rows}, ensure_ascii=False), encoding="utf-8")

    quotes = _quote_payload([
        ("002733", "雄韬股份", 15.2, 14.9, 3.8, 9.0, 85.0, 8000),
        ("000837", "秦川机床", 14.8, 15.0, 2.6, 8.0, 147.0, 12000),
    ])
    monkeypatch.setattr(lp, "run_intraday_gate",
                        lambda cands, as_of, mode, mx, save_cache: {
                            "status": "passed", "approved": cands, "blocked": [],
                            "note": "测试放行"})
    res = lp.pick_top3("2026-12-28", client=FakeMX(quotes))
    assert res["status"] == "ok" and res["eligible_count"] == 2
    assert len(res["picked"]) == 2  # 不足 3 只不硬凑
    assert res["picked"][0] == "000837"  # 2板+更早封板+更高资金热度
    assert (tmp_path / "pick_20261228.json").exists()
    assert (tmp_path / "涨停股热度三选_20261228.md").exists()


def test_pick_top3_missing_archive_and_gate_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(lp, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(lp, "is_trading_day", lambda compact: True)
    monkeypatch.setattr(lp, "prev_trading_day", lambda compact: "20261225")
    monkeypatch.setattr(lp, "_check_session", lambda kind, now, force: (True, "测试"))
    assert lp.pick_top3("2026-12-28", client=FakeMX())["status"] == "missing_archive"
    (tmp_path / "2026-12-25.json").write_text(
        json.dumps({"date": "2026-12-25", "rows": lp.parse_screener(_screener_payload(), "2026-12-25")[:1]},
                   ensure_ascii=False), encoding="utf-8")
    quotes = _quote_payload([("002733", "雄韬股份", 15.2, 15.5, 3.8, 9.0, 85.0, 8000)])
    monkeypatch.setattr(lp, "run_intraday_gate",
                        lambda cands, as_of, mode, mx, save_cache: {
                            "status": "mx_unavailable", "approved": [], "blocked": cands,
                            "note": "fail-closed"})
    res = lp.pick_top3("2026-12-28", client=FakeMX(quotes), save=False)
    assert res["picked"] == [] and res["gate_status"] == "mx_unavailable"


def test_scheduler_has_two_new_recurring_jobs(monkeypatch):
    keys = {k: (t, kind) for t, k, kind in auction_scheduler.SCHEDULE}
    assert keys["limitup_pick"] == ("09:30", "limitup_pick")
    assert keys["limitup_archive"] == ("15:30", "limitup_archive")
    assert keys["hot_mainline"] == ("15:12", "hot_mainline")
    assert ("15:10", "limitup_archive", "limitup_archive") not in auction_scheduler.SCHEDULE
    monkeypatch.setattr(auction_scheduler, "do_limitup_pick", lambda: "pick ok")
    monkeypatch.setattr(auction_scheduler, "do_limitup_archive", lambda: "archive ok")
    assert auction_scheduler.run_job("limitup_pick") == "pick ok"
    assert auction_scheduler.run_job("limitup_archive") == "archive ok"


def test_rule_config_complete():
    rule = lp.load_rule()
    assert rule["top_n"] == 3
    assert rule["hard_filters"]["streak_days"] == [1, 2]
    assert (rule["hard_filters"]["price_min"], rule["hard_filters"]["price_max"]) == (4.0, 15.0)
    assert sum(rule["heat_weights"].values()) == 100
    assert rule["version"] == "v1.2"
    assert "15:30" in rule["schedule"]["archive"]
    assert "monthly_" in rule["monthly_review"]["json_output"]
    assert "涨停股月度复盘_" in rule["monthly_review"]["markdown_output"]
    assert rule["hot_mainline_integration"]["score_cap"] == 20


def test_build_monthly_review_aggregates_and_idempotent(tmp_path):
    rows_a = lp.parse_screener(_screener_payload(), "2026-12-25")
    rows_b = lp.parse_screener(_screener_payload(), "2026-12-28")
    for day, rows in (("2026-12-25", rows_a), ("2026-12-28", rows_b)):
        (tmp_path / f"{day}.json").write_text(json.dumps({
            "date": day, "generated_at": f"{day} 15:30:00",
            "source": "测试妙想涨停查询", "limit_up_count": len(rows),
            "first_board_count": sum(1 for r in rows if r["streak_days"] == 1),
            "two_board_count": sum(1 for r in rows if r["streak_days"] == 2),
            "next_day_eligible_count": 2, "rows": rows,
        }, ensure_ascii=False), encoding="utf-8")
    res = lp.build_monthly_review("2026-12", archive_dir=tmp_path, output_dir=tmp_path)
    assert res["status"] == "ok" and res["session_days"] == 2 and res["total_limit_up"] == 6
    payload = json.loads((tmp_path / "monthly_2026-12.json").read_text(encoding="utf-8"))
    assert payload["total_first_board"] == 2 and payload["total_two_board"] == 2
    assert payload["total_high_board"] == 2 and payload["total_next_day_eligible"] == 4
    assert [x["code"] for x in payload["top_repeat_codes"][:3]] == ["000837", "002733", "603221"]
    assert all(x["times"] == 2 for x in payload["top_repeat_codes"][:3])
    assert any(x["industry"] == "电池" for x in payload["top_industries"])
    md = (tmp_path / "涨停股月度复盘_2026-12.md").read_text(encoding="utf-8")
    assert "| 2026-12-28 | 3 | 1 | 1 | 1 | 2 |" in md
    assert "月度高频涨停股" in md and "行业涨停家次分布" in md
    assert lp.build_monthly_review("2026-12", archive_dir=tmp_path,
                                   output_dir=tmp_path)["total_limit_up"] == 6


def test_build_archive_refreshes_monthly(tmp_path, monkeypatch):
    monkeypatch.setattr(lp, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(lp, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(lp, "is_trading_day", lambda compact: True)
    monkeypatch.setattr(lp, "_check_session", lambda kind, now, force: (True, "测试"))
    monkeypatch.setattr(lp, "build_profiles_batch", lambda codes, limit=20: {"total": 2, "ok": 2, "failed": 0})
    res = lp.build_archive("2026-12-28", client=FakeMX(screener=_screener_payload()), force=True)
    assert res["status"] == "ok"
    assert res["monthly_session_days"] == 1
    assert (tmp_path / "monthly_2026-12.json").exists()
    assert (tmp_path / "涨停股月度复盘_2026-12.md").exists()
    assert not res.get("monthly_error")


def test_heat_breakdown_hot_mainline_boost_is_capped():
    rule = lp.load_rule()
    row = {
        "code": "002101", "streak_days": 1, "main_net_wan": 1000.0,
        "net_ratio_pct": 2.0, "seal_amount_yi": 0.1, "first_seal_time": "14:50:00",
        "sw_industry": "汽车-汽车零部", "hot_tag": False,
    }
    pool = [row]
    archive = [row]
    base = lp.heat_breakdown(row, pool, archive, {"gap_pct": 1.0}, rule)
    assert base["components"]["board_resonance"] == pytest.approx(4.0)
    ml = {"best_strength": 80, "best_rating": "【核心主线】",
          "plates": [{"name": "汽车零部件", "strength": 80}], "hot_value": 900}
    boosted = lp.heat_breakdown(row, pool, archive, {"gap_pct": 1.0}, rule, mainline=ml)
    assert boosted["components"]["board_resonance"] == pytest.approx(16.0)
    assert boosted["total"] == pytest.approx(base["total"] + 12.0)
    assert "汽车零部件" in boosted["mainline_source"]
    capped = lp.heat_breakdown(row, pool, archive, {"gap_pct": 1.0}, rule,
                               mainline=dict(ml, best_strength=150))
    assert capped["components"]["board_resonance"] == pytest.approx(20.0)
    assert sum(rule["heat_weights"].values()) == 100


def test_pick_top3_includes_hot_mainline_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(lp, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(lp, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(lp, "is_trading_day", lambda compact: True)
    monkeypatch.setattr(lp, "prev_trading_day", lambda compact: "20261225")
    monkeypatch.setattr(lp, "_check_session", lambda kind, now, force: (True, "测试"))
    monkeypatch.setattr(lp, "load_hot_mainline_snapshot", lambda date: {
        "date": date, "generated_at": "2026-12-25 15:12:00", "mainline_count": 1,
        "source": {"limitup": "东财涨停池", "boards": "东财板块", "themes": "东财题材"},
        "data_gaps": [],
        "xu_plates": [{"name": "电池", "strength": 80, "rating": "【核心主线】", "total": 10}],
        "stock_mainline": {"002733": {"best_strength": 80, "best_rating": "【核心主线】",
                                      "plates": [{"name": "电池", "strength": 80}],
                                      "hot_value": 750}},
    })
    rows = lp.parse_screener(_screener_payload(), "2026-12-25")[:1]
    (tmp_path / "2026-12-25.json").write_text(
        json.dumps({"date": "2026-12-25", "rows": rows}, ensure_ascii=False), encoding="utf-8")
    quotes = _quote_payload([("002733", "雄韬股份", 15.2, 14.9, 3.8, 9.0, 85.0, 8000)])
    monkeypatch.setattr(lp, "run_intraday_gate",
                        lambda cands, as_of, mode, mx, save_cache: {
                            "status": "passed", "approved": cands, "blocked": [],
                            "note": "测试放行"})
    res = lp.pick_top3("2026-12-28", client=FakeMX(quotes))
    assert res["status"] == "ok"
    report = (tmp_path / "涨停股热度三选_20261228.md").read_text(encoding="utf-8")
    assert "热点主线参照（2026-12-25 收盘时点）" in report
    assert "主线强度" in report
    assert "电池" in report
