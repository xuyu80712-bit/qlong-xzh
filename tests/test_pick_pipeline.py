"""
选股主链路端到端测试
验证：gain4 输出 → 字段对齐 → 风控过滤 → 落盘
"""
import os
import sys
import datetime
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.components.pick_logic import PickTrigger


class FakeSnapshots:
    """模拟快照管理器（用于测试，绕过真实文件读取）"""
    def __init__(self, df):
        self._df = df
    
    def get_snapshot(self, as_of):
        return self._df


@pytest.fixture
def snapshot_df():
    """模拟快照数据（tdx_client.fetch_market_data 的基础列）"""
    return pd.DataFrame({
        "code": ["sh600001", "sh600002", "sz000003", "sz000004", "sh600005"],
        "name": ["测试A", "测试B", "测试C", "测试D", "测试E"],
        "close": [10.0, 12.5, 3.5, 20.0, 8.0],   # C: 价格过低; D: 价格过高
        "amount": [5e8, 3e8, 2e8, 1e8, 4e8],
        "money_flow": [1e7, -5e6, 2e6, 3e6, 0],  # B: 资金流出; E: 资金为0
    })


@pytest.fixture
def candidates_df():
    """模拟 gain4_pick 的输出"""
    return pd.DataFrame({
        "code": ["sh600001", "sh600002", "sz000003", "sz000004", "sz000005"],
        "name": ["测试A", "测试B", "测试C", "测试D", "测试E"],
        "score": [0.9, 0.8, 0.7, 0.6, 0.5],
        "is_yizi": [False, False, False, False, True],  # E: 一字板
        "seal_proxy": [0.995, 0.995, 0.99, 0.99, 0.99],
        "seal_tier": [2, 2, 1, 1, 2],
    })


def test_execute_pick_filters_correctly(snapshot_df, candidates_df, tmp_path):
    """测试主链路：风控过滤 + 字段对齐 + 落盘"""
    trigger = PickTrigger(output_dir=str(tmp_path))
    # 注入假快照（绕过真实 SnapshotManager 的文件读取）
    trigger._snapshots = FakeSnapshots(snapshot_df)

    selected, rejected, info = trigger.execute_pick(
        candidates_df, 
        as_of="2026-12-28", 
        trigger_label="TEST", 
        save=True
    )

    # 只有 A 通过（价格10元✓ 结构2✓ 资金1e7✓）
    assert len(selected) == 1
    assert selected.iloc[0]["code"] == "sh600001"
    assert len(rejected) == 4

    # 拒绝原因正确
    reasons = dict(zip(rejected["code"], rejected["reject_reason"]))
    assert "Money flow" in reasons["sh600002"]  # B: 资金流出
    assert "Price 3.5" in reasons["sz000003"]   # C: 价格过低
    assert "Price 20.0" in reasons["sz000004"]  # D: 价格过高
    assert "一字板" in reasons["sz000005"]       # E: 一字板

    # 输出文件生成
    files = list(tmp_path.glob("pick_*.csv"))
    assert len(files) == 1
    
    # 审计信息完整
    assert info["as_of"] == "2026-12-28"
    assert info["selected_count"] == 1
    assert info["rejected_count"] == 4


def test_trigger_time_morning_dedup():
    """测试早盘触发去重"""
    trigger = PickTrigger()

    # 09:26 不触发
    t = datetime.datetime(2026, 12, 28, 9, 26)
    assert trigger.is_trigger_time(now=t)[0] is False

    # 09:27 触发
    t = datetime.datetime(2026, 12, 28, 9, 27)
    ok, label = trigger.is_trigger_time(now=t)
    assert ok and label == "MORNING_TRIGGER"

    # 标记后，同日不再触发
    trigger.mark_triggered(label, now=t)
    t = datetime.datetime(2026, 12, 28, 9, 30)
    assert trigger.is_trigger_time(now=t)[0] is False


def test_trigger_time_afternoon_dedup():
    """测试尾盘触发去重"""
    trigger = PickTrigger()

    # 14:29 不触发
    t = datetime.datetime(2026, 12, 28, 14, 29)
    assert trigger.is_trigger_time(now=t)[0] is False

    # 14:30 触发
    t = datetime.datetime(2026, 12, 28, 14, 30)
    ok, label = trigger.is_trigger_time(now=t)
    assert ok and label == "AFTERNOON_TRIGGER"

    # 标记后，同日不再触发
    trigger.mark_triggered(label, now=t)
    t = datetime.datetime(2026, 12, 28, 14, 45)
    assert trigger.is_trigger_time(now=t)[0] is False

    # 15:00 不触发（超出窗口）
    t = datetime.datetime(2026, 12, 28, 15, 0)
    assert trigger.is_trigger_time(now=t)[0] is False


def test_risk_control_uses_config(tmp_path):
    """测试风控阈值从配置读取"""
    # 创建自定义配置文件
    config_file = tmp_path / "test_config.json"
    config_file.write_text('{"risk_min_price": 5.0, "risk_max_price": 20.0}')

    trigger = PickTrigger(config_path=str(config_file))
    
    # 验证阈值已从配置读取
    assert trigger._risk.min_price == 5.0
    assert trigger._risk.max_price == 20.0


def test_enrich_candidates_missing_price(snapshot_df, candidates_df):
    """测试候选股票在快照中找不到价格时的处理"""
    from src.components.data_enrich import enrich_candidates
    
    # 添加一个不在快照中的股票
    extra_candidate = pd.DataFrame({
        "code": ["sh999999"],
        "name": ["幽灵股"],
        "score": [0.5],
        "is_yizi": [False],
        "seal_proxy": [0.99],
        "seal_tier": [1],
    })
    combined = pd.concat([candidates_df, extra_candidate], ignore_index=True)
    
    df, info = enrich_candidates(combined, snapshot_df)
    
    # 幽灵股的价格应为 NaN
    ghost = df[df["code"] == "sh999999"]
    assert len(ghost) == 1
    assert pd.isna(ghost.iloc[0]["price"])
    
    # 审计信息应记录缺失数量
    assert info["missing_price_count"] == 2  # sz000005 和 sh999999 都不在快照中


def test_data_enrich_money_flow_proxy(snapshot_df, candidates_df):
    """测试资金流代理字段（无 money_flow 时用 amount）"""
    from src.components.data_enrich import enrich_candidates
    
    # 移除 money_flow 列，模拟只有 amount 的情况
    snapshot_no_flow = snapshot_df.drop(columns=["money_flow"])
    
    df, info = enrich_candidates(candidates_df, snapshot_no_flow)
    
    # money_flow 应该来自 amount
    assert info["money_flow_source"] == "snapshot.amount (成交额代理，资金约束实际被放宽)"
    assert len(info["warnings"]) > 0
    
    # 验证 money_flow 列存在且非空
    assert "money_flow" in df.columns
    assert df["money_flow"].notna().sum() > 0
