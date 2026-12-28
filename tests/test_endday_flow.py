"""尾盘资金主线 + N 字结构选股单测：前置总池、板块/个股资金、N 字结构、风控与 fail-closed。"""
import json

import pytest

from src.strategy import endday_flow as ef
from src.strategy import intraday_picks as ip


def _patch_active_pool(monkeypatch, codes):
    """尾盘选股已硬限制在核对清单【保留参与尾盘选股】标的内，为测试注入池快照与清单。"""
    import src.strategy.active_pool_checklist as apc
    import src.strategy.active_stock_pool as asp

    monkeypatch.setattr(asp, "load_pool", lambda as_of=None: {
        "as_of": "2026-12-28", "generated_at": "2026-12-28 15:40:00",
        "codes": [c for c, _ in codes],
        "profiles": [{"code": c, "name": n, "primary_tag": "成功涨停"} for c, n in codes],
        "success_limit_up_count": len(codes), "broken_try_count": 0,
    })
    monkeypatch.setattr(apc, "load_checklist", lambda as_of=None: {
        "as_of": "2026-12-28", "generated_at": "2026-12-28 15:40:00",
        "pool_size": len(codes), "retained_count": len(codes),
        "retained_codes": [c for c, _ in codes], "leaders": {}, "rows": [],
    })


class FakeMX:
    configured = True

    def __init__(self, sector=None, stock=None, notice=None, news=None, fail=False):
        self.sector, self.stock, self.notice, self.news, self.fail = sector, stock, notice, news, fail
        self.calls = 0
        self.queries = []

    def call_tool(self, tool_name, query, extra=None):
        self.calls += 1
        self.queries.append((tool_name, query))
        if self.fail:
            raise RuntimeError("妙想连接失败")
        if tool_name == "mx_stocks_screener":
            return self.sector or {}
        if tool_name == "mx_comprehensive_finance_data":
            return self.stock or {}
        if tool_name == "mx_finance_search_notice":
            return self.notice or {}
        if tool_name == "mx_finance_search_news":
            return self.news or {}
        return {}


def _sector_payload(rows):
    """rows: [(code, name, net_yi, amount_yi, pct)]"""
    return {"data": [{"columns": ["序号", "板块代码", "板块名称", "板块类型", "主力净额-2026.12.28",
                                  "成交量-2026.12.28", "涨跌幅(%)-2026.12.28"],
                      "items": [[str(i), c, n, "申万二级行业", f"{net}亿", f"{amt}亿", f"{pct}%"]
                                for i, (c, n, net, amt, pct) in enumerate(rows, start=1)]}]}


def _stock_payload(rows):
    """rows: [(code, name, last, high, low, pct, turnover, mv_yi, amount_yi, main_yi, elg_yi, lg_yi, sm_yi)]"""
    labels = [f"{n}({c}.{'SH' if c.startswith('6') else 'SZ'})" for c, n, *_ in rows]
    items = [
        ["最新价"] + [f"{r[2]}元" for r in rows],
        ["最高价"] + [f"{r[3]}元" for r in rows],
        ["最低价"] + [f"{r[4]}元" for r in rows],
        ["涨跌幅"] + [f"{r[5]}%" for r in rows],
        ["换手率"] + [f"{r[6]}%" for r in rows],
        ["流通市值"] + [f"{r[7]}亿元" for r in rows],
        ["成交额"] + [f"{r[8]}亿元" for r in rows],
        ["主力净流入资金"] + [f"{r[9]}亿元" for r in rows],
        ["超大单净流入资金"] + [f"{r[10]}亿元" for r in rows],
        ["大单净流入资金"] + [f"{r[11]}亿元" for r in rows],
        ["小单净流入资金"] + [f"{r[12]}亿元" for r in rows],
    ]
    return {"data": [{"columns": ["2026-12-28(日)"] + labels, "items": items}]}


