"""个股档案解析与接口测试（纯函数 + 打桩，不依赖外部行情服务）"""
import json
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.data import stock_profile
from src.services import api


SAMPLE_QUOTE = {
    "HQInfo": {
        "HQDate": "20261224", "HQTime": "153001", "Now": 10.93, "Close": 10.44,
        "Open": 10.62, "MaxP": 11.26, "MinP": 10.49, "Volume": "804485",
        "Amount": 882925376, "HSL": 8.74165821, "LB": 1.4871527, "Average": 10.975,
    },
    "ExtInfo": {
        "ZTPrice": 11.48, "DTPrice": 9.4, "ZGB": 92028.8828, "LTGB": 92028.8828,
        "MGSY": 0.25, "MGJZC": 4.089, "股息率": 1.44, "ZSZ": 10058757100,
        "SYL": 32.9436302, "BelongHY": "82603", "FreeLtgb": 62596.1797,
        "BelongRZRQ": 1, "BelongHGTAG": 1,
    },
    "CwInfo": {
        "ZGB": 92028.8828, "LTGB": 92028.8828, "GXRQ": "20261031", "Start": "20171128",
        "ZZC": 978389.875, "JZC": 394498.062, "YYSR": 222592.406,
        "YYCB": 164103.469, "YYLR": 27154.1309, "JLY": 22899.9297,
        "JYXJL": 12125.4502, "GDRS": 66440, "IPOPrice": 22.39,
    },
}


@pytest.mark.parametrize("code,expected", [
    ("600519", "1"), ("603809", "1"), ("000001", "0"),
    ("300750", "0"), ("920906", "2"), ("830001", "2"),
])
def test_setcode_of(code, expected):
    assert stock_profile.setcode_of(code) == expected


@pytest.mark.parametrize("code,expected", [
    ("600519", "沪深主板"), ("688272", "科创板"), ("301229", "创业板"),
    ("920906", "北交所/老三板"), ("200011", "B股"),
])
def test_segment_of(code, expected):
    assert stock_profile.segment_of(code) == expected


def test_parse_quote_payload_fields_and_ratios():
    d = stock_profile.parse_quote_payload(SAMPLE_QUOTE)
    assert d["quote"]["as_of"] == "2026-12-24"
    assert d["quote"]["time"] == "15:30:01"
    assert d["quote"]["price"] == 10.93
    assert d["quote"]["change_pct"] == 4.69
    assert d["quote"]["turnover_rate"] == pytest.approx(8.74165821)
    assert d["quote"]["volume_ratio"] == pytest.approx(1.4871527)
    assert d["valuation"]["pe"] == pytest.approx(32.9436302)
    assert d["valuation"]["pb"] == pytest.approx(2.67, abs=0.01)
    assert d["valuation"]["total_mv"] == 10058757100.0
    assert d["valuation"]["circ_mv"] == pytest.approx(92028.8828 * 10.93 * 1e4, rel=1e-6)
    assert d["meta"]["listed_date"] == "2017-11-28"
    assert d["financials"]["report_updated"] == "2026-10-31"
    assert d["financials"]["gross_margin"] == pytest.approx(26.28, abs=0.02)
    assert d["financials"]["net_margin"] == pytest.approx(10.29, abs=0.02)
    assert d["financials"]["debt_ratio"] == pytest.approx(59.69, abs=0.02)
    assert d["warnings"] == []


def test_parse_quote_payload_missing_fields_recorded():
    d = stock_profile.parse_quote_payload({"HQInfo": {"Now": 10.0}})
    assert d["quote"]["change_pct"] is None
    assert d["valuation"]["pb"] is None
    assert "财务字段缺失" in d["warnings"]


def test_compute_technical_bull_and_ranges():
    n = 80
    idx = pd.date_range("2026-09-01", periods=n, freq="B")
    close = [10 + i * 0.05 for i in range(n)]
    df = pd.DataFrame({
        "open": close, "high": [c + 0.2 for c in close],
        "low": [c - 0.2 for c in close], "close": close,
        "volume": [1000] * (n - 1) + [2000], "amount": [1e6] * n,
    }, index=idx)
    t = stock_profile.compute_technical(df)
    assert t["bars"] == n
    assert t["ma_bull"] is True
    assert t["chg_20d"] > 0 and t["chg_60d"] > 0
    assert t["pos_in_60d"] == 100.0
    assert t["volume_ratio_20d"] == 2.0


def test_compute_technical_empty():
    t = stock_profile.compute_technical(pd.DataFrame())
    assert t["bars"] == 0
    assert "K线数据为空" in t["warnings"]


def test_resolve_name_from_local_news(monkeypatch, tmp_path):
    monkeypatch.setattr(stock_profile, "NAME_CACHE", str(tmp_path / "names.json"))
    news = {"code_names": [{"code": "603809", "name": "豪能股份"}]}
    assert stock_profile.resolve_name("603809", client=object(), news=news) == "豪能股份"
    assert stock_profile.resolve_name("603809", client=None, news={}) == "豪能股份"


