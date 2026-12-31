# 小浣熊独立股票研究工作区

这是与 `src/strategy/`、`LocModel/` 并列的只读观察通道：**09:27 早盘**与 **14:30 尾盘**各输出最多 3 只研究候选，逐只写明选股理由；两条通道统一在**次一交易日 10:00** 卖出验证。只调整本目录自己的策略，主系统 `src/`、`LocModel/` 与系统调度不被修改，不自动下单。

规则版本 `rules/v1.1.json`（2026-12-31 起），自适应策略 `rules/adaptive-v1.1.json`，本通道策略调整配置 `rules/strategy-config.json`。旧版 `v1.0` 与历史运行档案保留不动。

## 每日时间表

| 北京时间 | 动作 | 入口 |
|---|---|---|
| 工作日 09:00 | 盘前自检：规则、数据源、当日档案是否可写 | `self_check.py --date YYYYMMDD` |
| 工作日 09:27 | 早盘推荐，最多 3 只 | `selector.py morning --wait 120` |
| 工作日 10:00 | 卖出验证：卖出前一交易日早盘/尾盘推荐 | `sell_1000.py --date YYYYMMDD --live` |
| 工作日 10:00 后 | 当日总结 + 本通道策略调整 | `daily_summary.py --date YYYYMMDD` |
| 工作日 14:30 | 尾盘推荐，最多 3 只 | `selector.py tail --wait 240` |
| 工作日 17:10 | 回填缺失的 10:00 价并出最终总结 | `sell_1000.py --backfill` + `daily_summary.py --final` |

09:25 竞价结束；09:27 任务等待系统 `var/auction_picks/<YYYY-MM-DD>_first_board.json` 落盘，校验时点与新鲜度后读取。14:30 任务等待系统 `output/尾盘选股_<YYYYMMDD>.md` 落盘。`--wait` 只等待上游文件，不生成、不补造数据；上游缺失、过期或候选不足一律 `no_pick`，不硬凑三只。

## 执行命令

```bash
cd G:/qlong-xzh/RaccoonStocks
"$BOX_AGENT_PYTHON" self_check.py --date 20261231
"$BOX_AGENT_PYTHON" selector.py morning --wait 120
"$BOX_AGENT_PYTHON" selector.py tail --wait 240
"$BOX_AGENT_PYTHON" sell_1000.py --date 20261231 --live
"$BOX_AGENT_PYTHON" daily_summary.py --date 20261231
"$BOX_AGENT_PYTHON" sell_1000.py --date 20261231 --backfill
"$BOX_AGENT_PYTHON" daily_summary.py --date 20261231 --final
```

回放使用 `selector.py ... --replay --now <ISO时间>`，只写 `replay/`，**不计入正式成绩**。同日正式 `runs/`、`reports/` 不覆盖，避免静默改写留痕。

## 10:00 卖出与成功率

- **早盘 09:27 推荐**：次一交易日 10:00 卖出。
- **尾盘 14:30 推荐**：次一交易日 10:00 卖出。
- 10:00 任务优先用东方财富妙想实时行情（只读，标准库实现）抓卖出价；失败则标记 `pending_backfill`，不伪造。17:10 用 Tushare `stk_mins` 1 分钟线回填 10:00 收盘价（当前账户有频率限制，能回填多少记多少）。
- 主成功率：`10:00 卖出价 > 选股快照参考价`。同时报告 `>=4%` 比例和平均收益。
- 原始卖出留痕：`sales/<YYYYMMDD>_1000.json` / `.md`；每日总结：`daily/<YYYYMMDD>_1000.json` / `.md`；累计台账：`performance/ledger.json`。
- 只统计本通道 `runs/` 实际选出的股票；`no_pick` 不是失败交易；未验证记录不进入胜率分母，不填 0。

## 本通道策略调整

`daily_summary.py` 只在本通道样本达到门槛时调整 `rules/local_override.json`：

- 本地策略门槛：至少 10 条可核实卖出记录、5 个出票交易日、覆盖率 ≥80%。
- 10:00 胜率低于 40%：下一交易日研究分下限 +5（上限 85）、最多候选数 -1（下限 1）。
- 10:00 胜率高于 60% 且平均收益 >1%：下一交易日研究分下限 -5（下限 0）、最多候选数 +1（上限 3）。
- 40%—60% 或样本不足：保持，不调参。
- 覆盖规则通过 `selector.current_rule(day)` 合并，且只在 `effective_from` 之后生效；不修改 `src/`、`LocModel/` 或系统调度。

## 对主系统的意见

只有本通道结果成熟才输出主系统选股建议：至少 20 条可核实记录、10 个出票交易日、跨 2 周、覆盖率 ≥80%。未达到时 `daily_summary.py` 只写“结果未成熟，暂不提出主系统选股意见”，不生成 `suggestions/` 文件。达到后才生成 `suggestions/system_<YYYYMMDD>.md`，仍不自动修改主系统。

## 09:00 自检

`self_check.py` 检查交易日、规则版本、当日 `runs/` 是否已被占用、前一交易日早盘/尾盘档案、系统 09:27/14:30 数据目录、Tushare/妙想凭证是否存在（不输出内容），写入 `selfcheck/<YYYYMMDD>_0900.json` / `.md`。发现当日档案已存在会标记 `blocked`，避免 09:27/14:30 被旧文件挡住。

## 数据源边界

- 09:27 与 14:30 只读系统已落盘快照，不伪装成 Tushare 实时数据；系统快照可能复用 09:24 竞价末段价或处于尾盘降级口径，`sources` 与每只候选 `risk` 会保留说明。
- 10:00 实时卖出价优先用妙想 `mx_ashare_finance_data`；Tushare `stk_auction`、`rt_k` 当前无权限，`stk_mins` 只用于收盘后回填且有频率限制。
- 本目录不保存 token；只在运行时从系统配置读取，不输出凭据。

## 当前状态

- 2026-12-31 凌晨手动触发的 09:27/14:30 测试已移入 `manual_tests/20261231_offwindow/`，不计成绩。
- 正式 `runs/` 仅保留 `20261230_morning.json` 历史 no_pick；当前没有可评价的实盘成绩。
- 定时任务需在宿主创建窗口点击保存后才算注册；首次真实运行后回读 `runs/`、`sales/`、`daily/` 与调度库再确认。

## 文件地图

| 路径 | 用途 |
|---|---|
| `selector.py` | 09:27 / 14:30 独立选股、评分、理由、报告 |
| `sell_1000.py` | 次一交易日 10:00 卖出验证与回填 |
| `daily_summary.py` | 10:00 胜率日报、本通道策略调整、主系统意见成熟度门槛 |
| `self_check.py` | 09:00 盘前自检 |
| `mx_quote.py` / `tushare_minute.py` | 10:00 实时行情 / 分钟线回填 |
| `review.py` | 旧版 T+1 收盘复盘与周报（保留兼容） |
| `rules/` | v1.1、adaptive-v1.1、strategy-config、local_override、active |
| `runs/` / `reports/` | 正式选股留痕与中文报告 |
| `sales/` | 10:00 卖出原始留痕 |
| `daily/` / `performance/` | 每日总结与累计台账 |
| `selfcheck/` | 09:00 自检 |
| `suggestions/` | 结果成熟后的主系统意见（未成熟不生成） |
| `tests/` | 21 项确定性单测 |

> 仅为研究观察，不构成投资建议。市场有风险，实际交易决策由用户自行作出。
