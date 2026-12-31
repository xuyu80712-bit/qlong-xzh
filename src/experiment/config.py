"""实验配置：考核口径、股票池规则、理由标签、红线常量。

口径在实验期间（一个月）内锁定，不可修改；发现重大问题只记录、上报，不擅自变更。
"""
from typing import Dict, Final

# 四体标识
AGENT_IDS: Final = ("A", "B", "C", "D")

# 理由标签（DEC-001 规定）
REASON_LABELS: Final = ("动量", "反转", "基本面", "事件驱动", "其他")

# 统一数据时点（DEC-001 规定每日 15:30 快照）
SNAPSHOT_TIME: Final = "15:30"

# ---------------------------------------------------------------- 考核口径（锁定）
# 次日收益率：T 日提交组合，T+1 日以 T 日收盘价建仓、T+1 日收盘价结算，组合加权。
# 周累计收益：本周每日收益 (1+r) 连乘 - 1。
# 最大回撤：资金曲线从历史峰值到当前净值的最大跌幅。
# 胜率：盈利票数 / 参与考核票数。
# 换手率：相对上一交易日组合的权重变动之和 / 2。
METRICS: Final = {
    "next_day_return": "次日收益率（T 日收盘建仓、T+1 日收盘结算的组合加权收益）",
    "week_return": "周累计收益（本周每日收益复利连乘 - 1）",
    "max_drawdown": "最大回撤（资金曲线峰值到谷值的最大跌幅）",
    "win_rate": "胜率（盈利票数 / 参与考核票数）",
    "turnover": "换手率（相对上一日组合权重变动之和 / 2）",
}

# 单票权重 / 仓位约束（异常判定阈值）
MAX_SINGLE_WEIGHT: Final = 0.40  # 单票最大权重默认上限（红线：单票满仓需自评说明）
CONVERGENCE_THRESHOLD: Final = 0.60  # 与其他体重合 >60% 标记趋同风险

# 考核口径锁定：运行期禁止修改（测试通过快照对比保证）
LOCKED_METRIC_KEYS: Final = tuple(sorted(METRICS))


def metric_formula(name: str) -> str:
    """返回某项考核口径的公式说明；未知项返回空串。"""
    return METRICS.get(name, "")


def locked_metrics() -> Dict[str, str]:
    """返回锁定的考核口径副本（调用方只读，不得修改 METRICS 本身）。"""
    return dict(METRICS)
