"""本地大盘复盘生成器单测：温度/状态/风格轮动/报告渲染（均离线纯函数）。"""
from __future__ import annotations

from src.data.market_review_generator import (
    _position_advice,
    _status,
    _style_rotation,
    _temperature,
    render_market_report,
)


def _indices(cyb_chg=None, sz50_chg=None):
    out = [
        {"code": "399006", "name": "创业板指", "change_pct": cyb_chg},
        {"code": "000016", "name": "上证50", "change_pct": sz50_chg},
    ]
    return out


def test_temperature_mapping():
    assert _temperature(0.0) == 50
    assert _temperature(2.0) == 90
    assert _temperature(-2.0) == 10
    assert _temperature(None) is None


def test_status_mapping():
    assert _status(1.0) == "偏暖"
    assert _status(-1.0) == "偏冷"
    assert _status(0.0) == "震荡"
    assert _status(None) == "数据缺失"


def test_style_rotation_growth_to_defense():
    s = _style_rotation(_indices(cyb_chg=-1.2, sz50_chg=0.4))
    assert s["signal"] == "成长→防御"
    assert "创业板" in s["comment"]


def test_style_rotation_defense_to_growth():
    s = _style_rotation(_indices(cyb_chg=1.5, sz50_chg=-0.3))
    assert s["signal"] == "防御→成长"


def test_position_advice_ranges():
    assert "6-8成" in _position_advice(70, None)
    assert "2-3成" in _position_advice(30, None)
    assert "4-5成" in _position_advice(50, None)


def test_render_report_has_sections():
    indices = [
        {"code": "000001", "name": "上证指数", "current": 3600.0, "change_pct": 0.1,
         "open": 3590.0, "high": 3620.0, "low": 3580.0, "chg_20d": 2.0},
    ]
    style = _style_rotation(_indices(cyb_chg=-1.0, sz50_chg=0.5))
    md = render_market_report(indices, 50, "震荡", 0.1, style, "4-5成")
    for sec in ("核心结论", "指数结构", "风格轮动", "明日关注", "风险提示", "免责声明"):
        assert sec in md, sec
    assert "上证指数" in md and "3600.00" in md
