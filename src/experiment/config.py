"""实验配置：四路通道登记、考核口径、红线常量。

治理收口（GOV-005）：四路 = LocModel / QwenGoStocks / RaccoonStocks / finance-select。
- QwenGoStocks（LIMIT-UP LAB）：单独放行，系统只复查结果（读提交、算分、出报告、检异常）；
- LocModel / RaccoonStocks / finance-select：接入、口径对齐、统一考核、异常检测；
- 主系统只复查、不干预：不改阈值、不改窗口、不暗示方向、不替它选股。
LIMIT-UP LAB 是 QwenGoStocks 的内部策略分支，不单列第五路，月度归因时单独说明。

口径在实验期间（一个月）内锁定，不可修改；发现重大问题只记录、上报，不擅自变更。
"""
from typing import Dict, Final, List

# 四路通道（治理收口：四路=四路，不存在第五路）
CHANNELS: Final = ("LocModel", "QwenGoStocks", "RaccoonStocks", "finance-select")

# 只复查通道：系统对其只读提交、算分、出报告、检异常，不下任何策略指令
REVIEW_ONLY_CHANNELS: Final = ("QwenGoStocks",)

# 各通道提交档案路径（相对仓库根），slot -> 路径模板；YYYYMMDD 由调用方替换
# 对齐项 1：落盘路径登记，不改其格式、不补数据
# 每个 slot 可登记多个候选路径（按顺序取第一个存在的），对应各通道实际落盘位置。
CHANNEL_PATHS: Final = {
    "LocModel": {
        "morning": "LocModel/submissions/submission_{date}.json",
        "tail": "LocModel/tail_picks/{date}_1430.json",
    },
    "QwenGoStocks": {"morning": "QwenGoStocks/runs/{date}_morning.json",
                     "tail": "QwenGoStocks/runs/{date}_tail.json"},
    "RaccoonStocks": {"morning": "RaccoonStocks/runs/{date}_morning.json",
                      "tail": "RaccoonStocks/runs/{date}_tail.json"},
    "finance-select": {"morning": "finance-select/data/picks/{date}_0927.json",
                       "tail": "finance-select/submissions/{date}_1430.json"},
}

# 追加候选路径（按顺序回退）：同一 slot 若前者不存在，依次尝试这些
CHANNEL_PATH_FALLBACKS: Final = {
    "LocModel": {"morning": ["LocModel/picks/{date}_927.json"],
                 "tail": ["LocModel/submissions/submission_{date}.json"]},
    "QwenGoStocks": {},
    "RaccoonStocks": {},
    "finance-select": {"morning": ["finance-select/submissions/{date}_0927.json"],
                       "tail": ["finance-select/data/picks/{date}_1430.json"]},
}

# 考核口径登记（对齐项 2）：各通道买点/卖点/股票池/收益计算/提交时间，只登记不强统一
CHANNEL_METRICS: Final = {
    "LocModel": {"buy": "9:27 竞价参考价", "sell": "次日 10:00 卖出",
                 "pool": "沪深主板 4~15 元", "return": "参考价→次日卖出价",
                 "submit_time": "09:27 竞价"},
    "QwenGoStocks": {"buy": "开盘参考价", "sell": "次日 10:00 卖出",
                     "pool": "沪深主板 4~15 元（打板分支）", "return": "参考价→次日卖出价",
                     "submit_time": "09:27 竞价"},
    "RaccoonStocks": {"buy": "09:27 竞价参考价", "sell": "次日 10:00 卖出",
                      "pool": "沪深主板 4~15 元", "return": "参考价→次日卖出价",
                      "submit_time": "09:27 竞价"},
    "finance-select": {"buy": "T 日开盘价", "sell": "T+1 收盘",
                       "pool": "沪深主板 4~15 元", "return": "开盘价→收盘价",
                       "submit_time": "09:27 竞价"},
}

# 统一数据时点：GOV-006 裁定官方口径 = 15:40 快照（pool_{date}.json 实测 15:40:54 生成，
# 原「15:30 快照」字面与文件系统冲突，作废）。提交截止 15:45。
SNAPSHOT_TIME: Final = "15:40"
SUBMIT_DEADLINE: Final = "15:45"

# 理由标签（提交档案 reason 归类用）
REASON_LABELS: Final = ("动量", "反转", "基本面", "事件驱动", "打板", "其他")

# ---------------------------------------------------------------- 考核口径（锁定）
# GOV-006 裁定：统一口径为「唯一正式排名口径」；通道自有口径（CHANNEL_METRICS 登记的
# 竞价/开盘买、次日 10:00 卖）只作辅助留痕、不参与排名。
# 次日收益率：T 日收盘建仓、T+1 日收盘结算，组合加权（(next/prev - 1) * w）。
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

# 单票权重 / 仓位约束（异常判定阈值，GOV-006 写死）
MAX_SINGLE_WEIGHT: Final = 0.40  # 单票最大权重默认上限（红线：单票满仓需自评说明）
CONVERGENCE_THRESHOLD: Final = 0.60  # Jaccard 相似度 >0.60 标记趋同风险
CONSECUTIVE_EMPTY_DAYS: Final = 3  # 连续空仓 >=3 个交易日需风险自评说明

# 考核口径锁定：运行期禁止修改（测试通过快照对比保证）
LOCKED_METRIC_KEYS: Final = tuple(sorted(METRICS))


def metric_formula(name: str) -> str:
    """返回某项考核口径的公式说明；未知项返回空串。"""
    return METRICS.get(name, "")


def locked_metrics() -> Dict[str, str]:
    """返回锁定的考核口径副本（调用方只读，不得修改 METRICS 本身）。"""
    return dict(METRICS)


def is_review_only(channel: str) -> bool:
    """该通道是否为「只复查」通道（系统只读结果，不下策略指令）。"""
    return channel in REVIEW_ONLY_CHANNELS


def channel_submission_paths(channel: str) -> Dict[str, str]:
    """返回某通道 morning/tail 提交路径模板。"""
    return CHANNEL_PATHS.get(channel, {})


def channel_metrics(channel: str) -> Dict[str, str]:
    """返回某通道登记的考核口径（买点/卖点/股票池/收益/提交时间）。"""
    return CHANNEL_METRICS.get(channel, {})
