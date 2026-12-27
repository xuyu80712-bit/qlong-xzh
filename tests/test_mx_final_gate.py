"""妙想互查·最后一道关口单测（纯函数与 fail-closed 行为）。"""
import json

import pytest
from fastapi.testclient import TestClient

from src.services import api
from src.strategy import mx_final_gate as gate


class FakeMX:
    """离线假妙想客户端，按 query 返回预设 payload。"""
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


def _row(code, name, close=10.0, pct=10.0, turnover=5.0, mv=30.0, kind="10%板"):
    return {"code": code, "name": name, "close": close, "pct_chg": pct,
            "turnover": turnover, "float_mv_yi": mv, "limit_kind": kind,
            "seal_grade": "较强"}


def _pick(rows):
    return {"rule_name": "次日4%候选", "as_of": "20261225", "results": rows,
            "pick_total": len(rows), "market_regime": {"regime_label": "弱势"}}


def _quote_payload(codes, close=10.0, pct=10.0, turnover=5.0, mv=30.0, main="1.2亿元"):
    def _suffix(c):
        if c.startswith("6"):
            return "SH"
        if c.startswith(("4", "8", "920")):
            return "BJ"
        return "SZ"
    labels = [(f"{n}({c}.{_suffix(c)})") for c, n in codes]
    return {"data": [
        {"columns": ["流通市值", "2026-12-25"], "items": [[lb, f"{mv}亿元"] for lb in labels]},
        {"columns": ["(区间)主力净流入资金", "2026-12-25"], "items": [[lb, main] for lb in labels]},
        {"columns": ["2026-12-25(日)"] + labels, "items": [
            ["涨跌幅"] + [f"{pct}%"] * len(labels),
            ["收盘价"] + [f"{close}元"] * len(labels),
            ["换手率"] + [f"{turnover}%"] * len(labels),
        ]},
    ]}


def test_parse_mx_quotes_three_layouts():
    p = _quote_payload([("600868", "梅雁吉祥")], close=2.63, pct=10.04, turnover=6.66, mv=49.9213)
    rec = gate.parse_mx_quotes(p)["600868"]
    assert rec["close"] == 2.63
    assert rec["pct_chg"] == 10.04
    assert rec["turnover"] == 6.66
    assert rec["float_mv_yi"] == pytest.approx(49.9213, abs=0.01)
    assert rec["main_net_wan"] == pytest.approx(12000, abs=1)
    # 单只横向结构
    single = {"data": [{"columns": ["梅雁吉祥(600868.SH)", "2026-12-25"],
                        "items": [["收盘价", "2.63元"], ["涨跌幅", "10.04%"]]}]}
    assert gate.parse_mx_quotes(single)["600868"]["close"] == 2.63


def test_check_quote_consistency_ok_and_conflicts():
    row = _row("600868", "梅雁吉祥")
    mx = {"name": "梅雁吉祥", "close": 10.0, "pct_chg": 10.0, "turnover": 5.0,
          "float_mv_yi": 30.0, "main_net_wan": 12000}
    blocks, notes = gate.check_quote_consistency(row, mx)
    assert blocks == [] and "主力净流入" in notes[0]
    assert gate.check_quote_consistency(row, None)[0][0].startswith("妙想行情未覆盖")
    bad = dict(mx, name="别的股票", close=10.3, pct_chg=9.0, turnover=8.0, float_mv_yi=40.0)
    blocks, _ = gate.check_quote_consistency(row, bad)
    assert len(blocks) == 5
    near_limit = dict(mx, pct_chg=9.74)
    assert any("涨停口径冲突" in b for b in gate.check_quote_consistency(row, near_limit)[0])
    outflow = dict(mx, main_net_wan=-5000)
    assert any("净流出" in n for n in gate.check_quote_consistency(row, outflow)[1])


