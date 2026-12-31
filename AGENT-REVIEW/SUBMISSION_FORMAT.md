# 四路独立智能体 · 早盘/尾盘统一提交格式规范

> 下达人：老板｜生效日：2026-12-31（2026 年最后一个交易日），自下一交易日 2027-01-04 起强制执行
> 适用范围：`LocModel`、`QwenGoStocks`、`RaccoonStocks`、`finance-select` 四路独立智能体
> 性质：提交纪律与考核口径；不构成投资建议，不自动下单。

## 一、铁律（一票否决）

1. **主系统只作只读参考文件夹**：`G:/qlong-xzh/src/`、`config/`、`var/`、`output/`、`research/`、`docs/` 以及主系统定时任务（09:30 热度三选、15:50 次日4%终审等）为四路的参考来源，**只读，禁止修改任何文件、阈值、排序、档案与调度**。
2. **四路各自独立**：不得修改他路目录的代码、阈值、档案与调度；每路只改自己目录内的规则、台账与说明。
3. **进化权限**：只依据次日移交的考核单调整本通道自有规则；达标也只产出《系统修正提案》草案，须人工复核与 R5 独立审批，禁止自动改主系统。
4. **诚实留痕**：盘中没出够就少出或 `no_pick`，不硬凑；收盘后补算、凌晨预演不得冒充当日盘中出票。

## 二、价格与股票池硬门槛（四路统一）

| 项目 | 统一要求 |
|---|---|
| 选股价格 | **4.00 元 ≤ 提交参考价 ≤ 15.00 元**（含边界）；超出直接剔除，不得因凑数放宽 |
| 板块 | 仅沪深主板 `600/601/603/605/000/001/002/003`；剔除创业板 300/301、科创板 688/689、北交所 4/8/920 |
| 排除 | ST / *ST / 退市标识、银行/证券/保险/多元金融（各通道另有更严门槛时从其规定） |
| 校验 | 每只票必须写 `price_in_range: true` 与 `reference_price`；统计脚本逐只复核，超限标 `price_violation` 并计入次日考核 |

参考价口径沿用各通道既有定义（早盘竞价/开盘快照价、尾盘 14:30 快照价或收盘价），不要求四路统一成交价，但必须可追溯到数据源与时点。

## 三、早盘与尾盘提交时点

| 时段 | 出票窗口 | 最晚落盘时点 | 统计节点 |
|---|---|---|---|
| 早盘 `morning` / `0927` | 09:15—11:35（目标 09:27） | 09:32 前 | 并入次日移交考核 |
| 尾盘 `tail` / `1430` | 14:25—15:00（目标 14:30） | **14:32 前** | **14:32 重合统计** |

- 14:32 统计以「落盘时间 ≤ 14:32」为按时提交；晚于 14:32 的档案记 `late_submission`，只入全量留痕、不计入按时通道重合，并写入次日移交考核单。
- 当日无合格票时，仍须按时落盘 `no_pick` 档案，写明 `status: "no_pick"` 与原因，不得空文件、不得缺席。

## 四、统一提交格式（JSON，兼容既有档案路径）

各通道**落盘路径保持不变**，以便 15:55 复盘、14:32 统计与次日移交共用：

| 通道 | 早盘档案 | 尾盘档案 |
|---|---|---|
| LocModel | `LocModel/picks/<YYYYMMDD>_927.json` | `LocModel/tail_picks/<YYYYMMDD>_1430.json` |
| QwenGoStocks | `QwenGoStocks/runs/<YYYYMMDD>_morning.json` | `QwenGoStocks/runs/<YYYYMMDD>_tail.json` |
| RaccoonStocks | `RaccoonStocks/runs/<YYYYMMDD>_morning.json` | `RaccoonStocks/runs/<YYYYMMDD>_tail.json` |
| finance-select | `finance-select/data/picks/<YYYYMMDD>_0927.json` | `finance-select/data/picks/<YYYYMMDD>_1430.json` |

