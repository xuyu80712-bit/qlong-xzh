"""关注池跟踪测试（纯函数 + 临时目录，不依赖外部行情服务）"""
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from src.data import watchlist
from src.services import api


CSV_TEXT = (
    "\ufeff板块,股票\n"
    "华为,常山北明 (000158)、华胜天成 (600410)\n"
    "网安 / 量子科技,电科网安 (002268)、三未信安 (688489)\n"
    "（内容由AI生成）,\n"
)

WL = {
    "source": "test.csv",
    "boards": [
        {"board": "华为", "count": 2, "stocks": [
            {"code": "000158", "name": "常山北明"},
            {"code": "600410", "name": "华胜天成"},
        ]},
        {"board": "网安 / 量子科技", "count": 2, "stocks": [
            {"code": "002268", "name": "电科网安"},
            {"code": "688489", "name": "三未信安"},
        ]},
    ],
}

MX_PAYLOAD = {
    "data": [
        {"columns": ["2026-12-24(日)", "常山北明(000158.SZ)", "华胜天成(600410.SH)",
                     "电科网安(002268.SZ)", "三未信安(688489.SH)"],
         "items": [
             ["成交额", "63.68亿", "37.18亿", "41.80亿", "9.71亿"],
             ["涨跌幅", "-5.05%", "10.00%", "0.85%", "0.94%"],
             ["收盘价", "18.43元", "17.61元", "27.15元", "56.82元"],
             ["换手率", "20.74%", "18.99%", "18.24%", "10.41%"],
         ]},
        {"columns": ["换手率", "2026-12-25 09:01"],
         "items": [["常山北明(000158.SZ)", "0%"]]},
    ]
}

NEWS = {
    "date": "2026-12-24",
    "positives": [{"code": "000158", "level": 3, "summary": "常山北明：中标公告"}],
    "negatives": [],
}


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(watchlist, "DEFAULT_STORE", str(tmp_path / "watchlist.json"))
    monkeypatch.setattr(watchlist, "SNAPSHOT_DIR", str(tmp_path / "snapshots"))
    return tmp_path


def test_parse_watchlist_csv(tmp_path):
    p = tmp_path / "list.csv"
    p.write_text(CSV_TEXT, encoding="utf-8")
    wl = watchlist.parse_watchlist_csv(str(p))
    assert wl["board_count"] == 2 and wl["total"] == 4
    assert wl["duplicate_codes"] == []
    assert "（内容由AI生成）" in wl["skipped_rows"]
    assert wl["boards"][0]["stocks"][0] == {"code": "000158", "name": "常山北明"}
    assert len(watchlist.flatten_watchlist(wl)) == 4
    q = watchlist.build_batch_query(watchlist.flatten_watchlist(wl))
    assert all(c in q for c in ["000158", "600410", "002268", "688489"])


def test_parse_mx_matrix_ignores_minute_sheet():
    q = watchlist.parse_mx_matrix(MX_PAYLOAD)
    assert len(q) == 4
    assert q["000158"]["as_of"] == "2026-12-24"
    assert q["000158"]["amount_yuan"] == pytest.approx(6.368e9)
    assert q["000158"]["change_pct"] == -5.05
    assert q["000158"]["price"] == 18.43
    assert q["000158"]["turnover_rate"] == 20.74
    assert q["600410"]["change_pct"] == 10.0
    assert q["000158"]["source_name"] == "常山北明"
    assert "2026-12-25 09:01" not in str(q)


def test_build_snapshot_flags_boards_and_delta():
    quotes = watchlist.parse_mx_matrix(MX_PAYLOAD)
    prev = {"date": "2026-12-23", "items": [
        {"code": "600410", "change_pct": 2.0, "flags": ["大涨"]},
    ]}
    s = watchlist.build_snapshot(WL, quotes, NEWS, prev, "2026-12-24")
    assert s["summary"]["total"] == 4
    assert s["summary"]["limit_up_count"] == 1
    assert s["summary"]["news_hit_count"] == 1
    assert s["summary"]["avg_change_pct"] == pytest.approx(1.685, abs=0.01)
    by_code = {i["code"]: i for i in s["items"]}
    assert "涨停" in by_code["600410"]["flags"]
    assert "大跌" in by_code["000158"]["flags"] and "高换手" in by_code["000158"]["flags"]
    assert "放量" in by_code["000158"]["flags"] and "有利好" in by_code["000158"]["flags"]
    assert by_code["600410"]["change_delta"] == pytest.approx(8.0)
    assert by_code["600410"]["prev_flags"] == ["大涨"]
    assert by_code["000158"]["news"]["top_positive"] == "常山北明：中标公告"
    assert s["highlights"]["limit_up"][0]["code"] == "600410"
    assert s["boards"][0]["board"] == "华为"
    assert s["boards"][0]["amount_yuan"] == pytest.approx(1.0086e10)
    assert s["boards"][0]["leader"]["code"] == "600410"
    assert s["previous_date"] == "2026-12-23"
    assert s["warnings"] == []


def test_market_session():
    assert watchlist.market_session(datetime(2026, 12, 25, 9, 0)) == "盘前"
    assert watchlist.market_session(datetime(2026, 12, 25, 10, 0)) == "盘中"
    assert watchlist.market_session(datetime(2026, 12, 25, 16, 0)) == "盘后"
    assert watchlist.market_session(datetime(2026, 12, 26, 10, 0)) == "休市"


def test_snapshot_store_and_api(store):
    s = watchlist.build_snapshot(WL, watchlist.parse_mx_matrix(MX_PAYLOAD), NEWS, None, "2026-12-24")
    watchlist.save_snapshot(s)
    assert watchlist.get_snapshot()["date"] == "2026-12-24"
    assert watchlist.get_snapshot("2026-12-24")["summary"]["total"] == 4
    assert watchlist.get_snapshot("2026-12-23") is None
    assert watchlist.list_snapshots()["total"] == 1
    with pytest.raises(ValueError):
        watchlist.get_snapshot("20261224")

    client = TestClient(api.app)
    r = client.get("/api/watchlist")
    # 环境未落关注池时接口会自动导入真实 CSV，故只校验契约字段
    assert r.status_code == 200 and "boards" in r.json() and "snapshots" in r.json()
    assert client.get("/api/watchlist/snapshot").status_code == 200
    assert client.get("/api/watchlist/snapshot/2026-12-24").status_code == 200
    assert client.get("/api/watchlist/snapshot/2026-12-23").status_code == 404
    assert client.get("/api/watchlist/snapshot/20261224").status_code == 400
    cat = client.get("/api/tools/catalog").json()
    assert any(t["name"] == "watchlist" for t in cat["tools"])
    assert client.post("/api/tools/call", json={"name": "watchlist", "arguments": {}}).status_code == 200
    assert client.post("/api/watchlist/import", json={"csv_path": "not_exist.csv"}).status_code == 400
