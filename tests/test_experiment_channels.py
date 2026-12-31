"""四路通道读取与治理边界测试（GOV-005 收口）。"""
import json

import pytest

from src.experiment import config
from src.experiment.channels import read_all_channels, read_channel


def _write(root, channel, date, picks, slot="morning"):
    tpl = config.CHANNEL_PATHS[channel][slot]
    path = root / tpl.format(date=date.replace("-", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "channel": channel, "trade_date": date, "generated_at": "2026-12-31T15:30:00",
        "status": "ok", "picks": picks,
    }, ensure_ascii=False), encoding="utf-8")
    return path


def test_channels_are_four_paths():
    assert config.CHANNELS == ("LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select")
    assert "QwenGoStocks" in config.REVIEW_ONLY_CHANNELS


def test_read_channel_maps_fields(tmp_path):
    _write(tmp_path, "LocModel", "2026-12-31",
           [{"code": "600519", "name": "贵州茅台", "reasons": ["强势突破"], "ref_price": 1500.0}])
    sub = read_channel("LocModel", "2026-12-31", root=tmp_path)
    assert sub is not None and sub.agent == "LocModel"
    assert sub.picks[0].code == "600519"
    assert sub.picks[0].reason_label == "其他"
    assert sub.picks[0].ref_price == 1500.0


def test_qwengostocks_reason_is_daban(tmp_path):
    _write(tmp_path, "QwenGoStocks", "2026-12-31",
           [{"code": "000858", "name": "五粮液", "reasons": ["打板"]}])
    sub = read_channel("QwenGoStocks", "2026-12-31", root=tmp_path)
    assert sub.picks[0].reason_label == "打板"


def test_missing_channel_returns_none(tmp_path):
    assert read_channel("LocModel", "1990-01-01", root=tmp_path) is None
    all_subs = read_all_channels("1990-01-01", root=tmp_path)
    assert all(v is None for v in all_subs.values())


def test_read_channel_does_not_modify_file(tmp_path):
    p = _write(tmp_path, "RaccoonStocks", "2026-12-31",
               [{"code": "601318", "name": "中国平安", "reasons": ["低估值"]}])
    before = p.read_text(encoding="utf-8")
    read_channel("RaccoonStocks", "2026-12-31", root=tmp_path)
    assert p.read_text(encoding="utf-8") == before   # 只读，不改原档案


def test_review_only_boundary():
    assert config.is_review_only("QwenGoStocks") is True
    assert config.is_review_only("LocModel") is False
    assert config.is_review_only("RaccoonStocks") is False
    assert config.is_review_only("finance-select") is False


def test_metrics_locked():
    m = config.locked_metrics()
    assert "next_day_return" in m
    m["next_day_return"] = "篡改"          # 改副本不影响源
    assert config.METRICS["next_day_return"] != "篡改"