def test_parse_risk_items_blocks_real_notice_and_filters_boilerplate():
    notice = {"data": [{"items": [
        ["东方嘉盛:股票交易异常波动公告", "公司基本面未发生重大变化，不存在应披露而未披露的重大事项",
         "2026-12-26 00:20:06", "", "https://pdf.dfcfw.com/x.PDF", "AN1", "NOTICE", "L1"],
        ["格尔软件:格尔软件股份有限公司会计师事务所选聘制度", "近三年不存在立案调查、行政处罚情形",
         "2026-12-25 00:15:42", "", "https://pdf.dfcfw.com/y.PDF", "AN2", "NOTICE", "L1"],
        ["其他公司:股票交易异常波动公告", "与候选无关", "2026-12-26 00:20:06", "", "", "AN3", "NOTICE", "L1"],
        ["东方嘉盛:股票交易异常波动公告", "重复片段", "2026-12-26 00:20:06", "", "", "AN1_1", "NOTICE", "L1"],
    ]}]}
    cands = [_row("002889", "东方嘉盛"), _row("603232", "格尔软件")]
    ev = gate.parse_risk_items(notice, cands, "20261225", "东方财富公告", "notice")
    blocked = [x for x in ev if x["level"] == "BLOCK"]
    assert len(blocked) == 1 and blocked[0]["code"] == "002889"
    assert "异常波动公告" in blocked[0]["hard_hits"]


def test_parse_risk_items_news_strict_attribution_and_window():
    news = {"data": [{"items": [
        ["业绩预告巨幅变脸，南都电源收到立案告知_上市公司_王金龙_安妮股份", "安妮股份为标签词",
         "2026-12-18 11:20:00", "", "https://sohu.com/a", "NW1", "NEWS", "L2"],
        ["安妮股份：收到证监会立案调查通知书", "公司于近日收到立案调查通知",
         "2026-12-25 11:20:00", "", "https://eeo.com.cn/a", "NW2", "NEWS", "L2"],
        ["安妮股份：收到立案调查通知书（旧闻）", "历史公告",
         "2026-10-01 11:20:00", "", "", "NW3", "NEWS", "L2"],
    ]}]}
    ev = gate.parse_risk_items(news, [_row("002235", "安妮股份")], "20261225", "东方财富资讯", "news")
    assert len(ev) == 1 and ev[0]["level"] == "BLOCK" and "立案调查" in ev[0]["hard_hits"]


def test_check_local_negatives(tmp_path):
    p = tmp_path / "stock_news.json"
    p.write_text(json.dumps([
        {"date": "20261224", "negatives": [{"标题": "600868 梅雁吉祥 收到警示函"}]},
        {"date": "20261001", "negatives": [{"标题": "002889 东方嘉盛 旧利空"}]},
    ], ensure_ascii=False), encoding="utf-8")
    out = gate.check_local_negatives([_row("600868", "梅雁吉祥"), _row("002889", "东方嘉盛")],
                                     "20261225", p)
    assert len(out) == 1 and out[0]["code"] == "600868"


def test_run_final_gate_approves_clean_and_blocks_risk(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "GATE_DIR", tmp_path)
    monkeypatch.setattr(gate, "STOCK_NEWS_PATH", tmp_path / "none.json")
    clean = _row("600868", "梅雁吉祥")
    risky = _row("002889", "东方嘉盛")
    notice = {"data": [{"items": [
        ["东方嘉盛:股票交易异常波动公告", "", "2026-12-26 00:20:06", "", "https://x", "AN1", "NOTICE", "L1"]]}]}
    client = FakeMX(quote=_quote_payload([("600868", "梅雁吉祥"), ("002889", "东方嘉盛")]),
                    notice=notice)
    res = gate.run_final_gate(_pick([clean, risky]), as_of="20261225", client=client)
    g = res["final_gate"]
    assert [r["code"] for r in res["results"]] == ["600868"]
    assert [b["code"] for b in g["blocked"]] == ["002889"]
    assert res["pre_gate_total"] == 2 and res["pick_total"] == 1
    assert g["status"] == "passed" and g["mx_calls"] > 0
    assert (tmp_path / "gate_20261225.json").exists()
    assert "免责声明" in gate.render_review(res)


def test_run_final_gate_fail_closed_on_mx_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "GATE_DIR", tmp_path)
    res = gate.run_final_gate(_pick([_row("600868", "梅雁吉祥")]), as_of="20261225",
                              client=FakeMX(fail=True))
    assert res["results"] == [] and res["final_gate"]["status"] == "mx_unavailable"
    assert "未核实不推荐" in res["final_gate"]["blocked"][0]["reasons"][0]
    unconfigured = FakeMX()
    unconfigured.configured = False
    res2 = gate.run_final_gate(_pick([_row("600868", "梅雁吉祥")]), as_of="20261225",
                               client=unconfigured)
    assert res2["final_gate"]["status"] == "mx_unavailable"
    res3 = gate.run_final_gate(_pick([_row("600868", "梅雁吉祥")]), as_of="20261225",
                               with_mx=False)
    assert res3["final_gate"]["status"] == "disabled"
    assert len(res3["results"]) == 1


