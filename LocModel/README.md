# LocModel — 独立选股系统（v1.1，2026-12-31）

与 `qlong-xzh` 主系统**并行独立**的每日选股系统：每天早盘 **09:27** 与尾盘 **14:30** 各输出 3 只股票、
给出完整理由与风险，**次日 10:00 卖出验证**，每天总结并自我进化规则。

> 只读主系统资源（行情缓存 / 主线快照 / 活跃股池）；不修改主系统任何文件。
> 选股结果仅为研究记录，不构成投资建议。

## 一、快速开始

```powershell
cd G:\qlong-xzh
# 早盘 9:27
python LocModel\scheduler\run_morning.py
# 尾盘 14:30
python LocModel\scheduler\run_tail.py
# 次日 10:00 卖出验证 + 每日总结（10:00）
python LocModel\scheduler\run_verify.py

# 指定日期 / 试运行（不写台账）
python -m engine.morning --date 20261231 --dry-run
python -m engine.tail    --date 20261231 --dry-run
```

计划任务（工作日）：

| 任务名 | 时间 | 脚本 | 作用 |
|---|---|---|---|
| `LocModel_SelfCheck_0900` | 09:00 | `LocModel\scheduler\run_selfcheck.py` | 盘前自检（数据源/规则/任务/待验证） |
| `QLong_Morning_Pick_927` | 09:27 | `LocModel\scheduler\run_morning.py` | 早盘出票 3 只 |
| `LocModel_SellVerify_1000` | 10:00 | `LocModel\scheduler\run_verify.py` | 次日 10:00 卖出验证 + 每日总结 + 自动调参 |
| `LocModel_Tail_Pick_1430` | 14:30 | `LocModel\scheduler\run_tail.py` | 尾盘出票 3 只 |
| `LocModel_Evolve_1550` | 15:50 | `LocModel\scheduler\run_evolve.py` | 自我进化（样本足够时自动改规则） |

> 旧 `QLong_Tail_Pick_1430`（live_pool 版尾盘）已停用；旧 15:40 验证任务已改为 10:00 的 `LocModel_SellVerify_1000`。

## 二、目录结构

| 路径 | 作用 |
|---|---|
| `config/rules.json` | **规则参数**（价格区间、连板、gap、换手、打分权重、验证阈值） |
| `config/rules.py` | 规则加载/合并 |
| `data/__init__.py` | 数据接入：交易日历、东财涨停池、同花顺热榜、主线快照 |
| `data/quotes.py` | 实时行情：腾讯 qt.gtimg.cn（主）→ 东财 push2（备） |
| `core/scoring.py` | 打分引擎：早盘 / 尾盘四维评分，产出**理由与风险** |
| `core/ledger.py` | 选股账本 `ledger/picks_ledger.json`（append-only） |
| `core/verify.py` | T+1 次日收盘验证（hit/partial/miss + 盘中≥4%） |
| `core/stats.py` | 统计（槽位/评分档/主线）与**改进意见** `suggestions/` |
| `core/reasons.py` | 每日理由文档 `daily/*.md` |
| `engine/morning.py` | 早盘 9:27 引擎 |
| `engine/tail.py` | 尾盘 14:30 引擎 |
| `engine/temperature.py` | 市场温度（breadth + 涨停家数 + 封住率）与仓位政策 |
| `picks/{date}_927.json` | 早盘出票（3 只，含理由/风险/指标） |
| `tail_picks/{date}_1430.json` | 尾盘出票（3 只） |
| `daily/{date}_morning.md` 等 | 人类可读理由文档 |
| `verify/` | 验证报告 |
| `ledger/` | 选股账本 |
| `suggestions/` | 改进意见 |

## 三、选股规则（一票否决 → 打分 → 取前 3）

**共同硬门槛**：主板（60x/000/001/002/003）· 价格 4~15 元 · 非 ST/退市 · 非银行证券保险 ·
非人工黑名单（`pool/blocklist.json`）· 未封涨停（买不到的不推）· 成交量 ≥ 3000 万 · 换手健康。

**早盘 9:27**：昨日涨停池中 1~2 连板；竞价高开在区间内（温度自适应）；一字板剔除。
打分（100 分）：竞价强度 gap 30 + 量能 25 + 连板强度 15 + 主线归属 20。

**尾盘 14:30**：主系统活跃股池中 616 只；当日涨幅 -6%~+5%（不追高）；换手 1.2~25%。
打分（100 分）：均线趋势 30（MA5>MA10>MA20）· 量价 20 · 涨停基因 25 · 主线归属 15。

**市场温度闸门**（`engine/temperature.py`）：