def test_pre_pool_filters_board_st_sector_price_and_mv():
    ok, reasons = ef.check_pre_pool("600868", "梅雁吉祥", "电力", 8.5, 50.0)
    assert ok and not reasons
    assert not ef.check_pre_pool("300340", "科恒股份", "电池", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("688001", "科创股", "半导体", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("830799", "北交股", "软件", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("600001", "*ST测试", "综合", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("600002", "S未股改", "综合", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("600003", "某银行", "银行", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("600004", "某农业", "种植业", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("600005", "某食品", "食品加工", 8.5, 50.0)[0]
    assert not ef.check_pre_pool("600006", "贵票", "软件", 18.0, 50.0)[0]
    assert not ef.check_pre_pool("600007", "大票", "软件", 8.5, 260.0)[0]


def test_select_mainline_sectors_scores_and_excludes_outflow():
    live = _sector_payload([
        ("801054", "小金属", 9.4, 200, 0.7),
        ("801104", "软件开发", 8.9, 300, -0.2),
        ("801790", "煤炭", -3.0, 100, -1.0),
        ("801800", "半导体", 1.0, 400, 0.1),
    ])
    rows = ef._parse_sector_table(live)
    assert rows[0]["main_net_wan"] == pytest.approx(94000.0)
    cached = {"boards": {
        "小金属": {"history": [{"date": "20261224", "net_amount": 30000.0},
                               {"date": "20261225", "net_amount": 50000.0}]},
        "软件开发": {"history": [{"date": "20261224", "net_amount": 40000.0},
                                 {"date": "20261225", "net_amount": 60000.0}]},
    }}
    res = ef.select_mainline_sectors(rows, cached, top_rank=20, min_consec=2,
                                     amount_by_board={"小金属": 2000000.0, "软件开发": 3000000.0})
    names = [s["name"] for s in res["mainlines"]]
    assert "小金属" in names and "软件开发" in names
    assert "煤炭" not in names
    top = next(s for s in res["mainlines"] if s["name"] == "小金属")
    assert top["consecutive_days"] == 3  # 历史 2 日 + 当日
    assert top["net_ratio"] == pytest.approx(9.4 / 200, abs=1e-4)
    assert top["denom_basis"] == "板块成分日线成交额"
    assert top["score"] > 0
    # 前日正、当日转负 -> 资金兑现排除
    outflow = ef.select_mainline_sectors(
        ef._parse_sector_table(_sector_payload([("801054", "小金属", -1.0, 200, -0.5)])),
        cached, top_rank=20)
    assert "小金属" not in [s["name"] for s in outflow["mainlines"]]
    assert any("资金兑现" in s.get("reject_reason", "") for s in outflow["excluded"])


def test_sector_volume_column_not_used_as_amount_denominator():
    """妙想板块表「成交量」列非成交额，不可当作净额占比分母（否则出现 >100% 假占比）。"""
    rows = ef._parse_sector_table(_sector_payload([("801054", "小金属", 9.4, 6.67, 0.7)]))
    assert rows[0]["amount_wan"] is None and rows[0]["volume_field"] == pytest.approx(6.67e8)
    res = ef.select_mainline_sectors(rows, None, amount_by_board={"小金属": 2000000.0})
    assert res["mainlines"][0]["net_ratio"] == pytest.approx(9.4 / 200, abs=1e-4)


def test_evaluate_stock_fund_l2_and_fake_inflow():
    mx = {"main_net_wan": 12000.0, "elg_net_wan": 8000.0, "lg_net_wan": 4000.0,
          "sm_net_wan": -3000.0, "main_net_5d_wan": 20000.0}
    res = ef.evaluate_stock_fund(mx, 200000.0, [-1000.0, 3000.0, 5000.0])
    assert res["passed"] and res["l2_mode"] == "L2 超大单+大单"
    assert res["main_net_ratio"] == pytest.approx(0.06)
    assert res["consecutive_days"] == 3
    # 假流入：占比过低
    bad = ef.evaluate_stock_fund({"main_net_wan": 100.0}, 200000.0, [])
    assert not bad["passed"] and any("假流入" in x for x in bad["fails"])
    # L2 字段缺失 -> 大单近似替代
    approx = ef.evaluate_stock_fund({"lg_net_wan": 5000.0}, 100000.0, [])
    assert approx["passed"] and "近似替代" in approx["l2_mode"]


def _n_shape_series():
    """构造 N 字结构：缓涨 -> 5 日回调 9.5% -> 5 日回升 7.9%，MA5 上穿 MA20。"""
    closes = [10.0] * 20
    closes += [10.0 + 0.1 * i for i in range(1, 6)]      # 高点 10.5
    closes += [10.5 - 0.2 * i for i in range(1, 6)]      # 低点 9.5（-9.5%）
    closes += [9.5 + 0.15 * i for i in range(1, 6)]      # 回升至 10.25（+7.9%）
    volumes = [900.0] * 25 + [600.0] * 5 + [1400.0] * 5
    highs = [c * 1.02 for c in closes]
    lows = [c * 0.98 for c in closes]
    last = closes[-1]
    return closes, highs, lows, volumes, last


def test_compute_n_shape_pass_and_reject_overheated():
    closes, highs, lows, vols, last = _n_shape_series()
    ok = ef.compute_n_shape(closes, highs, lows, vols, last, 3.0, 1.8)
    assert ok["passed"], ok["fails"]
    assert ok["ma5_gt_ma20"] and ok["support_ok"]
    assert 8 <= ok["pullback_pct"] <= 25
    assert ok["pullback_days"] == 5
    assert 3 <= ok["rebound_pct"] <= 10
    hot = ef.compute_n_shape(closes, highs, lows, vols, last, 8.5, 1.8)
    assert not hot["passed"] and any("> 8" in f for f in hot["fails"])
    broken = ef.compute_n_shape(closes, highs, lows, vols, 8.5, 3.0, 1.8)
    assert not broken["passed"]


def test_simulate_exit_stop_loss_and_take_profit():
    bars = [{"high": 10.2, "low": 9.4, "close": 9.5},
            {"high": 11.5, "low": 10.4, "close": 10.9},
            {"high": 10.8, "low": 10.2, "close": 10.3}]
    stop = ef.simulate_exit(10.0, bars)
    assert stop["realized_pct"] == -5.0 and "止损" in stop["exit_reason"]
    tp = ef.simulate_exit(10.0, [{"high": 10.6, "low": 10.0, "close": 10.5},
                                 {"high": 11.5, "low": 10.8, "close": 11.0},
                                 {"high": 11.0, "low": 10.5, "close": 10.6}])
    assert tp["half_tp1"] and tp["realized_pct"] > 0


def test_pick_endday_flow_mx_fail_closed(monkeypatch):
    monkeypatch.setattr(ef, "_fetch_hist_main_nets", lambda *a, **k: [])
    res = ef.pick_endday_flow("20261228", client=FakeMX(fail=True), save_cache=False)
    assert res["results"] == []
    assert res["final_gate"]["status"] == "mx_unavailable"


def test_pick_endday_flow_caps_3_and_writes_archive(monkeypatch, tmp_path):
    monkeypatch.setattr(ef, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(ef, "_fetch_hist_main_nets", lambda *a, **k: [3000.0, 4000.0])
    monkeypatch.setattr(ef, "_detect_hat_bonus", lambda *a, **k: (0.0, ""))
    codes = [("600868", "梅雁吉祥"), ("002012", "凯恩股份"), ("002235", "安妮股份"),
             ("603138", "海量数据"), ("600152", "维科技术")]
    _patch_active_pool(monkeypatch, codes)
    raw = {"provider": "tdx", "degraded": False, "hard_match_total": 5,
           "candidate_total": 5, "notes": [], "results": [
               {"code": c, "name": n, "price": 10.4, "change": 3.0, "turnover": 5.0,
                "volume_ratio": 1.8, "float_mv": 40.0, "sector": "小金属"}
               for c, n in codes]}
    monkeypatch.setattr("src.strategy.endday_picker.pick_endday_stocks", lambda top_n=5: raw)
    monkeypatch.setattr(ef, "build_code_to_boards",
                        lambda: {c: ["小金属"] for c, _ in codes})
    monkeypatch.setattr(ef, "_sector_amount_by_board", lambda x: {"小金属": 200000.0})
    monkeypatch.setattr(ef, "load_sector_funds_cache", lambda d: {"boards": {}})
    monkeypatch.setattr(ef, "_load_history", lambda *a, **k: _n_shape_series()[:4])
    import src.strategy.mainline_intel as mi
    monkeypatch.setattr(mi, "up_ratio_of", lambda d: None)  # 隔离本地日线缓存，固定无上涨占比口径
    sector = _sector_payload([("801054", "小金属", 9.4, 200, 0.7)])
    stock = _stock_payload([(c, n, 10.4, 10.6, 10.2, 3.0, 5.0, 40.0, 20.0,
                             1.2 - 0.12 * i, 0.8 - 0.08 * i, 0.4 - 0.04 * i, -0.3)
                            for i, (c, n) in enumerate(codes)])
    res = ef.pick_endday_flow("20261228", top_n=3, client=FakeMX(sector=sector, stock=stock),
                              save_cache=True)
    assert len(res["results"]) == 3
    assert result_codes(res) == ["600868", "002012", "002235"]
    arch = json.loads((tmp_path / "archive_20261228.json").read_text(encoding="utf-8"))
    assert len(arch["picks"]) == 3
    assert arch["picks"][0]["sector_main_net_wan"] is not None
    assert arch["picks"][0]["main_net_ratio"] is not None
    report = ef.render_report(res)
    assert "板块资金得分" in report and "N 字结构参数" in report and "不构成投资建议" in report


def result_codes(res):
    return [r["code"] for r in res["results"]]
