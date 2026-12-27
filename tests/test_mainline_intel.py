"""短线主线情报验证智能体单测：确定性资金判定、主线分级、大盘联动、避雷与档案校验。"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from src.services import api
from src.strategy import mainline, mainline_intel as mi


def _hist(vals, red=0.6, rank=1):
    return [{"date": f"2026122{2+i}", "net_amount": v, "red_ratio": red, "rank": rank}
            for i, v in enumerate(vals)]


def test_classify_fund_flow_sustained_pulse_counter_and_reversal():
    # 连续3周期净流入且排名靠前 → 持续流入
    r = mi.classify_fund_flow(_hist([100, 200, 300]), rank=2, total=500, red_ratio=0.6, regime="strong")
    assert r["fund_status"] == "持续流入" and r["verdict"] == "【资金持续流入】"
    # 弱势 + 持续流入 + 红盘占比高 → 逆势抱团候选
    r = mi.classify_fund_flow(_hist([100, 200, 300]), rank=2, total=500, red_ratio=0.75, regime="weak")
    assert r["fund_status"] == "逆势流入" and r["counter_trend"] is True
    assert r["verdict"] == "【逆势抱团候选】"
    # 单周期脉冲、前面为负 → 游资脉冲存疑
    r = mi.classify_fund_flow(_hist([-50, -20, 500]), rank=1, total=500, red_ratio=0.6, regime="weak")
    assert r["fund_status"] == "脉冲流入" and r["verdict"] == "【游资脉冲，存疑】"
    # 由正转负 → 资金兑现风险
    r = mi.classify_fund_flow(_hist([100, 200, -300]), rank=1, total=500, red_ratio=0.4, regime="weak")
    assert r["fund_status"] == "资金回流" and r["verdict"] == "【资金兑现风险】"


def test_classify_catalyst_distinguishes_policy_rumor_funds():
    assert mi.classify_catalyst("工信部正式发布《稀土管理条例》裁量权基准表并即时施行")[0] == "已经落地政策"
    assert mi.classify_catalyst("网传或将出台补贴细则")[0] == "传闻"
    assert mi.classify_catalyst("稀土永磁概念主力资金净流入15亿元居首")[0] == "纯资金异动"
    assert mi.classify_catalyst("公司公告固态电池中试线投产")[0] == "公开行业催化"


def test_mainline_requires_both_fund_and_catalyst():
    ok = mi.classify_mainline("持续流入", "已经落地政策", "strong")
    assert ok["grade"] == "①市场共识主线" and ok["effective"] is True
    counter = mi.classify_mainline("逆势流入", "公开行业催化", "weak", counter_trend=True)
    assert counter["grade"] == "②逆势抱团支线" and counter["effective"] is True
    sneak = mi.classify_mainline("持续流入", "纯资金异动", "weak")
    assert sneak["note"] == "纯资金偷袭，不推荐进入主选股" and sneak["effective"] is False
    pulse = mi.classify_mainline("脉冲流入", "已经落地政策", "strong")
    assert pulse["grade"] == "③一日游脉冲热点" and pulse["effective"] is False


def test_regime_linkage_and_extreme_weak():
    assert mi.intel_regime(0.80)["regime"] == "strong"
    assert mi.intel_regime(0.50)["regime"] == "neutral"
    assert mi.intel_regime(0.20)["regime"] == "weak"
    assert mi.intel_regime(0.05)["regime"] == "extreme_weak"
    assert mi.regime_allows("extreme_weak", "②逆势抱团支线", "已经落地政策")[0] is False
    assert mi.regime_allows("weak", "②逆势抱团支线", "公开行业催化")[0] is True
    assert mi.regime_allows("neutral", "①市场共识主线", "公开行业催化")[0] is False
    assert mi.regime_allows("neutral", "①市场共识主线", "已经落地政策")[0] is True


def test_verify_profile_fields_detects_missing():
    fstats = {
        "600868": {"main_net": 100.0, "elg_net": 50.0, "lg_net": 50.0,
                   "net_5d": 200.0, "net_15d": 300.0, "consecutive_days": 2},
    }
    r = mi.verify_profile_fields(["600868", "999999"], fund_stats=fstats)
    assert r["missing"][0]["code"] == "600868"
    assert set(r["missing"][0]["missing"]) == {"净额占比", "主买净额", "摘帽属性"}
    assert "主力净额" in r["missing"][0]["present"]
    assert "主力净额" in r["missing"][1]["missing"]


def test_dynamic_keywords_replace_static(tmp_path):
    news = [{"title": "稀土永磁板块迎政策催化", "summary": "工信部正式发布管理条例"}]
    dyn = mi.build_dynamic_keywords(news, ["稀土永磁", "固态电池"], "20261225")
    assert dyn["replace_static"] is True and "稀土永磁" in dyn["keywords"]
    p = tmp_path / "dynamic_keywords.json"
    p.write_text(json.dumps(dyn, ensure_ascii=False), encoding="utf-8")
    assert mainline.load_dynamic_keywords(p)["稀土永磁"] == ["稀土永磁"]
    old = mainline._DYNAMIC_KEYWORDS
    mainline._DYNAMIC_KEYWORDS = p
    try:
        assert "稀土永磁" in mainline.load_policy_keywords({"mainline": {"policy_keywords": {"机器人": ["机器人"]}}})
        p.write_text(json.dumps({"replace_static": False, "keywords": {"x": ["x"]}}, ensure_ascii=False), encoding="utf-8")
        assert mainline.load_policy_keywords({"mainline": {"policy_keywords": {"机器人": ["机器人"]}}}) == ["机器人"]
    finally:
        mainline._DYNAMIC_KEYWORDS = old


def test_fixed_output_labels_and_readonly_endpoint():
    intel = {
        "as_of": "20261225", "generated_at": "2026-12-27T11:00:00",
        "regime": {"regime": "weak", "regime_label": "弱势", "up_ratio": 0.1318,
                   "linkage": "仅作人工观察池"},
        "mainlines": [], "counter_pool": [], "pulse_watch": [], "negatives": [],
        "archive_check": {"normal": ["600868"], "missing": [], "supplement_hint": "补齐缺失字段"},
        "board_total": 581, "news_count": 29,
        "sources": ["Tushare moneyflow"],
        "disclaimer": "仅供参考",
    }
    text = mi.render_fixed_output(intel)
    for label in ("【大盘档位】", "【主线清单】", "【逆势观察池（弱势才输出）】",
                  "【个股避雷清单】", "【收盘档案校验结果】", "【复盘小结】"):
        assert label in text
    assert "【开盘前置情报（仅开盘任务输出）】" not in text
    prep = {"auction_heat": "无", "auction_fund": "无", "watch_boards": ["稀土永磁"]}
    assert "【开盘前置情报（仅开盘任务输出）】" in mi.render_fixed_output(intel, prep)

    client = TestClient(api.app)
    assert client.get("/api/mainline-intel").status_code == 200
    names = {t["name"] for t in client.get("/api/tools/catalog").json()["tools"]}
    assert "mainline_intel" in names and "gain4_pick" in names
