"""尾盘选股（14:30）纯选股器实现单测。"""
from fastapi.testclient import TestClient

from src.services import api
from src.strategy import endday_picker
from src.strategy.endday_picker import CONDITIONS, pick_endday_stocks


def _row(code, name, price, chg, vol_ratio, **kw):
    base = {
        "code": code, "name": name, "price": price, "change": chg,
        "market": 1, "sector": "", "net_inflow": 0.0,
        "turnover": 8.0, "volume_ratio": vol_ratio, "float_mv": 8e9,
        "volume": 100000.0, "ma_bull": None, "stronger": None,
        "price_volume_tag": False, "raw": {},
    }
    base.update(kw)
    return base


class FakeClient:
    def __init__(self, rows, ma=()):
        self.rows = rows
        self.ma = set(ma)

    def screen_stocks_raw(self, query, page_size=100, exclude_cold=True):
        assert exclude_cold is True
        if "均线多头排列" in query:
            return {"total": len(self.ma), "rows": [
                _row(r["code"], r["name"], r["price"], r["change"], r["volume_ratio"],
                     ma_bull="多头排列") for r in self.rows if r["code"] in self.ma]}
        return {"total": len(self.rows), "rows": self.rows, "as_of": "2026-12-24"}


def test_conditions_cover_all_seven_rules():
    assert len(CONDITIONS) == 7
    assert [c["id"] for c in CONDITIONS] == list(range(1, 8))


def test_pick_endday_filters_price_and_ranks_ma_then_volume_ratio(tmp_path):
    rows = [
        _row("600001", "均线+高量比", 10.0, 3.5, 2.5),
        _row("600002", "无均线高量比", 8.0, 4.0, 3.0),
        _row("600003", "超价排除", 18.0, 3.0, 2.0),
        _row("600004", "低价排除", 3.0, 3.0, 2.0),
    ]
    # 强制池限定：把 4 只都放进活股池
    (tmp_path / "pool_20270105.json").write_text(
        '{"status":"ok","codes":["600001","600002","600003","600004"],"profiles":[]}',
        encoding="utf-8")
    client = FakeClient(rows, ma={"600001"})
    out = pick_endday_stocks(top_n=5, price_min=4.0, price_max=15.0, client=client,
                             pool_date="2027-01-05", pool_dir=tmp_path)
    assert out["hard_match_total"] == 4
    assert out["candidate_total"] == 2
    assert out["pool_source"] == "active_stock_pool"
    assert [r["code"] for r in out["results"]] == ["600001", "600002"]
    first = out["results"][0]
    assert first["ma_bull"] is True and 3 in first["matched_ids"]
    assert 4 not in first["matched_ids"]  # 收盘位置不做强过滤
    assert out["results"][1]["ma_bull"] is False


def test_api_screening_endday(monkeypatch):
    fake = {
        "rule_name": "尾盘选股（14:30 全市场）",
        "price_range": [4, 15], "as_of": "2026-12-24",
        "hard_match_total": 16, "candidate_total": 2, "notes": ["测试"],
        "results": [{"code": "603809", "name": "豪能股份", "price": 10.93, "change": 4.69,
                     "matched_ids": [1, 2, 3, 5, 6, 7]}],
    }
    monkeypatch.setattr(endday_picker, "pick_endday_stocks", lambda **kw: fake)
    r = TestClient(api.app).get("/api/screening/endday?top_n=3")
    assert r.status_code == 200
    d = r.json()
    assert d["candidate_total"] == 2
    assert d["results"][0]["code"] == "603809"
    assert d["exclude_cold"] is True
