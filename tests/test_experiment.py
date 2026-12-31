"""四体选股实验框架核心逻辑测试。"""
import json

import pytest

from src.experiment import config, ledger
from src.experiment.agents import SelectionAgent, make_agents
from src.experiment.models import (
    Anomaly, DailyScore, MarketSnapshot, Pick, PickReview, SnapshotQuote, Submission, content_hash,
)
from src.experiment.referee import (
    detect_anomalies, detect_consecutive_empty, detect_convergence, detect_empty, max_drawdown,
    next_day_return, rank_scores, render_report, review_picks, turnover, week_return, win_rate,
)
from src.experiment.snapshot import build_snapshot, snapshot_from_active_pool


def _snap(quotes=None, date="2026-12-31"):
    return MarketSnapshot(
        date=date, snapshot_time="15:30",
        quotes=quotes or [SnapshotQuote("600519", "贵州茅台", close=1500.0),
                          SnapshotQuote("000858", "五粮液", close=120.0)])


def _sub(agent, codes, weights, **kw):
    picks = [Pick(c, c, w, "动量", 1, f"理由-{c}") for c, w in zip(codes, weights)]
    kw.setdefault("risk_note", "")
    return Submission(
        agent=agent, date="2026-12-31", snapshot_time="15:30", snapshot_hash="h",
        picks=picks, total_position=sum(weights), cash=round(1 - sum(weights), 4),
        max_single_weight=0.40, **kw)


# ---------------------------------------------------------------- 考核口径
def test_next_day_return_weighted():
    sub = _sub("A", ["600519", "000858"], [0.4, 0.6])
    nxt = {"600519": 1650.0, "000858": 132.0}   # +10%, +10%
    prev = {"600519": 1500.0, "000858": 120.0}
    assert next_day_return(sub, nxt, prev) == pytest.approx(0.10)


def test_week_return_and_win_rate():
    assert week_return([0.1, -0.05]) == pytest.approx(0.045)
    assert win_rate([0.1, -0.2, 0.05]) == pytest.approx(2 / 3)
    assert win_rate([]) == 0.0


def test_max_drawdown():
    assert max_drawdown([1.0, 1.2, 0.9, 1.1]) == pytest.approx(0.25)


def test_turnover_half_sum_of_delta():
    assert turnover({"A": 0.4}, {"B": 0.6}) == pytest.approx(0.5)


# ---------------------------------------------------------------- 异常检测
def test_detect_convergence():
    s = [_sub("A", ["1", "2", "3"], [0.3, 0.3, 0.4]),
         _sub("B", ["1", "2", "3"], [0.3, 0.3, 0.4]),
         _sub("C", ["9", "8"], [0.5, 0.5])]
    a = detect_convergence(s)
    assert any(x.kind == "趋同风险" and "A" in x.agents and "B" in x.agents for x in a)
    # C 与他人无重合
    assert not any("C" in x.agents for x in a)


def test_detect_empty_requires_note():
    sub = _sub("A", [], [], risk_note="")
    assert any(x.kind == "空仓" for x in detect_empty([sub]))
    ok = _sub("A", [], [], risk_note="市场无机会，空仓观望")
    assert not any(x.kind == "空仓" for x in detect_empty([ok]))


# ---------------------------------------------------------------- GOV-006 裁定口径
def test_gov006_constants_locked():
    assert config.SNAPSHOT_TIME == "15:40"
    assert config.SUBMIT_DEADLINE == "15:45"
    assert config.CONSECUTIVE_EMPTY_DAYS == 3
    assert config.CONVERGENCE_THRESHOLD == 0.60


def test_detect_convergence_jaccard_boundary():
    # A 与 B 的 Jaccard = 2/4 = 0.50 ≤ 0.60 → 不记趋同
    s = [_sub("A", ["1", "2"], [0.5, 0.5]),
         _sub("B", ["1", "2", "3", "4"], [0.25] * 4)]
    assert not detect_convergence(s)
    # 交集扩到 3 只，Jaccard = 3/4 = 0.75 > 0.60 → 记趋同
    s2 = [_sub("A", ["1", "2", "3"], [0.3, 0.3, 0.4]),
          _sub("B", ["1", "2", "3", "4"], [0.25] * 4)]
    hits = detect_convergence(s2)
    assert any(x.kind == "趋同风险" and "A" in x.agents and "B" in x.agents for x in hits)


def test_detect_consecutive_empty_threshold():
    days = ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"]
    # 连续 3 日空仓 → 记异常
    out = detect_consecutive_empty({"A": set(days[:3])}, days)
    assert any(x.kind == "连续空仓" and "A" in x.agents for x in out)
    # 仅连续 2 日 → 不记
    assert not detect_consecutive_empty({"B": set(days[:2])}, days)
    # 分散空仓（不连续）→ 不记
    assert not detect_consecutive_empty({"C": {days[0], days[2], days[4]}}, days)
    # 未空仓 → 不记
    assert not detect_consecutive_empty({"D": set()}, days)


