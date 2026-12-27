"""一进二战法复盘纯函数单测。"""
import pandas as pd
import pytest

from src.strategy import one_into_two as o2


def _row(**over):
    base = {
        "float_mv_yi": 40.0, "close": 10.0, "half_limit_ups": 5,
        "resonance": 3, "hot_board": "大数据Ⅱ", "year_max_streak": 2,
    }
    base.update(over)
    return base


def test_five_step_filter_all_pass():
    checks = o2.five_step_filter(_row())
    assert len(checks) == 5
    assert all(c["pass"] for c in checks)


@pytest.mark.parametrize("key,val,step", [
    ("float_mv_yi", 301.0, 1),
    ("close", 30.01, 2),
    ("half_limit_ups", 2, 3),
    ("resonance", 1, 4),
    ("year_max_streak", 4, 5),
])
def test_five_step_filter_each_exclusion(key, val, step):
    checks = o2.five_step_filter(_row(**{key: val}))
    assert [c["pass"] for c in checks].count(False) == 1
    assert checks[step - 1]["pass"] is False


def test_seal_turnover_refine_rules():
    good = {
        "code": "000001", "name": "样本A", "turnover": 10.0,
        "seal": {"is_yizi": False, "first_time": "09:35:00", "open_times": 1,
                 "vol_ratio_1d": 1.5, "wash": True},
        "pankou": {"first_time": "09:35:00", "open_times": 1},
    }
    bad = {
        "code": "000002", "name": "样本B", "turnover": 2.0,
        "seal": {"is_yizi": True, "first_time": "10:40:00", "open_times": 4,
                 "vol_ratio_1d": 0.6, "wash": False},
        "pankou": {"first_time": "10:40:00", "open_times": 4},
    }
    keep, drop = o2.seal_turnover_refine([good, bad])
    assert [r["code"] for r in keep] == ["000001"]
    assert len(drop) == 1 and len(drop[0]["reasons"]) == 5


def test_seal_turnover_refine_missing_pankou():
    row = {
        "code": "000003", "name": "样本C", "turnover": 12.0,
        "seal": {"is_yizi": False, "first_time": "未覆盖", "open_times": None,
                 "vol_ratio_1d": 1.2, "wash": False},
        "pankou": None,
    }
    keep, drop = o2.seal_turnover_refine([row])
    assert keep == [] and "首封时间未覆盖" in drop[0]["reasons"][0]


def test_parse_fd_wan():
    assert o2._parse_fd_wan("1704.48万") == pytest.approx(1704.48)
    assert o2._parse_fd_wan("1.70亿") == pytest.approx(17000.0)
    assert o2._parse_fd_wan("未覆盖") is None


def test_promotion_rate():
    rows = [
        ("20261224", "000001.SZ", "A", 10.0),
        ("20261224", "000002.SZ", "B", 10.0),
        ("20261225", "000001.SZ", "A", 10.0),  # 晋级
        ("20261225", "000003.SZ", "C", 10.0),
    ]
    panel = pd.DataFrame(rows, columns=["trade_date", "ts_code", "name", "pct_chg"])
    panel["is_limit"] = panel["pct_chg"] >= 9.8
    r = o2.promotion_rate(panel, "20261225", window=1)
    assert r["prev_limit_count"] == 2
    assert r["promoted_count"] == 1
    assert r["rate"] == pytest.approx(0.5)
    assert r["risk_on"] is False


def test_build_revision_sample_insufficient():
    ledger = {"sessions": [{"status": "verified", "metrics": {"verified_size": 5}}]}
    verify = {"metrics": {"promotion_rate": 0.0, "market_promotion_rate": 0.2,
                          "in_open_range_rate": 0.1, "bid_vol_coverage": 0.0}}
    rev = o2.build_revision(ledger, verify)
    assert rev["action"] == "仅记录，不调整阈值"
    assert rev["sample_total"] == 5


def test_build_revision_sample_sufficient():
    ledger = {"sessions": [
        {"status": "verified", "metrics": {"verified_size": 2}} for _ in range(10)
    ] + [{"status": "verified", "metrics": {"verified_size": 5}}]}
    verify = {"metrics": {"promotion_rate": 0.0, "market_promotion_rate": 0.2,
                          "in_open_range_rate": 0.1, "bid_vol_coverage": 0.0}}
    rev = o2.build_revision(ledger, verify)
    assert rev["sample_total"] == 25
    assert len(rev["reason"].split("; ")) == 3


def test_verify_pool_with_injected_panel(monkeypatch, tmp_path):
    import json
    panel = pd.DataFrame([
        ("20261225", "000001.SZ", "甲", 10.0, 11.0, 0, 10.0, 10.0),  # 首板
        ("20261228", "000001.SZ", "甲", 10.7, 11.0, 0, 10.5, 10.8),  # 高开7%，收盘+8%，未涨停
        ("20261225", "000002.SZ", "乙", 10.0, 11.0, 0, 10.0, 10.0),
        ("20261228", "000002.SZ", "乙", 9.8, 10.3, 0, 9.5, 9.6),     # 低开-2%，触发止损
    ], columns=["trade_date", "ts_code", "name", "open", "high", "low", "close", "pre_close"])
    panel["pct_chg"] = (panel["close"] / panel["pre_close"] - 1) * 100
    panel["is_limit"] = panel["pct_chg"] >= 9.8
    basic = pd.DataFrame({"ts_code": ["000001.SZ", "000002.SZ"]})
    monkeypatch.setattr(o2, "load_panel", lambda: (panel, basic))
    monkeypatch.setattr(o2, "INTEL_DIR", tmp_path)
    (tmp_path / "analysis_20261225.json").write_text(
        json.dumps({"refined_codes": ["000001 甲", "000002 乙"]}, ensure_ascii=False), encoding="utf-8")
    v = o2.verify_pool("20261225", "20261228")
    assert v["metrics"]["verified_size"] == 2
    assert v["metrics"]["in_open_range_count"] == 0  # 7% 超区间，-2% 低开
    assert v["metrics"]["low_open_stop_count"] == 1
    assert v["metrics"]["close_ge_4pct_count"] == 1
    assert v["metrics"]["promoted_count"] == 0

