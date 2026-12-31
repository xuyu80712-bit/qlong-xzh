# -*- coding: utf-8 -*-
"""千问Go涨停板策略（LIMIT-UP LAB v1）
规则基于 2024-01-02 ~ 2026-12-31 全样本回测，样本 34,507 条（4-15元/主板/10cm/触及涨停）。
用法：python strategy.py [archive日期]  → 输出可打板名单
"""
import sys, os, json
import pandas as pd
import numpy as np

ARCH = r"G:/qlong-xzh/var/limitup_archive"

# ---- 策略参数（v2 / DEC-003 合规版）----
# DEC-003：4-15元由硬过滤降级为标签（price_label_only=True），区间外标的仍进池并打标签，
# 由主系统在可交易范围统一下发；京北方(002987)移出可买清单，转“只观察”台账。
RULE = {
    "price_min": 4.0,
    "price_max": 15.0,          # 仅用于打标签，不再过滤
    "price_label_only": True,   # DEC-003 生效
    "tradeable_min": 4.0,       # GOV-002：主系统下发可交易范围（仅用于截取可买清单）
    "tradeable_max": 15.0,      #           区间外只记录、不买入
    "watch_only": ["002987"],   # DEC-003：京北方 只观察
    "turnover_max": 3.0,        # GOV-002：T日换手率上限 8%→3%，即日生效
    "vr_max": 1.5,              # T日量比(5日均量比)上限
    "max_picks": 3,
    "exclude_yizi": True,       # 剔除09:25一字板(买不到)
    "exclude_st": True,
    "min_seal_ratio": 8.0,      # 封成比下限 %（封单额/成交额），小样本方向性约束
    "board_limit": 10.0,
    # ---- GOV-003（2026-12-31 裁定）----
    "gov003_shadow": ["600571", "001208", "601360"],  # 1月4日影子台账（8%档），虚拟记账不实盘
    "gov003_shadow_rule": {"turnover_max": 8.0, "vr_max": 1.5},  # 影子对照档
    "empty_signal_text": "无信号·空仓",   # GOV-003：0只填此栏，不计失效
    "empty_is_failure": False,            # 空仓不计失效
}

def is_main(code: str) -> bool:
    return code.startswith(("600", "601", "603", "605", "000", "001", "002", "003"))

def load_archive(date: str):
    p = os.path.join(ARCH, f"{date}.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)

def score(x):
    """越低换手/量比越优；封成比越高越优。分数越大越好。"""
    s = 0.0
    s += max(0, (8.0 - x["turnover_pct"])) * 1.0
    s += max(0, (1.5 - x["vol_ratio"])) * 6.0
    s += min(x.get("seal_ratio", 0), 40) * 0.25
    if x["board_stage"] == "首板":
        s += 1.0
    return s

def select(date: str, rule=RULE):
    a = load_archive(date)
    rows = a["rows"]
    out = []
    watch = []
    for x in rows:
        p = x["price"]; c = x["code"]; n = x["name"]
        if rule.get("watch_only") and c in rule["watch_only"]:
            watch.append(dict(x, watch_reason="DEC-003 只观察"))
            continue
        if rule["exclude_st"] and "ST" in n:
            continue
        if not is_main(c):
            continue
        if x["chg_pct"] < 9.5:          # 仅 10cm 主板
            continue
        if x["turnover_pct"] > rule["turnover_max"]:
            continue
        if x["vol_ratio"] > rule["vr_max"]:
            continue
        yizi = str(x.get("first_seal_time", "")).startswith("09:25")
        if rule["exclude_yizi"] and yizi:
            continue
        sr = (x["seal_amount_yi"] / x["amount_yi"] * 100) if x.get("amount_yi") else 0.0
        x = dict(x)
        x["seal_ratio"] = round(sr, 1)
        x["yizi"] = yizi
        x["limit_px_next"] = round(p * (1 + rule["board_limit"] / 100), 2)
        x["score"] = round(score(x), 2)
        # 价格标签（DEC-003：不再作为硬过滤）
        in_range = rule["price_min"] <= p <= rule["price_max"] and x["limit_px_next"] <= rule["price_max"]
        x["price_tag"] = "区间内" if in_range else "区间外"
        if rule.get("price_label_only", False):
            out.append(x)
        elif in_range:
            out.append(x)
    out.sort(key=lambda z: -z["score"])
    # GOV-002：可买清单按主系统下发的可交易范围截取；区间外只记录、不买入
    tmin = rule.get("tradeable_min", rule["price_min"])
    tmax = rule.get("tradeable_max", rule["price_max"])
    buyable = [x for x in out if tmin <= x["price"] <= tmax and x["limit_px_next"] <= tmax]
    record = [x for x in out if not (tmin <= x["price"] <= tmax and x["limit_px_next"] <= tmax)]
    return a, buyable[: rule["max_picks"]], out, watch, record

if __name__ == "__main__":
    date = sys.argv[1] if len(sys.argv) > 1 else "2026-12-31"
    a, picks, allhits, watch, record = select(date)
    print(f"档案日期 {date}｜涨停 {a.get('limit_up_count')} 家｜首板 {a.get('first_board_count')}｜2板 {a.get('two_board_count')}")
    print(f"规则(v3/GOV-002): 换手<={RULE['turnover_max']}% 量比<={RULE['vr_max']} 非一字 ST剔除 | 可交易范围 {RULE['tradeable_min']}-{RULE['tradeable_max']}元(主系统下发)")
    print(f"可买清单 {len(picks)} 只（候选 {len(allhits)} 只）:")
    for x in picks:
        print(f"  {x['code']} {x['name']:<6} 收{x['price']:>6} → 次日打板价{x['limit_px_next']:>6} "
              f"换手{x['turnover_pct']:>5}% 量比{x['vol_ratio']:>4} 封成比{x['seal_ratio']:>5}% "
              f"首封{x['first_seal_time']} {x['board_stage']} 得分{x['score']} [{x['price_tag']}]")
    if record:
        print("区间外仅记录（不买入）:")
        for x in record:
            print(f"  {x['code']} {x['name']} 收{x['price']} 打板价{x['limit_px_next']} 换手{x['turnover_pct']}% 得分{x['score']} [{x['price_tag']}]")
    if watch:
        print("只观察（不进入可买清单）:")
        for x in watch:
            print(f"  {x['code']} {x['name']} {x.get('watch_reason')}")
