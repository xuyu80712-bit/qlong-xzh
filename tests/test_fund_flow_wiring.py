"""③ 资金流接线测试：data_enrich 三级优先 + pick_logic fetcher 构建。

覆盖：
- 快照 money_flow 列优先（批量、免费）
- 快照无 money_flow 时启用 fund_fetcher（逐票、可失败）
- fund_fetcher 单票失败 → NaN + 审计警告，不影响其他票
- max_fund_fetch 上限保护（防配额爆炸）
- 无 fetcher 时回退成交额代理（向后兼容）
- make_tdx_fund_fetcher 代码前缀适配（sh600000 → 600000）
"""
import sys
import types

import pandas as pd
import pytest

from src.components.data_enrich import enrich_candidates


def _mk_snapshot(with_money=False, with_amount=True):
    df = pd.DataFrame([
        {"code": "sh600000", "close": 10.0},
        {"code": "sz000001", "close": 12.0},
        {"code": "sh600519", "close": 8.0},
    ])
    if with_money:
        df["money_flow"] = [1e6, -2e6, 5e5]
    if with_amount:
        df["amount"] = [1e8, 2e8, 3e8]
    return df


def _mk_candidates():
    return pd.DataFrame({
        "code": ["sh600000", "sz000001", "sh600519"],
        "score": [9.0, 8.0, 7.0],
        "seal_proxy": [0.995, 0.96, 0.99],
    })


# ---------------------------------------------------------------- 三级优先
def test_snapshot_money_flow_has_priority():
    df, info = enrich_candidates(_mk_candidates(), _mk_snapshot(with_money=True))
    assert "真实资金流" in info["money_flow_source"]
    assert df.loc[df["code"] == "sh600000", "money_flow"].iloc[0] == 1e6


def test_fetcher_used_when_snapshot_has_no_flow():
    calls = []

    def fetcher(code):
        calls.append(code)
        return {"net_inflow": 123456.0}

    df, info = enrich_candidates(
        _mk_candidates(), _mk_snapshot(with_money=False), fund_fetcher=fetcher)
    assert set(calls) == {"sh600000", "sz000001", "sh600519"}
    assert "fund_fetcher" in info["money_flow_source"]
    assert (df["money_flow"] == 123456.0).all()
    assert not info["warnings"]


def test_fetcher_single_failure_yields_nan_and_warning():
    def fetcher(code):
        if code == "sz000001":
            raise ValueError("资金流向无记录")
        return {"net_inflow": 1.0}

    df, info = enrich_candidates(
        _mk_candidates(), _mk_snapshot(with_money=False, with_amount=False),
        fund_fetcher=fetcher)
    assert df.loc[df["code"] == "sz000001", "money_flow"].isna().all()
    assert df.loc[df["code"] == "sh600000", "money_flow"].iloc[0] == 1.0
    assert any("资金流获取失败" in w for w in info["warnings"])


def test_fetcher_net_inflow_none_counts_as_failure():
    def fetcher(code):
        return {"net_inflow": None}  # 接口通但无数据

    df, info = enrich_candidates(
        _mk_candidates(), _mk_snapshot(with_money=False, with_amount=False),
        fund_fetcher=fetcher)
    assert df["money_flow"].isna().all()
    assert any("获取失败/无记录" in w for w in info["warnings"])


def test_max_fund_fetch_cap():
    cands = pd.DataFrame({
        "code": [f"sh6000{i:02d}" for i in range(10)],
        "score": range(10),
        "seal_proxy": [0.99] * 10,
    })
    calls = []

    def fetcher(code):
        calls.append(code)
        return {"net_inflow": 1.0}

    df, info = enrich_candidates(
        cands, _mk_snapshot(with_money=False, with_amount=False),
        fund_fetcher=fetcher, max_fund_fetch=3)
    assert len(calls) == 3                      # 只抓前 3 只
    assert df["money_flow"].isna().sum() == 7   # 其余置 NaN
    assert any("上限" in w for w in info["warnings"])


def test_no_fetcher_falls_back_to_amount_proxy():
    df, info = enrich_candidates(_mk_candidates(), _mk_snapshot(with_money=False))
    assert "代理" in info["money_flow_source"]
    assert df.loc[df["code"] == "sh600000", "money_flow"].iloc[0] == 1e8
    assert any("成交额" in w for w in info["warnings"])


def test_no_source_at_all_yields_nan():
    df, info = enrich_candidates(
        _mk_candidates(), _mk_snapshot(with_money=False, with_amount=False))
    assert df["money_flow"].isna().all()
    assert info["money_flow_source"] == "none"


# ---------------------------------------------------------------- fetcher 构建
def test_make_tdx_fund_fetcher_strips_prefix(monkeypatch):
    fake_mod = types.ModuleType("src.data.tdx_client")

    class FakeClient:
        def capital_flow(self, code):
            return {"net_inflow": 999.0, "echo_code": code}

    fake_mod.get_client = lambda: FakeClient()
    monkeypatch.setitem(sys.modules, "src.data.tdx_client", fake_mod)

    from src.components.pick_logic import make_tdx_fund_fetcher
    fetch = make_tdx_fund_fetcher()
    r = fetch("sh600000")
    assert r["echo_code"] == "600000"      # 前缀已剥离
    assert r["net_inflow"] == 999.0
    r2 = fetch("000001")                    # 裸代码原样通过
    assert r2["echo_code"] == "000001"


def test_pick_trigger_accepts_fund_fetcher():
    from src.components.pick_logic import PickTrigger

    def fetcher(code):
        return {"net_inflow": 1.0}

    t = PickTrigger(fund_fetcher=fetcher)
    assert t.fund_fetcher is fetcher
