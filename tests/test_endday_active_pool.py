"""尾盘选股限定 30 日滚动活股池（老板口径：14:30 以活股池为选股范围）。"""
import json

from src.strategy.endday_picker import pick_endday_stocks


def _row(code, name, price, chg, vol_ratio):
    return {"code": code, "name": name, "price": price, "change": chg,
            "market": 1, "sector": "", "net_inflow": 0.0, "turnover": 8.0,
            "volume_ratio": vol_ratio, "float_mv": 8e9, "volume": 100000.0,
            "ma_bull": None, "stronger": None, "price_volume_tag": False, "raw": {}}


class _FakeClient:
    def __init__(self, rows, ma=()):
        self.rows = rows
        self.ma = set(ma)

    def screen_stocks_raw(self, query, page_size=100, exclude_cold=True):
        if "均线多头排列" in query:
            return {"total": len(self.ma), "rows": [
                _row(r["code"], r["name"], r["price"], r["change"], r["volume_ratio"])
                for r in self.rows if r["code"] in self.ma]}
        return {"total": len(self.rows), "rows": self.rows, "as_of": "2027-01-05"}


def _write_pool(pool_dir, codes, day="20270105"):
    pool_dir.mkdir(parents=True, exist_ok=True)
    (pool_dir / f"pool_{day}.json").write_text(json.dumps({
        "status": "ok", "as_of": "2027-01-05", "codes": codes,
        "profiles": [],
    }, ensure_ascii=False), encoding="utf-8")


def test_pool_limits_candidates_to_pool(tmp_path):
    rows = [
        _row("600001", "池内", 10.0, 3.5, 2.5),
        _row("600002", "池外", 8.0, 4.0, 3.0),
    ]
    _write_pool(tmp_path, ["600001"])
    out = pick_endday_stocks(top_n=5, price_min=4.0, price_max=15.0,
                             client=_FakeClient(rows),
                             pool_date="2027-01-05", pool_dir=tmp_path)
    assert out["pool_source"] == "active_stock_pool"
    assert out["pool_size"] == 1
    assert [r["code"] for r in out["results"]] == ["600001"]
    assert out["rule_name"] == "尾盘选股（14:30 活股池）"


def test_missing_pool_fails_closed(tmp_path):
    rows = [_row("600001", "池外", 10.0, 3.5, 2.5)]
    out = pick_endday_stocks(top_n=5, price_min=4.0, price_max=15.0,
                             client=_FakeClient(rows),
                             pool_date="2027-01-05", pool_dir=tmp_path)
    assert out["results"] == []
    assert out["candidate_total"] == 0
    assert out["pool_source"] == "active_stock_pool"
    assert any("fail-closed" in n for n in out["notes"])


def test_pool_limited_is_the_only_mode(tmp_path):
    """无全市场模式：无池数据即 fail-closed，不返回全市场结果。"""
    rows = [_row("600001", "A", 10.0, 3.5, 2.5), _row("600002", "B", 8.0, 4.0, 3.0)]
    out = pick_endday_stocks(top_n=5, price_min=4.0, price_max=15.0,
                             client=_FakeClient(rows),
                             pool_date="2027-01-05", pool_dir=tmp_path)
    assert out["pool_source"] == "active_stock_pool"
    assert out["results"] == []