def test_board_whitelist_excludes_chinext_star_and_bse(tmp_path, monkeypatch):
    assert gate.board_of("300340") == "创业板"
    assert gate.board_of("301001") == "创业板"
    assert gate.board_of("688815") == "科创板"
    assert gate.board_of("430047") == "北交所"
    assert gate.board_of("830799") == "北交所"
    assert gate.board_of("920001") == "北交所"
    assert gate.board_of("920001.BJ") == "北交所"
    assert gate.board_of("600868") == "沪深主板"
    assert gate.board_of("002235") == "沪深主板"
    assert gate.check_board("600868") is None
    assert "板别不符" in gate.check_board("300340")
    assert "北交所" in gate.check_board("430047")
    assert "4/8/920" in gate.check_board("920001")

    monkeypatch.setattr(gate, "GATE_DIR", tmp_path)
    monkeypatch.setattr(gate, "STOCK_NEWS_PATH", tmp_path / "none.json")
    rows = [_row("600868", "梅雁吉祥"), _row("300340", "科恒股份"),
            _row("688815", "N羲禾"), _row("430047", "诺思兰德"),
            _row("830799", "艾融软件"), _row("920001", "北交所测试"),
            _row("002235", "安妮股份")]
    client = FakeMX(quote=_quote_payload([(r["code"], r["name"]) for r in rows], pct=10.0))
    res = gate.run_final_gate(_pick(rows), as_of="20261225", client=client)
    g = res["final_gate"]
    assert [r["code"] for r in res["results"]] == ["600868", "002235"]
    assert [b["code"] for b in g["blocked"]] == ["300340", "688815", "430047", "830799", "920001"]
    assert all("板别不符" in b["reasons"][0] for b in g["blocked"])
    assert all("北交所" in b["reasons"][0] for b in g["blocked"][2:])
    assert g["board_rejected"] == 5
    assert "4/8/920" in gate.render_review(res)

    # 研究对照关闭互查时，板别白名单依然生效
    res2 = gate.run_final_gate(_pick(rows), as_of="20261225", with_mx=False)
    assert [r["code"] for r in res2["results"]] == ["600868", "002235"]
    assert [b["code"] for b in res2["final_gate"]["blocked"]] == [
        "300340", "688815", "430047", "830799", "920001"]


def test_notice_query_per_stock_avoids_truncation(tmp_path, monkeypatch):
    """模拟妙想单次只返回 1 条公告：合并查询必然漏报，逐只查询须全部拦截。"""
    monkeypatch.setattr(gate, "GATE_DIR", tmp_path)
    monkeypatch.setattr(gate, "STOCK_NEWS_PATH", tmp_path / "none.json")
    rows = [_row("600579", "中化装备"), _row("600293", "三峡新材"),
            _row("000985", "大庆华科"), _row("600868", "梅雁吉祥")]

    class LimitMX(FakeMX):
        def call_tool(self, tool_name, query, extra=None):
            self.calls += 1
            if tool_name == "mx_comprehensive_finance_data":
                return _quote_payload([(r["code"], r["name"]) for r in rows])
            if tool_name == "mx_finance_search_notice":
                for r in rows[:3]:
                    if r["code"] in query:
                        return {"data": [{"items": [[
                            f"{r['name']}:股票交易异常波动公告", "",
                            "2026-12-26 00:20:06", "", "https://x",
                            "AN" + r["code"], "NOTICE", "L1"]]}]}
                return {}
            return {}

    client = LimitMX()
    res = gate.run_final_gate(_pick(rows), as_of="20261225", client=client)
    assert [r["code"] for r in res["results"]] == ["600868"]
    assert [b["code"] for b in res["final_gate"]["blocked"]] == ["600579", "600293", "000985"]
    assert client.calls >= 1 + len(rows)


def test_api_final_gate_readonly_endpoint():
    c = TestClient(api.app)
    r = c.get("/api/gain4-pick/final-gate?as_of=20261225")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] in ("passed", "blocked_all")
    assert len(d["approved"]) + len(d["blocked"]) == d["quote_checked"]
    assert c.get("/api/gain4-pick/final-gate?as_of=bad").status_code == 400
    assert c.post("/api/tools/call", json={"name": "mx_final_gate",
                                          "arguments": {"as_of": "20261225"}}).status_code == 200
