"""盘中双时点推票单测：09:27 一进二竞价 / 14:30 尾盘，板别白名单与 fail-closed。"""
import pytest

from src.strategy import intraday_picks as ip
from src.strategy import mx_final_gate as gate


class FakeMX:
    configured = True

    def __init__(self, quote=None, notice=None, news=None, fail=False):
        self.quote, self.notice, self.news, self.fail = quote, notice, news, fail
        self.calls = 0

    def call_tool(self, tool_name, query, extra=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("妙想连接失败")
        if tool_name == "mx_comprehensive_finance_data":
            return self.quote or {}
        if tool_name == "mx_finance_search_notice":
            return self.notice or {}
        if tool_name == "mx_finance_search_news":
            return self.news or {}
        return {}


def _quote_payload(rows):
    """rows: [(code, name, open, last, pct, turnover, mv)] → 结构 C 横向行情表。"""
    labels = [(f"{n}({c}.{'SH' if c.startswith('6') else 'SZ'})") for c, n, *_ in rows]
    items = [
        ["开盘价"] + [f"{r[2]}元" for r in rows],
        ["最新价"] + [f"{r[3]}元" for r in rows],
        ["涨跌幅"] + [f"{r[4]}%" for r in rows],
        ["换手率"] + [f"{r[5]}%" for r in rows],
        ["流通市值"] + [f"{r[6]}亿元" for r in rows],
    ]
    return {"data": [{"columns": ["2026-12-28(日)"] + labels, "items": items}]}


def _candidate(code, name, price=10.4, change=4.0, turnover=5.0, mv=30.0, open_px=10.4):
    return {"code": code, "name": name, "price": price, "open": open_px,
            "change": change, "turnover": turnover, "float_mv_yi": mv}


def test_parse_mx_quotes_supports_intraday_fields():
    p = _quote_payload([("600868", "梅雁吉祥", 10.4, 10.4, 4.0, 5.5, 30.0)])
    rec = gate.parse_mx_quotes(p)["600868"]
    assert rec["open"] == 10.4
    assert rec["last"] == 10.4
    assert rec["pct_chg"] == 4.0
    assert rec["float_mv_yi"] == pytest.approx(30.0, abs=0.01)


def test_check_intraday_quote_blocks_missing_open_and_conflict():
    row = _candidate("600868", "梅雁吉祥")
    mx = {"name": "梅雁吉祥", "last": 10.4, "pct_chg": 4.0, "open": 10.4}
    assert ip.check_intraday_quote(row, mx, ip.BID_MODE) == ([], [])
    no_open = {k: v for k, v in mx.items() if k != "open"}
    blocks, _ = ip.check_intraday_quote(row, no_open, ip.BID_MODE)
    assert any("竞价开盘价未覆盖" in b for b in blocks)
    wrong_name = dict(mx, name="其他股票")
    blocks, _ = ip.check_intraday_quote(row, wrong_name, ip.ENDDAY_MODE)
    assert any("名称不一致" in b for b in blocks)


def test_run_intraday_gate_board_whitelist_and_fail_closed():
    rows = [_candidate("600868", "梅雁吉祥"), _candidate("300340", "科恒股份"),
            _candidate("688001", "科创股"), _candidate("430047", "北交股"),
            _candidate("002012", "凯恩股份")]
    mx = FakeMX(quote=_quote_payload([("600868", "梅雁吉祥", 10.4, 10.4, 4.0, 5.5, 30.0),
                                      ("002012", "凯恩股份", 10.4, 10.4, 4.0, 5.5, 30.0)]))
    g = ip.run_intraday_gate(rows, "20261228", ip.BID_MODE, mx, save_cache=False)
    assert [r["code"] for r in g["approved"]] == ["600868", "002012"]
    assert g["board_rejected"] == 3
    assert all(b["reasons"][0].startswith("板别不符") for b in g["blocked"])

    failed = ip.run_intraday_gate(rows[:1], "20261228", ip.BID_MODE, FakeMX(fail=True), save_cache=False)
    assert failed["status"] == "mx_unavailable"
    assert failed["approved"] == []
    assert len(failed["blocked"]) == 1


def test_run_intraday_gate_blocks_notice_risk_and_keeps_order():
    rows = [_candidate("600868", "梅雁吉祥"), _candidate("002012", "凯恩股份")]
    quote = _quote_payload([("600868", "梅雁吉祥", 10.4, 10.4, 4.0, 5.5, 30.0),
                            ("002012", "凯恩股份", 10.4, 10.4, 4.0, 5.5, 30.0)])
    notice = {"data": [{"columns": ["标题", "摘要", "日期", "代码", "链接"], "items": [
        ["凯恩股份:股票交易异常波动公告", "说明", "2026-12-27", "002012", "http://x"],
    ]}]}
    g = ip.run_intraday_gate(rows, "20261228", ip.BID_MODE,
                             FakeMX(quote=quote, notice=notice), save_cache=False)
    assert [r["code"] for r in g["approved"]] == ["600868"]
    assert any("异常波动" in r for r in g["blocked"][0]["reasons"])


def test_pick_one_into_two_bid_filters_bid_gap_and_never_pads(monkeypatch):
    pool = [{"code": "600868", "name": "梅雁吉祥"}, {"code": "002012", "name": "凯恩股份"},
            {"code": "002235", "name": "安妮股份"}, {"code": "603138", "name": "海量数据"}]
    monkeypatch.setattr(ip, "load_bid_pool", lambda as_of, pool_date=None: (pool, {}, "20261225"))
    # 昨收=10.0：高开分别 +4%、+1%、+9%、-2%，仅 +4% 合格
    quote = _quote_payload([("600868", "梅雁吉祥", 10.4, 10.6, 6.0, 5.5, 30.0),
                            ("002012", "凯恩股份", 10.1, 10.2, 2.0, 5.5, 30.0),
                            ("002235", "安妮股份", 10.9, 11.0, 10.0, 5.5, 30.0),
                            ("603138", "海量数据", 9.8, 9.9, -1.0, 5.5, 30.0)])
    res = ip.pick_one_into_two_bid("20261228", top_n=3, client=FakeMX(quote=quote), save_cache=False)
    assert [r["code"] for r in res["results"]] == ["600868"]
    assert "不硬凑" in res["note"]
    assert res["data_gaps"]


def test_pick_one_into_two_bid_fail_closed_on_mx_error(monkeypatch):
    monkeypatch.setattr(ip, "load_bid_pool", lambda as_of, pool_date=None: (
        [{"code": "600868", "name": "梅雁吉祥"}], {}, "20261225"))
    res = ip.pick_one_into_two_bid("20261228", top_n=3, client=FakeMX(fail=True), save_cache=False)
    assert res["results"] == []
    assert res["final_gate"]["status"] == "mx_unavailable"


def test_pick_endday_delegates_to_fund_flow(monkeypatch):
    """14:30 尾盘已切换为「板块资金主线 + N 字结构 + 妙想终审」链路。"""
    from src.strategy import endday_flow
    captured = {}

    def fake_flow(as_of, top_n=3, client=None, save_cache=True):
        captured.update({"as_of": as_of, "top_n": top_n, "client": client, "save_cache": save_cache})
        return {"mode": ip.ENDDAY_MODE, "mode_label": ip.MODE_LABELS[ip.ENDDAY_MODE],
                "as_of": as_of, "results": [], "final_gate": {"approved": [], "blocked": []}}

    monkeypatch.setattr(endday_flow, "pick_endday_flow", fake_flow)
    cli = FakeMX()
    res = ip.pick_endday("20261228", top_n=3, client=cli, save_cache=False)
    assert captured == {"as_of": "20261228", "top_n": 3, "client": cli, "save_cache": False}
    assert res["results"] == []
