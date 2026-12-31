"""周报/月报聚合与归因测试。"""
import json

import pytest

from src.experiment import ledger
from src.experiment.models import DailyScore
from src.experiment.referee import (
    cum_return_and_drawdown, period_score, wilson_interval,
)
from src.experiment.runner import generate_period_report


def _seed(base, dates):
    """按日期写 score + pick_result 台账记录，模拟一段时间的复盘结果。"""
    from src.experiment.config import CHANNELS

    daily = {"LocModel": [0.02, 0.01, -0.01, 0.03, 0.01],
             "QwenGoStocks": [-0.01, 0.02, 0.01, -0.02, 0.00],
             "RaccoonStocks": [0.01, 0.01, 0.02, 0.01, 0.02],
             "finance-select": [0.00, 0.01, -0.02, 0.01, -0.01]}
    for i, d in enumerate(dates):
        for a in CHANNELS:
            r = daily[a][i % len(daily[a])]
            ledger.append_record("score", d, {"agent": a, "next_day_return": r,
                                             "win_rate": 0.6 if r > 0 else 0.3,
                                             "rank": 1}, base_dir=base)
            for j in range(3):
                win = (r > 0 and j == 0) or (r <= 0 and j == 2)
                ledger.append_record("pick_result", d, {
                    "agent": a, "code": f"{a[:2]}{j}00", "reason_label": "动量",
                    "result": 0.05 if win else -0.03}, base_dir=base)


def test_cum_return_and_drawdown():
    cum, mdd = cum_return_and_drawdown([0.1, -0.05, 0.2])
    assert cum == pytest.approx(0.254)
    assert mdd is not None


def test_wilson_interval():
    assert wilson_interval(0, 0) is None
    lo, hi = wilson_interval(6, 10)
    assert 0 < lo < hi < 1
    assert wilson_interval(10, 10)[0] < 1.0  # 上限不超过 1


def test_period_score_aggregates():
    s = period_score("A", "2026-12-31", [0.1, 0.1], 0.7, None)
    assert s.next_day_return == pytest.approx(0.21)
    assert s.win_rate == 0.7


def test_generate_weekly_report(tmp_path, monkeypatch):
    base = str(tmp_path / "ledger")
    dates = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]
    monkeypatch.setattr("src.experiment.runner._trading_days_upto", lambda end, n: dates)
    _seed(base, dates)
    r = generate_period_report("weekly", "2026-12-25", out_dir=tmp_path, base_dir=base)
    assert r["status"] == "ok"
    assert r["scores"][0]["rank"] == 1
    assert (tmp_path / "四体周报_2026-12-25.md").exists()
    text = (tmp_path / "四体周报_2026-12-25.md").read_text(encoding="utf-8")
    assert "周报" in text and "五、观察项" in text


def test_generate_monthly_report_with_attribution(tmp_path, monkeypatch):
    base = str(tmp_path / "ledger")
    dates = [f"2026-12-{d:02d}" for d in range(1, 21)]
    monkeypatch.setattr("src.experiment.runner._trading_days_upto", lambda end, n: dates)
    _seed(base, dates)
    r = generate_period_report("monthly", "2026-12-31", out_dir=tmp_path, base_dir=base)
    assert r["status"] == "ok"
    text = (tmp_path / "四体月报_2026-12-31.md").read_text(encoding="utf-8")
    assert "归因" in text and "置信区间" in text and "改进建议清单" in text


def test_generate_period_report_skip_when_empty(tmp_path, monkeypatch):
    monkeypatch.setattr("src.experiment.runner._trading_days_upto", lambda end, n: ["2026-12-25"])
    r = generate_period_report("weekly", "2026-12-25", out_dir=tmp_path)
    assert r["status"] == "skip"


def test_weekly_report_flags_consecutive_empty(tmp_path, monkeypatch):
    """GOV-006 §四：连续 >=3 个交易日空仓进周报异常项。"""
    base = str(tmp_path / "ledger")
    dates = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]
    monkeypatch.setattr("src.experiment.runner._trading_days_upto", lambda end, n: dates)
    _seed(base, dates)
    # LocModel 连续 3 日空仓提交（pick_count=0），其余通道正常持仓
    for d in dates[:3]:
        ledger.append_record("submission", d, {"channel": "LocModel", "slot": "tail",
                                              "pick_count": 0, "total_position": 0.0},
                             unique_key="sub:LocModel:tail", base_dir=base)
    for d in dates:
        ledger.append_record("submission", d, {"channel": "RaccoonStocks", "slot": "tail",
                                              "pick_count": 3, "total_position": 0.9},
                             unique_key="sub:RaccoonStocks:tail", base_dir=base)
    r = generate_period_report("weekly", "2026-12-25", out_dir=tmp_path, base_dir=base)
    assert r["status"] == "ok"
    assert any(a["kind"] == "连续空仓" and "LocModel" in a["agents"] for a in r["anomalies"])
    assert not any("RaccoonStocks" in a["agents"] for a in r["anomalies"])
    text = (tmp_path / "四体周报_2026-12-25.md").read_text(encoding="utf-8")
    assert "连续空仓" in text