| 温度 | 含义 | 最大出票 | 仓位 |
|---|---|---|---|
| 热 hot | 涨跌比高、涨停多、封住率高 | 3 | 正常 |
| 温 normal | — | 3 | 半仓 |
| 冷 cold | — | 2 | 轻仓 |
| 冰点 freeze | 指数弱 + 涨停少 + 封住率低 | **0（空仓观察）** | 空仓 |

## 四、每日闭环（2026-12-31 口径）

1. **09:00 自检** → `daily/selfcheck_{date}.md`（数据源/规则/任务/待验证）
2. **09:27 早盘** → `picks/{date}_927.json` + 台账 + 理由文档
3. **14:30 尾盘** → `tail_picks/{date}_1430.json` + 台账 + 理由文档
4. **次日 10:00 卖出验证** → 卖出价 = 次日 10:00 实时价（腾讯；拿不到退化为次日收盘/开盘并标注 `price_basis`）→ 标记 hit(≥3%)/partial/miss → `verify/`
5. **每天总结** → `daily/summary_{date}.md`（当天出票 + 验证 + 统计 + 进化判断）
6. **15:50 自我进化** → 样本足够时自动改本系统 `config/rules.json`

**样本纪律**：每个槽位已验证样本 < 10 只记录不调参；单次调整 ≤ 20% 并夹在边界内。

## 五、数据源

| 用途 | 来源 | 说明 |
|---|---|---|
| 实时行情 | 腾讯 `qt.gtimg.cn`（主）/ 东财 `push2`（备） | 批量、免鉴权；TDX 配额耗尽不影响 |
| 涨停池/连板数 | 东财 `push2ex` ZTPool（主）+ Tushare `stk_limit` 兜底 | 含 lbc（连板数）、fbt（封板时间） |
| 日线/验证 | Tushare `daily`（缓存到 `data/cache/`） | 需 `TUSHARE_TOKEN`（环境变量 / `var/settings.json` / DSA `.env`） |
| 交易日历 | 主系统 `var/trading_calendar.json` | 只读 |
| 主线归属 | 主系统 `var/hot_mainline/latest.json` | 只读 |
| 活跃股池 | 主系统 `var/active_stock_pool/pool_*.json` | 只读 |

**降级策略**：实时行情拿不到 → fail-closed（不出票）；涨停池拿不到 → Tushare 兜底；
日线缓存缺失 → 用 Tushare 拉一次并缓存。

## 六、与主系统关系

- **只读**：主系统的行情缓存、主线快照、活跃股池、交易日历。
- **独立**：规则、打分、账本、验证、改进意见全部在 LocModel 内，不写入主系统。
- 分歧本身是信号：本系统与主系统同槽位可对照（`suggestions/` 可扩展对比）。

## 七、自我进化（2026-12-31 新增）

core/evolution.py + scheduler/run_evolve.py（计划任务 LocModel_Evolve_1550，15:50）：

- **样本门槛**：任一维度已验证样本 < 10 → 只记录、不改任何参数。
- **可调维度**：早盘/尾盘最低分阈值、评分档权重（均来自自己的 ledger 统计）。
- **限幅**：单次调整 ≤ 20%，避免过拟合。
- **留痕**：每次调整写入 evolution/evolution_log.json 与 evolution/EVOLUTION.md。
- 只改本系统 config/rules.json，绝不改主系统。

## 七之二、辅助工具 DSA（Daily Stock Analysis，2026-12-31 接入）

位置：G:/Daily Stock Analysis/Daily Stock Analysis.exe（Electron 应用）
本地库：G:/Daily Stock Analysis/data/stock_analysis.db（SQLite，只读打开，不改 DSA）

- 接入方式：data/dsa.py（只读适配器）+ core/dsa_advice.py（观点注入）
- 用法：早盘/尾盘出票后，对 Top 候选查 DSA 最新观点；有观点才追加到 
easons（标“DSA（外部工具）观点”），
  卖出/减仓观点追加一条风险提示；**不改分、不改选股、不参与温度闸门**
- 实测覆盖：DSA 库只有 4 只关注股（002491/000555/002295/002733）+ 2 条大盘复盘，最后更新 2026-12-28；
  12-30 涨停池 0 覆盖 → 当前基本不生效（不误导、不阻断）
- DSA 的 SCHEDULE_ENABLED=false，不自动跑；如需它持续给观点要另开应用
- **不比对**：DSA 观点只是外部参考特征，不做胜负对照，也不为主系统提改进意见

## 八、已知缺口（诚实声明）

1. 盘中主力净额（L2）无稳定数据源：用涨停池封板时间/封单 + 龙虎榜代替。
2. 9:27 竞价数据依赖腾讯实时接口的快照；若接口故障则该槽位 fail-closed。
3. 涨停原因/题材文本未自动抓取；主线归属用主系统板块强度代替。
4. 样本量小：首期仅记录，不调整阈值。
