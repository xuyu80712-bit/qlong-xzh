"""迁移后的历史个股档案测试（只读 SQLite，使用临时库副本）"""
import os
import shutil
import pytest
from fastapi.testclient import TestClient

from src.data import legacy_profile
from src.services import api


@pytest.fixture(scope="module")
def legacy_copy(tmp_path_factory):
    src = os.path.join(os.getcwd(), "data", "legacy")
    dst = tmp_path_factory.mktemp("legacy")
    for name in legacy_profile._DB_FILES.values():
        shutil.copyfile(os.path.join(src, name), str(dst / name))
    return str(dst)


@pytest.fixture(autouse=True)
def use_legacy_copy(monkeypatch, legacy_copy):
    monkeypatch.setattr(legacy_profile, "LEGACY_DIR", legacy_copy)


def test_market_of_and_fmt_date():
    assert legacy_profile.market_of("603809") == "sh"
    assert legacy_profile.market_of("000001") == "sz"
    assert legacy_profile.market_of("920113") == "bj"
    assert legacy_profile.fmt_date(20261218) == "2026-12-18"
    assert legacy_profile.fmt_date(None) is None


def test_capital_profile_maps_units_and_daily():
    d = legacy_profile.get_capital_profile("603809", daily_limit=10)
    assert d["available"] is True
    assert d["as_of"] in ("2026-12-18", "2026-12-21")
    assert d["summary"]["main_net_5d_wan"] == pytest.approx(6373.9, abs=0.1)
    assert d["summary"]["flow_5d_wan"] == pytest.approx(6741.96, abs=0.1)
    assert len(d["daily"]) == 10
    assert d["daily"][0]["date"] <= d["daily"][-1]["date"]


def test_capital_profile_missing_code():
    d = legacy_profile.get_capital_profile("999999")
    assert d["available"] is False
    assert d["daily"] == []
    assert d["warnings"]


def test_character_snapshot_and_no_fake_zero():
    d = legacy_profile.get_character("603809")
    assert d["available"] is True
    assert d["as_of"].startswith("2026-")
    assert "125d" in d["windows"] and "250d" in d["windows"]
    for win in d["windows"].values():
        if not win["sufficient"]:
            assert win["analysis"] is None
        else:
            assert win["analysis"]["first_board_n"] >= 5


def test_stock_info_events_and_meta():
    assert legacy_profile.get_stock_info("603809") is None or isinstance(legacy_profile.get_stock_info("603809"), dict)
    assert legacy_profile.get_stock_info("600088")["name"] == "中视传媒"
    ev = legacy_profile.get_legacy_events("600088")
    assert ev and ev[0]["enter_kind"]
    assert isinstance(legacy_profile.get_meta("603809"), (dict, type(None)))


def test_legacy_profile_and_api_endpoint():
    p = legacy_profile.get_legacy_profile("603809")
    assert p["available"] is True
    assert p["capital"]["available"] is True
    assert p["character"]["available"] is True
    client = TestClient(api.app)
    r = client.get("/api/stock-profile/603809/history")
    assert r.status_code == 200 and r.json()["capital"]["available"] is True
    assert client.get("/api/stock-profile/60/history").status_code == 400
    cat = client.get("/api/tools/catalog").json()
    assert any(t["name"] == "stock_profile_history" for t in cat["tools"])
