# 千问Go 独立股票选股工作区

与 `src/strategy/`、`RaccoonStocks/` 并列的只读观察通道：不修改系统代码、配置、档案与调度，不联网取数、不自动下单。技能规范见宿主技能 `qwengo-independent-stock-select`。

## 目录
- `selector.py`：唯一入口，支持 `morning` / `tail` / `review` / `adaptive` / `weekly`
- `rules.json`：我方选股门槛、权重与自适应参数（自 2026-12-30 起基线 v1；后续按滚动成功率自动升版本）
- `runs/<YYYYMMDD>_<mode>.json`：结构化选股留痕
- `reports/<YYYYMMDD>_<mode>.md`：可读观察报告
- `records/ledger.json`：个股台账（入选日/时段/入选价/研究分/规则版本 + 当日表现 + 次日验证）
- `reviews/<YYYYMMDD>_review.json|md`：每日复盘（当日入选、次日验证结算、滚动成功率、自动调参结论）
- `weekly/weekly_<start>_<end>.json|md`：周总结

## 执行
```bash
cd G:/qlong-xzh
python QwenGoStocks/selector.py morning                      # 仅 09:30-11:59 有效
python QwenGoStocks/selector.py tail                         # 仅 14:30-14:57 有效
python QwenGoStocks/selector.py review [--date YYYYMMDD]     # 每日复盘 + 自动调参
python QwenGoStocks/selector.py adaptive [--date YYYYMMDD]   # 只调参
python QwenGoStocks/selector.py weekly [--date YYYYMMDD]     # 周总结
```
时段外脚本拒绝运行；`--force --date YYYYMMDD` 仅用于离线诊断，结果不代表当时推荐。复盘/周总结需读 parquet，宿主解释器无 pandas 时会自动切换到带 pandas 的 Python 3.12。

## 定时（宿主定时助手，Asia/Shanghai，周一至周五）
- 千问Go独立选股·早盘：09:50
- 千问Go独立选股·尾盘：14:48（避开系统 14:30 尾盘选股及其终审落盘时点）
- 千问Go独立选股·每日复盘：16:15（待 `var/factor_cache/raw/<YYYYMMDD>.parquet` 落盘，通常 15:50 后生成）
- 千问Go独立选股·周总结：周五 16:45

系统调度时间参照：09:24 采样 / 09:27 竞价 / 09:30 首板热度三选 / 14:20 活股池 / 14:30 尾盘选股 / 15:12 热点主线。本通道刻意错峰，读取系统已落盘结果。

## 独立门槛（v1 基线）
- 早盘：竞价档案 ranked ∩ 终审 approved；沪深主板、非 ST、4—15 元、主线强度 ≥50、热度分 ≥45、竞价高开 0%—6%、涨幅 -3%—<9.5%、主力净额 >0；最多 3 只。
- 尾盘：清单 retained_codes ∩ 终审 approved ∩ 当日午后（13:00 后）资金快照 watchlist；涨幅 2%—5%、主力净额 >0 且净额占比 ≥2%、剔除封板/背离、清单主线须匹配；最多 3 只。
- 任何档案缺失、日期不符、终审未通过则 `no_pick`，失败关闭，不用早盘快照冒充尾盘证据。

## 复盘与自动调参
- 每日复盘：把选股留痕幂等同步进 `records/ledger.json`，用当日收盘行情记录入选表现；对上一交易日入选的股票用今日收盘做 **次日验证**（入选价 → 次日收盘，收益 >0 记胜）。
- 滚动成功率：取最近 `adaptive.window` 个已完成次日验证的样本，计算胜率与平均收益。
- 自动调参（只改 `QwenGoStocks/rules.json`，升版本并写 changelog，同日只调一次）：
  - 样本 < `min_samples`（5）→ 维持不变；
  - 胜率 ≥60% 且均收益 >0 → 放宽（门槛小幅下调）；
  - 胜率 ≤40% 且均收益 <-1% → 收紧（门槛小幅上调、最多只数下调）；
  - 其余中性区间 → 维持不变；所有改动受 `adaptive.bounds` 约束。

## 统一提交格式与考核纪律（2026-12-31 老板指令）
- 完整规范见 `AGENT-REVIEW/SUBMISSION_FORMAT.md`；早盘 09:32 前、尾盘 **14:32 前**落盘，迟交记入次日移交考核。
- 选股价格硬门槛 **4.00—15.00 元**（与 `rules.json` 一致），超出即剔除、不硬凑；每份档案补齐 `channel`/`slot`/`generated_at`/`price_range`/`price_check`/`reference_price`/`price_in_range`。
- 14:32 由考核层统计四路同名票；次日 10:15 移交考核单，只在本目录自主进化。
- **主系统 `src/`、`config/`、`var/`、`output/` 为只读参考文件夹，禁止修改**；不得改他路目录。

## 声明
仅为研究观察，不构成投资建议。上游时点、字段口径以系统档案为准，未核实可交易性与最新公告前不应据此交易。
