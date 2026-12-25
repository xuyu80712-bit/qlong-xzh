"""大盘复盘接入的单测：源库解析、去重、增量同步与 API 路由"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from src.data import market_review
from src.services.api import app


def _make_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_history (
            id INTEGER PRIMARY KEY,
            code VARCHAR(10),
            name VARCHAR(50),
            report_type VARCHAR(16),
            analysis_summary TEXT,
            news_content TEXT,
            raw_result TEXT,
            context_snapshot TEXT,
            created_at DATETIME
        )
    """)
    conn.execute("DELETE FROM analysis_history")
    conn.executemany(
        "INSERT INTO analysis_history VALUES (?,?,?,?,?,?,?,?,?)", rows
    )
    conn.commit()
    conn.close()


def _row(idx, date, score, generated_at, report_type="market_review", code="MARKET"):
    payload = {
        "date": date,
        "title": f"{date} 大盘复盘",
        "generated_at": generated_at,
        "market_light": {"score": score, "label": "需观察", "guidance": "控制仓位"},
        "breadth": {"up_count": 2898, "down_count": 2345, "limit_up_count": 66, "limit_down_count": 31},
        "summary": {"market_status": "偏暖震荡", "position_advice": "4-5成"},
        "indices": [{"code": "000001", "name": "上证指数", "current": 3583.72, "change_pct": 0.14}],
        "sectors": {"top": [{"name": "房屋建筑业", "change_pct": 8.7}]},
        "concepts": {"top": [{"name": "机器人执行器", "change_pct": 6.15}]},
        "markdown_report": f"## {date} 大盘复盘\n\n要点 {score}",
    }
    ctx = {"market_review_payload": payload}
    return (idx, code, "大盘复盘", report_type, f"{date} 大盘复盘",
            payload["markdown_report"], json.dumps({"news_summary": payload["markdown_report"]}),
            json.dumps(ctx, ensure_ascii=False), generated_at)


def test_read_reviews_dedup_by_date_and_filter(tmp_path):
    db = str(tmp_path / "stock_analysis.db")
    _make_db(db, [
        _row(1, "2026-12-21", 66, "2026-12-21T10:42:00"),
        _row(2, "2026-12-21", 71, "2026-12-21T11:43:00"),
        _row(3, "2026-12-24", 57, "2026-12-24T18:17:00"),
        _row(4, "2026-12-24", 99, "2026-12-24T18:20:00", report_type="brief", code="600519"),
    ])
    items = market_review.read_reviews(db)
    assert [it["date"] for it in items] == ["2026-12-24", "2026-12-21"]
    assert items[0]["market_light"]["score"] == 57
    assert items[1]["market_light"]["score"] == 71
    assert items[0]["indices"][0]["name"] == "上证指数"
    assert items[0]["source"] == "Daily Stock Analysis.exe"
    assert "要点 57" in items[0]["markdown_report"]


def test_sync_incremental_and_load(tmp_path, monkeypatch):
    db = str(tmp_path / "stock_analysis.db")
    store = str(tmp_path / "market_reviews.json")
    _make_db(db, [_row(1, "2026-12-24", 57, "2026-12-24T18:17:00")])

    stat = market_review.sync_market_reviews(store, db)
    assert stat["added"] == 1 and stat["updated"] == 0 and stat["total"] == 1
    assert stat["latest_date"] == "2026-12-24"

    stat2 = market_review.sync_market_reviews(store, db)
    assert stat2["added"] == 0 and stat2["updated"] == 0

    _make_db(db, [_row(1, "2026-12-24", 60, "2026-12-24T18:40:00")])
    stat3 = market_review.sync_market_reviews(store, db)
    assert stat3["updated"] == 1 and stat3["total"] == 1
    assert market_review.get_review(store_path=store, db_path=db)["market_light"]["score"] == 60
    assert market_review.get_review("2026-12-21", store, db) is None
    assert market_review.reviewed_dates(store) == ["2026-12-24"]


def test_missing_db_does_not_raise(tmp_path):
    db = str(tmp_path / "not_exists.db")
    store = str(tmp_path / "reviews.json")
    assert market_review.read_reviews(db) == []
    assert market_review.get_review(store_path=store, db_path=db) is None
    stat = market_review.sync_market_reviews(store, db)
    assert stat["db_available"] is False and stat["total"] == 0


def test_api_routes_with_isolated_store(tmp_path, monkeypatch):
    db = str(tmp_path / "stock_analysis.db")
    store = str(tmp_path / "market_reviews.json")
    _make_db(db, [
        _row(1, "2026-12-21", 71, "2026-12-21T11:43:00"),
        _row(2, "2026-12-24", 57, "2026-12-24T18:17:00"),
    ])
    monkeypatch.setattr(market_review, "DEFAULT_STORE_PATH", store)
    monkeypatch.setattr(market_review, "DEFAULT_DB_PATH", db)
    c = TestClient(app)

    r = c.get("/api/market/reviews")
    assert r.status_code == 200
    assert r.json()["total"] == 2
    assert r.json()["reviews"][0]["date"] == "2026-12-24"

    r = c.get("/api/market/review")
    assert r.status_code == 200
    assert r.json()["market_light"]["score"] == 57

    r = c.get("/api/market/review", params={"date": "2026-12-21"})
    assert r.status_code == 200
    assert r.json()["market_light"]["score"] == 71

    assert c.get("/api/market/review", params={"date": "2020-01-01"}).status_code == 404
    assert c.post("/api/market/review/sync").json()["latest_date"] == "2026-12-24"


def test_color_emoji_normalization():
    from pathlib import Path
    src = Path("src/frontend/components/MarketReviewPage.tsx").read_text(encoding="utf-8")
    assert "replace(/🟢/g" in src and "replace(/🔴/g" in src
