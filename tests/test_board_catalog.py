"""板块目录单测：目录结构、名称规范化、API 端点。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from src.data.board_catalog import list_boards, resolve_board_name
from src.services.api import app


def test_list_boards_has_industry_and_concept_groups():
    r = list_boards(include_local=False)
    names = [g["name"] for g in r["groups"]]
    assert "行业板块" in names and "概念板块" in names
    assert r["total"] > 100
    industry = next(g for g in r["groups"] if g["name"] == "行业板块")["boards"]
    assert "白酒" in industry and "半导体" in industry and "银行" in industry
    concept = next(g for g in r["groups"] if g["name"] == "概念板块")["boards"]
    assert "人工智能" in concept and "机器人" in concept


def test_boards_are_deduplicated():
    r = list_boards(include_local=False)
    for g in r["groups"]:
        assert len(g["boards"]) == len(set(g["boards"]))


def test_resolve_board_name():
    assert resolve_board_name("白酒") == "白酒"
    assert resolve_board_name("白酒板块") == "白酒"
    assert resolve_board_name("  半导体  ") == "半导体"
    assert resolve_board_name("") is None
    assert resolve_board_name(None) is None


def test_api_boards_endpoint():
    r = TestClient(app).get("/api/boards", params={"include_local": "false"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] > 100
    assert any(g["name"] == "行业板块" for g in body["groups"])
