"""标准选股数据模型单测（动态列名解析与来源/时点元数据）。"""
from src.data.standard_models import (
    ScreeningQuote,
    extract_as_of,
    parse_screener_payload,
    parse_screener_row,
)


def test_parse_screener_row_dynamic_columns_and_as_of():
    raw = {
        "sec_code": "603809", "sec_name": "豪能股份", "now_price": "10.93",
        "market": "1", "chg0#": "4.69",
        "换手率(%)<br>2026.12.24": "8.74", "量比<br>2026.12.24": "1.49",
        "最新流通市值(元)<br>2026.12.24": "10058757120",
        "成交量(手)<br>2026.12.24": "123456",
        "主力净额<br>2026.12.24": "4326334.5",
        "多头排列<br>2026.12.24": "多头排列",
        "阶段强于大盘<br>2026.12.24": "阶段强于大盘",
        "所属通达信行业": "@汽车零部件@",
    }
    q = parse_screener_row(raw)
    assert isinstance(q, ScreeningQuote)
    assert q.code == "603809" and q.name == "豪能股份"
    assert q.price == 10.93 and q.change == 4.69 and q.market == 1
    assert q.turnover == 8.74 and q.volume_ratio == 1.49
    assert q.float_mv == 10058757120 and q.volume == 123456
    assert q.net_inflow == 4326334.5
    assert q.ma_bull == "多头排列" and q.stronger == "阶段强于大盘"
    assert q.sector == "汽车零部件" and q.as_of == "2026-12-24" and q.provider == "tdx"
    d = q.to_dict(include_raw=True, raw=raw)
    assert d["raw"] is raw and d["provider"] == "tdx"


def test_change_fallbacks_and_price_volume_tag():
    row_chg = {"sec_code": "600001", "sec_name": "A", "chg": "-1.04"}
    assert parse_screener_row(row_chg).change == -1.04
    row_dyn = {"sec_code": "600002", "sec_name": "B",
               "涨幅(%).前复权<br>2026.12.240#": "4.69",
               "选股名称": "量价齐升"}
    q = parse_screener_row(row_dyn)
    assert q.change == 4.69 and q.price_volume_tag is True
    assert q.as_of == "2026-12-24"


def test_parse_screener_payload_and_extract_as_of():
    payload = {
        "meta": {"total": 12},
        "data": [
            {"sec_code": "600001", "sec_name": "A", "now_price": "9.80",
             "换手率(%)<br>2026.12.24": "5.1"},
            {"sec_code": "600002", "sec_name": "B", "chg": "2.0"},
        ],
    }
    out = parse_screener_payload(payload)
    assert out["total"] == 12 and out["as_of"] == "2026-12-24"
    assert out["provider"] == "tdx" and len(out["quotes"]) == 2
    assert extract_as_of({"量比<br>2025.01.03": "1.2"}) == "2025-01-03"
    assert parse_screener_payload({"meta": {"total": 0}, "data": []})["quotes"] == []