# ---------------------------------------------------------------- 提交锁定 + 校验
def test_submission_hash_locks_content():
    a = _sub("A", ["600519"], [0.4])
    b = _sub("A", ["600519"], [0.4])
    c = _sub("A", ["600519"], [0.5])  # 权重不同
    assert a.hash == b.hash
    assert a.hash != c.hash


def test_agent_submit_rejects_invalid(tmp_path):
    snap = _snap()
    # 空仓无说明 → 拒绝
    agent = SelectionAgent("A", base_dir=tmp_path)
    with pytest.raises(ValueError, match="空仓"):
        agent.submit(snap, risk_note="")
    # 单票超上限 → 拒绝（用有持仓的策略）
    def strat(s):
        return [Pick("600519", "贵州茅台", 0.3, "动量", 1, "强势")]
    agent2 = SelectionAgent("B", strategy=strat, base_dir=tmp_path / "b")
    with pytest.raises(ValueError, match="超过单票上限"):
        agent2.submit(snap, risk_note="集中度可控", max_single_weight=0.2)


def test_agent_submit_persists_locked(tmp_path):
    agent = SelectionAgent("A", strategy=lambda s: [Pick("600519", "贵州茅台", 0.3, "动量", 2, "强势")],
                           base_dir=tmp_path)
    sub = agent.submit(_snap(), risk_note="集中度可控")
    assert sub.submitted_at and sub.hash
    assert (tmp_path / "2026-12-31.json").exists()


def test_make_agents_isolation(tmp_path):
    from src.experiment.agents import AGENT_IDS
    strategies = {aid: (lambda s, aid=aid: [Pick("600519", "贵州茅台", 0.3, "动量", 1, aid)])
                  for aid in AGENT_IDS}
    agents = make_agents(strategies)
    assert set(agents) == set(AGENT_IDS)
    assert agents["A"].agent_id != agents["B"].agent_id
    assert agents["A"].base_dir != agents["B"].base_dir  # 独立状态目录


# ---------------------------------------------------------------- 台账哈希链
def test_ledger_append_and_verify(tmp_path):
    base = str(tmp_path)
    ledger.append_record("submission", "2026-12-31", {"agent": "A"}, base_dir=base)
    ledger.append_record("score", "2026-12-31", {"agent": "A", "r": 0.1}, base_dir=base)
    assert ledger.verify_chain(base_dir=base)["ok"] is True
    assert len(ledger.read_records(base)) == 2


def test_ledger_tamper_breaks_chain(tmp_path):
    base = str(tmp_path)
    ledger.append_record("submission", "2026-12-31", {"agent": "A"}, base_dir=base)
    path = ledger.ledger_path(base)
    # 篡改 payload
    lines = path.read_text(encoding="utf-8").splitlines()
    d = json.loads(lines[0])
    d["payload"] = {"agent": "B"}
    path.write_text(json.dumps(d, ensure_ascii=False) + "\n", encoding="utf-8")
    assert ledger.verify_chain(base_dir=base)["ok"] is False


# ---------------------------------------------------------------- 快照
def test_build_snapshot_hash_stable():
    rows = [{"code": "600519", "name": "贵州茅台", "close": 1500.0},
            {"code": "000858", "name": "五粮液", "close": 120.0}]
    a = build_snapshot("2026-12-31", rows)
    b = build_snapshot("2026-12-31", rows)
    assert a.hash == b.hash
    assert a.code_to_quote()["600519"].close == 1500.0


def test_snapshot_filters_empty_code():
    snap = build_snapshot("2026-12-31", [{"code": "", "name": "x"}, {"code": "600519", "name": "茅台"}])
    assert len(snap.quotes) == 1


# ---------------------------------------------------------------- 报告
def test_render_report_structure():
    scores = [DailyScore("A", "2026-12-31", next_day_return=0.10, week_return=0.05, rank=1)]
    reviews = [PickReview("A", "600519", "贵州茅台", "动量", 0.10, True)]
    anomalies = [Anomaly("趋同风险", ["A", "B"], "重合度高", "记录")]
    text = render_report("daily", "2026-12-31", scores, reviews, anomalies, "A 领先",
                         observations=["建议自查持仓集中度"])
    for kw in ("日报", "一、成绩表", "二、逐票点评", "三、异常项", "四、一句话结论", "五、观察项"):
        assert kw in text


def test_rank_scores_sorted():
    a = DailyScore("A", "d", next_day_return=0.05)
    b = DailyScore("B", "d", next_day_return=0.20)
    ranked = rank_scores([a, b])
    assert ranked[0].agent == "B" and ranked[0].rank == 1
    assert ranked[1].agent == "A" and ranked[1].rank == 2
