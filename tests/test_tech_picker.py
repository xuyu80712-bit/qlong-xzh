import json

from fastapi.testclient import TestClient

from src.data import tdx_client
from src.services import api
from src.strategy import tech_picker
from src.strategy.tech_picker import CONDITIONS, pick_technical_stocks


def _row(code, name, price, chg, inflow, **kw):
    base = {
        "code": code, "name": name, "price": price, "change": chg,
        "market": 1, "sector": "", "net_inflow": inflow,
        "turnover": 6.0, "volume_ratio": 1.5, "float_mv": 1e10,
        "volume": 100000.0, "ma_bull": None, "stronger": None,
        "price_volume_tag": False, "raw": {"成交量(手)<br>2026.12.24": "100000"},
    }
    base.update(kw)
    return base


class FakeClient:
    def __init__(self, rows, ma=(), strong=(), pv=()):
        self.rows = rows
        self.ma = set(ma)
        self.strong = set(strong)
        self.pv = set(pv)

    def screen_stocks_raw(self, query, page_size=100, exclude_cold=True):
        assert exclude_cold is True
        if "均线多头排列" in query:
            return {"total": len(self.ma), "rows": [
                _row(r["code"], r["name"], r["price"], r["change"], r["net_inflow"],
                     ma_bull="多头排列") for r in self.rows if r["code"] in self.ma]}
        if "强于大盘" in query:
            return {"total": len(self.strong), "rows": [
                _row(r["code"], r["name"], r["price"], r["change"], r["net_inflow"],
                     stronger="阶段强于大盘") for r in self.rows if r["code"] in self.strong]}
        if "量价齐升" in query:
            return {"total": len(self.pv), "rows": [
                _row(r["code"], r["name"], r["price"], r["change"], r["net_inflow"],
                     price_volume_tag=True) for r in self.rows if r["code"] in self.pv]}
        return {"total": len(self.rows), "rows": self.rows}


def test_conditions_cover_all_eight_user_rules():
    assert len(CONDITIONS) == 8
    assert [c["id"] for c in CONDITIONS] == list(range(1, 9))
    assert CONDITIONS[0]["clause"] == "涨幅2%到5%"
    assert "50亿到200亿" in CONDITIONS[1]["clause"]
    assert "换手率4%到10%" in CONDITIONS[1]["clause"]
    assert CONDITIONS[7]["clause"] == "分时主力流入"


def test_pick_technical_stocks_ranks_by_shape_then_inflow():
    rows = [
        _row("600001", "形态全中", 10.93, 4.69, 4.3e6),
        _row("600002", "仅资金大", 7.41, 2.07, 1.5e7),
        _row("600003", "超价排除", 18.94, 4.76, 5.6e7),
        _row("600004", "负净额排除", 9.00, 3.00, -100.0),
    ]
    client = FakeClient(rows, ma={"600001", "600002"}, strong={"600001"})
    out = pick_technical_stocks(top_n=3, price_min=4.0, price_max=15.0, client=client)
    assert out["hard_match_total"] == 4
    assert out["shape_match_total"] == 1
    assert out["candidate_total"] == 2
    assert out["as_of"] == "2026-12-24"
    assert [r["code"] for r in out["results"]] == ["600001", "600002"]
    first = out["results"][0]
    assert first["shape_hits"] == 2
    assert first["matched_ids"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert first["price_volume_proxy"] is True
    assert "代理" in first["matched_summary"]
    assert 1 not in out["results"][1]["missing_ids"]


def test_strict_price_volume_tag_distinguished_from_proxy():
    rows = [_row("600001", "严格量价", 10.93, 4.69, 4.3e6),
            _row("600002", "代理量价", 9.00, 3.00, 1.5e7)]
    client = FakeClient(rows, ma={"600001"}, strong={"600001"}, pv={"600001"})
    out = pick_technical_stocks(top_n=2, client=client)
    assert out["strict_all_match_total"] == 1
    assert out["results"][0]["price_volume_tag"] is True
    assert out["results"][0]["price_volume_proxy"] is False
    assert "代理" not in out["results"][0]["matched_summary"]
    assert out["results"][1]["price_volume_proxy"] is True


def test_screen_stocks_raw_parses_dynamic_columns_and_missing_chg(monkeypatch):
    client = tdx_client.TDXClient(api_key="dummy")
    client._connected = True
    payload = {
        "meta": {"total": 2},
        "data": [
            {"sec_code": "603809", "sec_name": "豪能股份", "now_price": "10.93",
             "涨幅(%).前复权<br>2026.12.240#": "4.69",
             "换手率(%)<br>2026.12.24": "8.74", "量比<br>2026.12.24": "1.49",
             "最新流通市值(元)<br>2026.12.24": "10058757120",
             "成交量(手)<br>2026.12.24": "123456",
             "主力净额<br>2026.12.24": "4326334.5",
             "多头排列<br>2026.12.24": "多头排列",
             "阶段强于大盘<br>2026.12.24": "阶段强于大盘"},
            {"sec_code": "688272", "sec_name": "富吉瑞", "now_price": "20.00", "chg": "1.0"},
        ],
    }

    def fake_post(method, params=None, mid=1):
        return [{"result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}}]

    monkeypatch.setattr(client, "_post", fake_post)
    out = client.screen_stocks_raw("涨幅2%到5%", page_size=20)
    assert out["total"] == 2
    assert len(out["rows"]) == 1  # 科创板被剔除
    r = out["rows"][0]
    assert r["change"] == 4.69
    assert r["turnover"] == 8.74
    assert r["volume_ratio"] == 1.49
    assert r["net_inflow"] == 4326334.5
    assert r["ma_bull"] == "多头排列"
    assert r["stronger"] == "阶段强于大盘"


def test_api_screening_tech(monkeypatch):
    fake = {
        "rule_name": "8 条件技术形态选股",
        "price_range": [4, 15], "as_of": "2026-12-24",
        "hard_match_total": 16, "shape_match_total": 2, "strict_all_match_total": 0,
        "candidate_total": 1, "notes": ["测试说明"],
        "results": [{"code": "603809", "name": "豪能股份", "price": 10.93, "change": 4.69,
                     "net_inflow": 4326334.5, "matched_ids": [1, 2, 3, 4, 5, 6, 7, 8],
                     "missing_ids": []}],
    }
    monkeypatch.setattr(tech_picker, "pick_technical_stocks", lambda **kw: fake)
    r = TestClient(api.app).get("/api/screening/tech?top_n=3&price_min=4&price_max=15")
    assert r.status_code == 200
    d = r.json()
    assert d["hard_match_total"] == 16
    assert d["results"][0]["code"] == "603809"
    assert d["exclude_cold"] is True