每份档案必须包含以下统一字段（可保留各通道原有额外字段，不得删改既有复盘依赖字段）：

```json
{
  "channel": "LocModel | QwenGoStocks | RaccoonStocks | finance-select",
  "slot": "morning | tail",
  "trade_date": "YYYYMMDD",
  "generated_at": "YYYY-MM-DDTHH:MM:SS+08:00",
  "status": "picks | no_pick",
  "rule_version": "本通道规则版本",
  "reference_source": "只读参考的主系统/市场数据路径与快照时点",
  "price_range": [4.0, 15.0],
  "price_check": "all_pass | violation",
  "picks": [
    {
      "rank": 1,
      "code": "600000",
      "name": "股票简称",
      "reference_price": 0.0,
      "price_in_range": true,
      "score": 0.0,
      "reason": "选股理由（可量化依据）",
      "risk": "风险点或数据缺口"
    }
  ],
  "no_pick_reason": "仅 status=no_pick 时填写"
}
```

字段兼容映射（既有档案不必全量重写，但新产出必须逐步补齐统一字段）：

| 统一字段 | LocModel | QwenGoStocks / RaccoonStocks | finance-select |
|---|---|---|---|
| `generated_at` | `generated_at` | `run_at` | 档案 mtime / `generated_at` |
| `reference_price` | `ref_price` / `price` / `now` | `price` / `snapshot_price` | `price` / `buy_price` |
| `code` | `code` / `ts_code`（去后缀） | `code` / `ts_code`（去后缀） | `ts_code`（去后缀） |
| `reason` | `reasons` | `reasons` / `selection_reason` | `why` |
| `risk` | `risks` | `risk` | `risk` / `notes` |

## 五、14:32 重合统计（我方执行，四路配合）

- 执行时点：每个交易日 **14:32**，由 `AGENT-REVIEW/overlap_1432.py` 只读扫描四路当日档案。
- 输出：`AGENT-REVIEW/overlap/<YYYYMMDD>_1432.md` 与 `.json`。
- 统计内容：按 `morning` / `tail` 分别找出 **≥2 个通道选出同一只股票** 的重合清单（代码、名称、命中通道、各通道参考价、价格合规），另列按时提交与迟到/缺交通道。
- 重合票是交叉验证信号，不是自动合并推荐；不据此改主系统。

## 六、次日移交考核与自主进化

- 执行时点：次日 **10:15**（10:00 卖出价采集之后），由 `AGENT-REVIEW/handover.py` 生成 `AGENT-REVIEW/handover/<YYYYMMDD>_handover.md` 与 `.json`。
- 移交内容（**只做数据交接**）：上一交易日四路提交合规（按时率、4—15 元价格合规、档案完整度）、尾盘重合票、次日 10:00 结算档案是否落盘。
- 各通道**必须读取本通道考核段**，只在自己目录内自主进化（调本通道规则/打分/门槛），样本门槛未达则只记录不调参；严禁改主系统与他路。
- **成绩判定已停用（GOV-006 §七 E2，2027-01-01 批准）**：`AGENT-REVIEW/handover.py` 的「复盘摘要引用/逐通道进化要求」、`AGENT-REVIEW/review.py` 的「优秀准入门槛」、`AGENT-REVIEW/weekly_score.py` 的周评分与优秀门槛，一律不再输出成绩、排名与门槛结论（脚本内 `SCORING_OUTPUT_ENABLED = False`）。
- 四路正式成绩、排名、异常判定与周报/月报的**唯一出口** = 主系统复盘智能体（`src/experiment`）发布的复盘日报/周报/月报；本规范只保留过程留痕与数据交接。

## 七、免责声明

本规范为研究纪律与过程考核口径，所有参考价均为盘中快照或开盘价，不是实际成交价；不构成投资建议。市场有风险，投资需谨慎。
