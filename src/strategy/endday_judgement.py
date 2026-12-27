"""尾盘选股「盘面动态权衡层」：规则是工具，不是枷锁。

定位（纯函数 + 证据留痕，不替代最后一道关口）：
- 基础门槛（总池过滤、板块/个股资金、N 字结构、量价、风控）只负责筛出「入围候选」，
  入围不等于出票；
- 红线绝不妥协：ST/风险警示/板别/禁选板块、-5% 无条件止损纪律、
  明显诱多（尾盘急速拉升、高位放量出货）、假资金偷袭/对倒、妙想互查 fail-closed；
- 动态权衡跟着盘面变化：主线切换/资金兑现/集体分歧、情绪环境收紧或回暖、
  资金真假识别、个股质地（逻辑支撑与辨识度、无隐性利空）；
- 容许小幅偏离仅限非核心参数，且必须同时满足「最强主线 + 资金持续稳步进场 +
  实质催化 + 情绪非收紧」，一次最多包容 1 项；核心参数与红线一律不包容；
- 输出区分「标准完全吻合」「动态权衡择优」「观察池（达标但环境不支持）」「红线剔除」，
  复盘逐日记录哪些地方没有死套规则、取舍是否正确，持续优化判断手感。

只读复用 mainline_intel 的大盘档位与上涨家数占比，严禁改动 gain4_pick.py 选股核心。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# 非核心参数可包容的小幅偏离（核心参数与红线均不在表内，永不可包容）
RELAX_PULLBACK_PCT = 0.03          # 回调 8%~25% → 允许 5%~28%
RELAX_PULLBACK_DAYS = 2            # 回调 3~15 日 → 允许 1~17 日
RELAX_REBOUND_PCT = 0.02           # 回升 3%~10% → 允许 1%~12%
RELAX_VOL_REBOUND_MIN = 0.95       # 回升/回调量能比 1.05 → 允许 0.95
RELAX_MAIN_NET_RATIO = 0.015       # 主力净额占比 2% → 允许 1.5%（须 L2 同步 + 连续 >=2 日）

# 动态包容的必要条件
RELAX_SECTOR_TOP_RANK = 3          # 所属板块必须当日资金排名前 3
RELAX_MIN_SECTOR_SCORE = 60.0
RELAX_MIN_CONSEC_DAYS = 2
RELAX_MAX_DEVIATIONS = 1

# 红线：明显诱多与假资金代理（分钟级 L2 不可得，显式标注为代理识别）
TAIL_SURGE_CHG_MIN = 5.5           # 尾盘涨幅 >5.5% 且收在最高附近且放量
TAIL_SURGE_CLOSE_POS = 0.90        # (last - low) / (high - low)
TAIL_SURGE_VOL_RATIO = 2.0
DISTRIBUTION_VOL_RATIO = 2.0       # 高位放量出货
DISTRIBUTION_UPPER_SHADOW = 0.35   # (high - last) / (high - low)
DISTRIBUTION_NEAR_HIGH = 0.97      # 收盘价距近 20 日高点 <=3%
FAKE_FUND_MIN_CONSEC = 1           # 单日突增 + 尾盘急拉 + 收盘贴顶
FAKE_FUND_CLOSE_POS = 0.92
FAKE_FUND_CHG_MIN = 5.0

CATALYST_KEYWORDS = ("中标", "订单", "政策", "扩产", "涨价", "业绩预增", "合同",
                     "获批", "落地", "合作", "印发", "施行", "部署", "发布")
RISK_TEXT_KEYWORDS = ("异动", "风险提示", "澄清", "立案", "减持", "停牌核查",
                      "退市风险", "问询", "亏损", "处罚")

DECISION_STANDARD = "standard_match"
DECISION_RELAXED = "dynamic_relaxed"
DECISION_WATCH = "watchlist"
DECISION_REDLINE = "redline_block"
DECISION_LABELS = {
    DECISION_STANDARD: "标准完全吻合",
    DECISION_RELAXED: "动态权衡择优（包容小幅偏离）",
    DECISION_WATCH: "观察池（达标但盘面环境不支持）",
    DECISION_REDLINE: "红线剔除",
}

STOP_DISCIPLINE = ("-5% 无条件止损、+5% 减半仓后移动止盈；任何动态权衡均不得放宽或主观扛亏")


def _num(v: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if v is None:
            return default
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def eval_market_context(regime: Optional[Dict[str, Any]],
                        mainlines: Sequence[Dict[str, Any]],
                        excluded: Sequence[Dict[str, Any]],
                        sector_total: int = 0) -> Dict[str, Any]:
    """评估盘面情绪与主线环境，给出出手力度与非核心参数是否可适度包容。

    盘中大盘上涨占比无当日日线缓存时以主线资金广度代理，明确标注口径，不臆造。
    """
    reg = str((regime or {}).get("regime") or "unknown")
    reg_label = str((regime or {}).get("regime_label") or "无数据")
    up_ratio = _num((regime or {}).get("up_ratio"))
    ml = list(mainlines or [])
    ex = list(excluded or [])
    outflow_count = sum(1 for s in ex if s.get("outflow_reversal"))
    mainline_count = len(ml)
    top_score = max((_num(s.get("score"), 0.0) or 0.0) for s in ml) if ml else 0.0
    top3 = sorted(ml, key=lambda x: -(_num(x.get("score"), 0.0) or 0.0))[:3]
    top3_scores = [_num(s.get("score"), 0.0) or 0.0 for s in top3]
    divergence = len(top3) >= 2 and (max(top3_scores) - min(top3_scores) >= 25.0)

    evidence: List[str] = []
    if reg == "extreme_weak":
        mood, max_picks, allow_relax = "freeze", 0, False
        evidence.append(f"大盘极端弱势（上涨占比 {up_ratio:.3f}）：只观察不出票")
    elif reg == "weak":
        mood, max_picks, allow_relax = "tighten", 1, False
        evidence.append(f"大盘弱势（上涨占比 {up_ratio:.3f}）：收紧标准，最多 1 只")
    elif reg == "strong":
        mood, max_picks, allow_relax = "loosen", 3, True
        evidence.append(f"大盘强势（上涨占比 {up_ratio:.3f}）：主线共振强时适度放宽非核心参数")
    elif mainline_count == 0 or outflow_count >= 3:
        mood, max_picks, allow_relax = "tighten", 1, False
        evidence.append(f"主线资金广度不足（主线 {mainline_count} 个、资金兑现 {outflow_count} 个）：收紧标准")
    elif mainline_count >= 5 and top_score >= 60.0 and not divergence:
        mood, max_picks, allow_relax = "loosen", 3, True
        evidence.append(f"主线共振强（主线 {mainline_count} 个、最高分 {top_score:.1f}）：可择优包容非核心小幅偏离")
    elif divergence and outflow_count >= 1:
        mood, max_picks, allow_relax = "tighten", 2, False
        evidence.append(f"板块集体分歧（前三得分差 {max(top3_scores)-min(top3_scores):.1f}）且有资金兑现：收紧并降额")
    else:
        mood, max_picks, allow_relax = "balanced", 3, False
        evidence.append(f"盘面中性/未覆盖大盘占比，以主线广度代理：主线 {mainline_count} 个、最高分 {top_score:.1f}，标准出票")

    basis = "当日全A上涨占比" if up_ratio is not None else "盘中大盘上涨占比未覆盖，以主线资金广度代理"
    return {
        "mood": mood,
        "mood_label": {"freeze": "情绪冰点·冻结出票", "tighten": "情绪偏弱·收紧标准",
                       "balanced": "情绪中性·标准把关", "loosen": "情绪回暖·择优包容"}[mood],
        "regime": reg, "regime_label": reg_label, "up_ratio": up_ratio,
        "basis": basis, "max_picks": max_picks, "allow_relax": allow_relax,
        "mainline_count": mainline_count, "sector_total": sector_total,
        "outflow_count": outflow_count, "top_sector_score": round(top_score, 2),
        "sector_divergence": divergence, "evidence": evidence,
        "stop_discipline": STOP_DISCIPLINE,
    }


def detect_tail_trap(row: Dict[str, Any], shape: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """红线：识别尾盘急速拉升与高位放量出货形态，命中一律不纳入（即使指标全对）。"""
    reasons: List[str] = []
    last = _num(row.get("last")) or _num(row.get("price"))
    high = _num(row.get("high"))
    low = _num(row.get("low"))
    chg = _num(row.get("change"))
    vr = _num(row.get("volume_ratio"))
    close_pos = None
    if last and high and low and high > low:
        close_pos = (last - low) / (high - low)
    if (chg is not None and chg > TAIL_SURGE_CHG_MIN and close_pos is not None
            and close_pos >= TAIL_SURGE_CLOSE_POS and vr is not None and vr >= TAIL_SURGE_VOL_RATIO):
        reasons.append(f"尾盘急速拉升疑似诱多（涨幅 {chg:+.2f}%、收盘位置 {close_pos:.2f}、量比 {vr:.2f}）")
    if (last and high and low and high > low and vr is not None and vr >= DISTRIBUTION_VOL_RATIO
            and chg is not None and chg > 2.0):
        upper = (high - last) / (high - low)
        near_high = bool(shape and shape.get("high20") and last >= shape["high20"] * DISTRIBUTION_NEAR_HIGH)
        if upper >= DISTRIBUTION_UPPER_SHADOW and near_high:
            reasons.append(f"高位放量出货形态（上影占比 {upper:.2f}、量比 {vr:.2f}、贴近 20 日高点）")
    return {"hit": bool(reasons), "reasons": reasons,
            "close_pos": round(close_pos, 3) if close_pos is not None else None,
            "proxy_note": "分钟级分时不可得，以日线收盘位置/上影/量比代理；红线不可动态包容"}


def detect_fake_fund(row: Dict[str, Any], fund: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """资金真假识别：尾盘偷袭、对倒做量代理命中直接剔除。"""
    fd = fund or row.get("fund") or {}
    reasons: List[str] = []
    last = _num(row.get("last")) or _num(row.get("price"))
    high, low = _num(row.get("high")), _num(row.get("low"))
    chg = _num(row.get("change"))
    ratio = _num(fd.get("main_net_ratio"))
    consec = int(fd.get("consecutive_days") or 0)
    close_pos = ((last - low) / (high - low)) if (last and high and low and high > low) else None
    if (ratio is not None and ratio >= 0.02 and consec <= FAKE_FUND_MIN_CONSEC
            and chg is not None and chg >= FAKE_FUND_CHG_MIN
            and close_pos is not None and close_pos >= FAKE_FUND_CLOSE_POS):
        reasons.append(f"疑似尾盘偷袭资金（净额占比 {ratio*100:.2f}% 但仅连续 {consec} 日、收盘贴顶 {close_pos:.2f}）")
    sm = _num(fd.get("sm_net_wan"))
    main = _num(fd.get("main_net_wan"))
    turn = _num(row.get("turnover"))
    if (sm is not None and main and main > 0 and sm < -0.6 * main
            and turn is not None and turn >= 12.0 and ratio is not None and ratio < 0.03):
        reasons.append(f"疑似对倒/小单出逃（换手 {turn:.1f}%、小单净流出 {sm:+,.0f} 万）")
    return {"hit": bool(reasons), "reasons": reasons,
            "proxy_note": "无分钟级 L2 分时资金，以连续净流入、净额占比、换手与收盘位置代理"}


def check_relaxable_deviation(shape: Dict[str, Any], fund: Dict[str, Any],
                              row: Dict[str, Any], ctx: Dict[str, Any],
                              sector_flow: Optional[Dict[str, Any]],
                              catalyst_hits: Sequence[str] = ()) -> Dict[str, Any]:
    """判定是否允许「指标差一点点」的小幅非核心偏离；必要条件缺一不可。"""
    deviations: List[str] = []
    if not ctx.get("allow_relax"):
        return {"allowed": False, "deviations": [], "reason": "情绪收紧/未共振，不包容任何偏离"}
    sf = sector_flow or {}
    if (sf.get("rank") is None or sf["rank"] > RELAX_SECTOR_TOP_RANK
            or (_num(sf.get("score"), 0.0) or 0.0) < RELAX_MIN_SECTOR_SCORE
            or sf.get("outflow_reversal")):
        return {"allowed": False, "deviations": [], "reason": "所属板块非当日最强主线或已资金兑现"}
    main_5d = _num(fund.get("main_net_5d_wan"), 0.0)
    if (int(fund.get("consecutive_days") or 0) < RELAX_MIN_CONSEC_DAYS
            or (main_5d is not None and main_5d <= 0)
            or "近似替代" in str(fund.get("l2_mode", ""))):
        return {"allowed": False, "deviations": [], "reason": "资金未持续稳步进场（连续天数/5日/L2 不同时达标）"}
    if not list(catalyst_hits or []):
        return {"allowed": False, "deviations": [], "reason": "无实质性催化，只允许纯技术图形小幅偏离不成立"}

    pb = _num(shape.get("pullback_pct"))
    if pb is not None and not (8.0 <= pb <= 25.0) and (8.0 - RELAX_PULLBACK_PCT * 100 <= pb <= 25.0 + RELAX_PULLBACK_PCT * 100):
        deviations.append(f"回调幅度 {pb:.1f}% 小幅偏离 8%~25%")
    pbd = shape.get("pullback_days")
    if isinstance(pbd, int) and not (3 <= pbd <= 15) and (3 - RELAX_PULLBACK_DAYS <= pbd <= 15 + RELAX_PULLBACK_DAYS):
        deviations.append(f"回调周期 {pbd} 日小幅偏离 3~15 日")
    rb = _num(shape.get("rebound_pct"))
    if rb is not None and not (3.0 <= rb <= 10.0) and (3.0 - RELAX_REBOUND_PCT * 100 <= rb <= 10.0 + RELAX_REBOUND_PCT * 100):
        deviations.append(f"低点回升 {rb:.1f}% 小幅偏离 3%~10%")
    vrb = _num(shape.get("vol_rebound_ratio"))
    if vrb is not None and 0.95 <= vrb < 1.05:
        deviations.append(f"回升/回调量能比 {vrb:.2f} 略低于 1.05")
    ratio = _num(fund.get("main_net_ratio"))
    if (ratio is not None and 0.015 <= ratio < 0.02
            and int(fund.get("consecutive_days") or 0) >= 2
            and "同步净流入" in " ".join(fund.get("notes") or [])):
        deviations.append(f"主力净额占比 {ratio*100:.2f}% 略低于 2%（L2 同步 + 连续净流入）")

    # 核心参数（均线趋势、支撑、涨幅红线、异常爆量）不可通过此处包容
    core_fails = [f for f in (shape.get("fails") or [])
                  if any(k in f for k in ("MA5", "有效跌破", "尾盘涨幅", "量比", "历史"))]
    if core_fails or not deviations or len(deviations) > RELAX_MAX_DEVIATIONS:
        return {"allowed": False, "deviations": [],
                "reason": "核心参数失败或小幅偏离项超过 1 项，不包容"}
    if detect_tail_trap(row, shape)["hit"] or detect_fake_fund(row, fund)["hit"]:
        return {"allowed": False, "deviations": [], "reason": "命中诱多/假资金红线，不包容"}
    return {"allowed": True, "deviations": deviations,
            "reason": ("最强主线 + 资金持续稳步进场 + 实质催化「" + "、".join(catalyst_hits[:2])
                       + "」成立，审慎包容 1 项非核心小幅偏离")}


def assess_quality(row: Dict[str, Any], sector_flow: Optional[Dict[str, Any]],
                   catalyst_hits: Sequence[str] = (),
                   watch_texts: Iterable[str] = ()) -> Dict[str, Any]:
    """个股质地：逻辑支撑、辨识度与隐性利空提示（终审风险互查仍独立执行）。"""
    sf = sector_flow or {}
    score = _num(sf.get("score"), 0.0) or 0.0
    rank = sf.get("rank")
    notes: List[str] = []
    q = 0.0
    if score >= 60.0:
        q += 25.0
        notes.append(f"主线板块资金得分 {score:.1f}，有板块逻辑支撑")
    elif score > 0:
        q += 10.0
        notes.append(f"主线板块资金得分 {score:.1f}，逻辑支撑一般")
    if rank and rank <= 3:
        q += 15.0
        notes.append(f"板块资金排名第 {rank}，辨识度较高")
    cats = list(catalyst_hits or [])
    if cats:
        q += 20.0
        notes.append("实质催化：" + "、".join(cats[:3]))
    elif not sf:
        q -= 10.0
        notes.append("纯技术图形票（无主线归属、无公开催化），优先级下调")
    if row.get("exemption"):
        notes.append(f"非主线独立催化豁免：{row['exemption']}")
    if row.get("hat_bonus"):
        q += 5.0
        notes.append("摘帽加分（公告命中撤销风险警示）")
    hidden_risk = [kw for kw in RISK_TEXT_KEYWORDS if any(kw in str(t) for t in watch_texts)]
    if hidden_risk:
        q -= 20.0
        notes.append("隐性利空文本提示：" + "、".join(dict.fromkeys(hidden_risk)) + "（由妙想终审最终判定）")
    return {"quality_score": round(max(0.0, min(100.0, q)), 2),
            "catalyst_hits": cats, "hidden_risk_hints": hidden_risk, "notes": notes}


def assess_candidate(row: Dict[str, Any], ctx: Dict[str, Any],
                     trap: Optional[Dict[str, Any]] = None,
                     fake: Optional[Dict[str, Any]] = None,
                     quality: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """动态权衡总判定：红线 → 主线环境 → 标准吻合 / 动态择优 / 观察池。"""
    tr = trap or detect_tail_trap(row, row.get("n_shape"))
    fk = fake or detect_fake_fund(row, row.get("fund"))
    if tr["hit"] or fk["hit"]:
        return {"decision": DECISION_REDLINE, "label": DECISION_LABELS[DECISION_REDLINE],
                "reasons": tr["reasons"] + fk["reasons"], "deviations": []}
    sf = row.get("sector_flow") or {}
    env_reasons: List[str] = []
    if sf.get("outflow_reversal"):
        env_reasons.append(f"所属板块「{sf.get('name', row.get('main_sector', ''))}」资金兑现（前日净流入、当日转负），主线退潮")
    if ctx.get("mood") == "freeze":
        env_reasons.append("大盘极端弱势、亏钱效应扩散，冻结出票")
    relax = row.get("dynamic_relax") or {}
    if relax.get("allowed") and relax.get("deviations"):
        if ctx.get("max_picks", 0) == 0 or not ctx.get("allow_relax"):
            env_reasons.append("情绪档位不允许包容非核心偏离")
        else:
            return {"decision": DECISION_RELAXED, "label": DECISION_LABELS[DECISION_RELAXED],
                    "reasons": [relax["reason"]] + (quality or {}).get("notes", []),
                    "deviations": relax["deviations"]}
    if env_reasons:
        return {"decision": DECISION_WATCH, "label": DECISION_LABELS[DECISION_WATCH],
                "reasons": env_reasons, "deviations": []}
    q = quality or {}
    return {"decision": DECISION_STANDARD, "label": DECISION_LABELS[DECISION_STANDARD],
            "reasons": ["基础门槛（总池/资金/N 字/量价）完全吻合，盘面主线与情绪环境支持"]
                       + q.get("notes", []),
            "deviations": []}


def review_judgement(archive: Dict[str, Any], verify: Dict[str, Any]) -> Dict[str, Any]:
    """每日复盘：哪些地方没有死套规则、取舍是否正确，持续优化判断手感。"""
    picks = verify.get("rows") or []
    by_code = {r["code"]: r for r in picks}
    decisions = {d["code"]: d for d in (archive.get("decisions") or [])}
    standard, relaxed, flexible_notes = [], [], []
    for p in archive.get("picks") or []:
        v = by_code.get(p["code"], {})
        d = decisions.get(p["code"], {})
        item = {"code": p["code"], "name": p.get("name", ""),
                "decision": d.get("decision", DECISION_STANDARD),
                "deviations": d.get("deviations", []),
                "next_day_pct": v.get("next_day_pct"),
                "verdict": v.get("verdict", "无次日数据")}
        if item["decision"] == DECISION_RELAXED:
            relaxed.append(item)
            flexible_notes.append(f"{p['code']} {p.get('name','')} 包容小幅偏离（{'；'.join(item['deviations'])}），"
                                  f"次日 {item['next_day_pct'] if item['next_day_pct'] is not None else '无数据'}%")
        else:
            standard.append(item)

    def _rate(items: List[Dict[str, Any]]) -> Optional[float]:
        vals = [x["next_day_pct"] for x in items if x.get("next_day_pct") is not None]
        return round(sum(1 for x in vals if x > 0) / len(vals), 4) if vals else None

    # 观察池取舍是否正确：达标但环境不支持的标的次日是否真的未跑赢放行清单
    watch = archive.get("watchlist") or []
    watch_next = [x.get("next_day_pct") for x in watch if x.get("next_day_pct") is not None]
    picked_next = [x.get("next_day_pct") for x in picks if x.get("next_day_pct") is not None]
    watch_avoided = (bool(watch_next and picked_next)
                     and sum(watch_next) / len(watch_next) < sum(picked_next) / len(picked_next))
    if watch_next:
        flexible_notes.append(f"观察池 {len(watch_next)} 只次日均值 {sum(watch_next)/len(watch_next):+.2f}% vs "
                              f"放行 {sum(picked_next)/len(picked_next):+.2f}%，"
                              f"环境把关{'有效' if watch_avoided else '偏差，需复盘'}")

    hints: List[str] = []
    if relaxed:
        hints.append("动态包容样本次日溢价率 " + (f"{_rate(relaxed)*100:.1f}%" if _rate(relaxed) is not None else "待验证")
                     + "；若低于标准吻合组，下周收紧 RELAX_SECTOR_TOP_RANK / RELAX_MIN_SECTOR_SCORE")
    if watch and not watch_avoided and watch_next:
        hints.append("观察池放弃的标的次日反而更强：检查主线兑现判定是否过于保守，区分「资金兑现」与「正常分歧」")
    if not hints:
        hints.append("当日按标准把关，未触发非核心参数包容；继续积累盘面环境与主线切换样本")
    return {
        "as_of": archive.get("as_of"),
        "standard_count": len(standard), "relaxed_count": len(relaxed),
        "standard_premium_rate": _rate(standard), "relaxed_premium_rate": _rate(relaxed),
        "watchlist_count": len(watch), "watchlist_avoided": watch_avoided if watch_next else None,
        "flexible_notes": flexible_notes, "hand_feel_hints": hints,
        "redline_count": len(archive.get("redline_blocks") or []),
        "stop_discipline": STOP_DISCIPLINE,
    }


def render_judgement_section(result: Dict[str, Any]) -> List[str]:
    """生成报告中的「盘面动态权衡」与「观察池」章节。"""
    ctx = result.get("market_context") or {}
    decisions = {d["code"]: d for d in (result.get("decisions") or [])}
    lines = ["", "## 三、盘面动态权衡（规则是工具，不是枷锁）", ""]
    if ctx:
        lines.append(f"- 情绪档位：{ctx.get('mood_label', '-')}｜依据：{ctx.get('basis', '-')}｜"
                     f"主线 {ctx.get('mainline_count', 0)} 个、资金兑现 {ctx.get('outflow_count', 0)} 个｜"
                     f"本日出票上限 {ctx.get('max_picks', 3)} 只、非核心偏离包容"
                     f"{'允许' if ctx.get('allow_relax') else '禁止'}")
        for e in ctx.get("evidence") or []:
            lines.append(f"  - {e}")
    lines.append(f"- 红线不可妥协：{STOP_DISCIPLINE}；ST/风险警示/板别/禁选板块、明显诱多、假资金、妙想互查 fail-closed 均不豁免")
    lines += ["", "### 取舍分类（标准吻合 vs 动态权衡择优）", ""]
    rows = result.get("results") or []
    std = [r for r in rows if (decisions.get(r["code"]) or {}).get("decision") == DECISION_STANDARD]
    rel = [r for r in rows if (decisions.get(r["code"]) or {}).get("decision") == DECISION_RELAXED]
    for title, group in (("标准完全吻合", std), ("动态权衡择优", rel)):
        if not group:
            continue
        lines.append(f"- **{title}**：" + "、".join(
            f"{r['code']} {r.get('name','')}" for r in group))
        for r in group:
            d = decisions.get(r["code"]) or {}
            if d.get("deviations"):
                lines.append(f"  - 小幅偏离：{'；'.join(d['deviations'])}")
            lines.append(f"  - 取舍理由：{'；'.join((d.get('reasons') or [])[:3])}")
    if not std and not rel:
        lines.append("- 无出票标的：盘面环境不支持或全部触发红线，按纪律不强凑")
    watch = result.get("watchlist") or []
    lines += ["", f"### 观察池（达标但盘面环境不支持，共 {len(watch)} 只，不强行出票）", ""]
    if watch:
        lines += ["| 代码 | 名称 | 所属板块 | 保留观察理由 |", "|---|---|---|---|"]
        for w in watch[:15]:
            lines.append(f"| {w['code']} | {w.get('name', '')} | {w.get('main_sector', '')} | "
                         f"{'；'.join((w.get('reasons') or [])[:2])} |")
    else:
        lines.append("- 无观察池标的")
    redline = result.get("redline_blocks") or []
    if redline:
        lines += ["", f"### 红线剔除（明显诱多 / 假资金 / 情绪冻结，共 {len(redline)} 只）", ""]
        for b in redline:
            lines.append(f"- {b['code']} {b.get('name','')}：{'；'.join(b.get('reasons') or [])}")
    return lines