def test_collect_events_filters_by_code():
    news = {
        "date": "2026-12-24", "generated_at": "2026-12-24 18:32:10",
        "positives": [
            {"code": "603809", "name": "豪能股份", "level": 5, "summary": "中标", "category": "订单/合同"},
            {"code": "600000", "name": "其他", "level": 4, "summary": "回购"},
        ],
        "negatives": [{"code": "603809", "name": "豪能股份", "summary": "监管"}],
    }
    e = stock_profile.collect_events("603809", news)
    assert e["positive_count"] == 1 and e["negative_count"] == 1
    assert e["max_level"] == 5
    assert e["positives"][0]["summary"] == "中标"


def test_parse_mx_payload_maps_latest_columns():
    q = {"data": [
        {"columns": ["豪能股份(603809.SH)", "2026-12-24(日)", "2026-12-23(日)"],
         "items": [["总市值(证监会算法)", "100.59亿", "96.08亿"],
                   ["市净率PB", "2.67倍", "2.55倍"],
                   ["涨跌幅", "4.69%", "2.55%"],
                   ["市盈率PE(TTM)", "41.81倍", "39.93倍"],
                   ["收盘价", "10.93元", "10.44元"],
                   ["换手率", "8.74%", "8.97%"]]},
        {"columns": ["豪能股份(603809.SH)", "2026-12-24"],
         "items": [["流通市值", "100.5876亿元"], ["股息率(TTM)", "1.3724%"],
                   ["量比", "1.4872"]]},
        {"columns": ["指标", "豪能股份(603809.SH)", "成都豪能科技股份有限公司"],
         "items": [["首发上市日", "2017-11-28", "-"]]},
        {"columns": ["行业分类", "所属行业名称", "进入日期"],
         "items": [["东财行业(2016)", "交运设备-汽车-汽车零部件", "2017-10-18"]]},
    ]}
    fin = {"data": [{"columns": ["豪能股份(603809.SH)", "2026三季报", "2026中报"],
                     "items": [["营业收入", "22.2592亿元", "14.9508亿元"],
                               ["归属于母公司股东的净利润", "2.2900亿元", "1.8786亿元"]]}]}
    d = stock_profile.parse_mx_payload(q, fin)
    assert d["name"] == "豪能股份"
    assert d["industry"] == "汽车零部件"
    assert d["quote"]["as_of"] == "2026-12-24"
    assert d["quote"]["price"] == 10.93
    assert d["quote"]["change_pct"] == 4.69
    assert d["valuation"]["pb"] == 2.67
    assert d["valuation"]["total_mv"] == 100.59e8
    assert d["quote"]["volume_ratio"] == 1.4872
    assert d["financials"]["revenue"] == pytest.approx(22.2592e4)
    assert d["financials"]["net_profit"] == pytest.approx(2.29e4)
    assert d["meta"]["listed_date"] == "2017-11-28"


def test_build_profile_falls_back_to_mx(monkeypatch, tmp_path):
    monkeypatch.setattr(stock_profile, "PROFILE_DIR", str(tmp_path))

    class BrokenTDX:
        def quotes(self, *a, **kw):
            raise RuntimeError("握手超时")

        def kline(self, *a, **kw):
            raise RuntimeError("握手超时")

    class StubMX:
        def call(self, query):
            return {"data": [
                {"columns": ["豪能股份(603809.SH)", "2026-12-24(日)"],
                 "items": [["收盘价", "10.93元"], ["涨跌幅", "4.69%"],
                           ["换手率", "8.74%"], ["市净率PB", "2.67倍"]]},
            ]}

    monkeypatch.setattr(stock_profile, "resolve_industry", lambda *a, **kw: None)
    p = stock_profile.build_stock_profile("603809", client=BrokenTDX(), mx_client=StubMX(),
                                          include_kline=False)
    assert p["name"] == "豪能股份"
    assert p["quote"]["price"] == 10.93
    assert "东方财富妙想 mx_ashare_finance_data" in p["sources"]
    assert any("通达信暂不可用" in w for w in p["warnings"])
    assert (tmp_path / "603809.json").exists()


def test_api_stock_profiles_and_catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(stock_profile, "PROFILE_DIR", str(tmp_path))
    sample = {"code": "603809", "name": "豪能股份", "quote": {"price": 10.93, "change_pct": 4.69},
              "as_of": "2026-12-24", "generated_at": "2026-12-24T21:00:00"}
    def fake_build(code):
        p = {**sample, "code": code}
        (tmp_path / f"{code}.json").write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
        return p
    monkeypatch.setattr(stock_profile, "build_stock_profile", fake_build)
    client = TestClient(api.app)
    r = client.get("/api/stock-profile/603809")
    assert r.status_code == 200 and r.json()["name"] == "豪能股份"
    assert (tmp_path / "603809.json").exists()
    assert client.get("/api/stock-profiles").json()["count"] == 1
    assert client.get("/api/stock-profile/603809?cached=true").status_code == 200
    assert client.get("/api/stock-profile/999999?cached=true").status_code == 404
    assert client.get("/api/stock-profile/60").status_code == 400
    cat = client.get("/api/tools/catalog").json()
    assert any(t["name"] == "stock_profile" for t in cat["tools"])
    call = client.post("/api/tools/call", json={"name": "stock_profile", "arguments": {"code": "603809"}})
    assert call.status_code == 200 and call.json()["code"] == "603809"
