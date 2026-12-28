# QLONG-XZH 股票量化研究系统 · 使用说明书

> 版本：2026-12-27 审计重写版｜适用范围：本地研究、回测、选股与每周复盘
> 数据口径：Tushare 复权日线面板（2024-01-02 ~ 2026-12-25，723 交易日 / 392 万行）+ 益盟本地板块成分（996 板块）+ 通达信 / 东方财富妙想实时通道
> 测试基线：`333 passed, 1 skipped`（2026-12-27 全量 pytest 实测）；Python 语法编译 0 错误

---

## 0. 定位与边界

本系统围绕老板的核心目标构建：**「推荐的股票第二天卖出有 4% 以上利润」**，并配套因子研究、滚动回测、评分引擎、竞价/首板/技术选股、关注池与持仓纪律跟踪。

必须明确三条边界：

1. **「次日稳赚 4%」不存在**。2024~2026 全 A 严格可买进涨停股 28150 笔实测，次日 ≥4% 胜率约 33%，最优分层排序 top10 为 34.70%。系统提供的是正期望的纪律化选股，不是收益保证。
2. **回测统计须区分「可买进」与「一字板」**。一字板（`open=high=low=close`）封板质量最高但实盘买不进，已从推荐清单剔除。
3. **因子会衰减**。价格冲击因子 2026 年样本外 Alpha 转负（-31.1%），近期选股对账（12-24 → 12-25）命中 20.0% 低于基线，因此每周复盘是系统的一部分，而非可选动作。

> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。

---

## 1. 快速上手

### 1.1 安装与启动

```bash
python -m pip install -r requirements.txt      # pandas, numpy, httpx, pyarrow, fastapi, uvicorn, pytest
python -m pytest -o addopts="" -q              # 全量测试，当前 342 passed / 1 skipped
start_ui.bat                                   # 一键启动面板 http://127.0.0.1:8002
```

`start_ui.bat` 会自动选择带依赖的 Python 解释器（3.12 / 3.13）、在 `src/frontend/dist` 缺失时执行 `npm run build`、并仅绑定 `127.0.0.1`。手动启动：`uvicorn src.services.api:app --host 127.0.0.1 --port 8002`。

### 1.2 环境变量与凭证

| 变量 | 用途 |
|---|---|
| `QLONG_API_TOKEN` | 可选接口鉴权 Token；设置后所有 `/api` 端点需携带 |
| `TUSHARE_TOKEN` / `var/settings.json:tushare_token` | Tushare 日线面板取数（HTTPS） |
| `MX_API_KEY` / `var/settings.json:mx_apikey` | 东方财富妙想备用数据源 |
| `TDX_API_KEY` | 通达信数据服务 |
| `TSP_DATA_DIR` / `EMSUPERSTOCK_DATA_ROOT` | 本地历史股本 / 益盟板块数据根目录覆盖 |
| `WATCHLIST_CSV` / `DSA_DB_PATH` / `STOCK_NEWS_REPORT_DIR` | 关注池 CSV / 复盘库 / 利好报告目录覆盖 |
| `.env` | SMTP 邮件通知凭据（已 gitignore，禁止提交真实密钥） |

凭证读取顺序：环境变量 → `var/settings.json`；**不再从 `docs/` 下的 Markdown 读取密钥**。

---

## 2. 系统分层与模块地图

| 层 | 目录 | 职责 |
|---|---|---|
| L5 前端 | `src/frontend/` | React + TypeScript + Vite，只通过 HTTP 调用后端 |
| L4 服务 | `src/services/api.py` | FastAPI 门面、60 个路由、21 项工具目录与 `tools_call` 统一分发 |
| L3 策略 | `src/strategy/` | 次日4%选股、价格冲击因子、封板质量、竞价双方案、首板池、技术/情绪/主线选股 |
| L2 计算内核 | `src/backtest/`、`src/scoring/`、`src/core/` | 纯 pandas/numpy，无网络与文件 IO：滚动回测、横截面评分、白名单 DSL、快照、事件总线、插件管理 |
| L1 数据接入 | `src/data/`、`src/factor/` | Tushare 面板与缓存、通达信/妙想客户端与降级、益盟板块与分钟线、个股档案、关注池、复盘与利好接入 |
| L0 运行时 | `var/`、`output/`、`config/` | 缓存、推荐归档、持仓清单、报告产物、策略配置（均不入版本控制） |

核心设计红线：计算内核绝不发起 IO；数据源降级收敛到单一入口；运行时状态与代码分离；因子计算严格无未来函数（T 日因子只用 ≤T 日数据，收益对齐 T+1）。

---

## 3. 核心能力一：次日 4% 候选选股

模块：`src/strategy/gain4_pick.py`（核心函数 `pick_gain4_stocks(as_of, top_n)`）
归档与对账：`src/strategy/verify_picks.py`
API：`GET /api/gain4-pick?as_of=YYYYMMDD&top_n=10`

### 3.1 硬规则（严格可买进口径）

| # | 规则 | 作用 |
|---|---|---|
| 1 | 当日涨停（主板 10% / 创业板·科创 20% / 北交所 30% / ST 5%） | 只追强势股 |
| 2 | 非一字板（`open=high=low=close` 排除） | 剔除买不进的票，单列 `yizi_excluded` 作情绪观察 |
| 3 | 换手率 ≥ 2% | 确保有真实换手可成交 |
| 4 | 流通市值 < 80 亿 | 小盘易拉升 |
| 5 | 剔除 ST/*ST | 防雷 |

**排序**：封板质量分层 `seal_tier` 降序 → 换手率升序 → 流通市值升序 → 当日涨幅降序。
其中 `seal_proxy = 涨停日最低价 / 涨停价`，越接近 1 说明越早封死、分歧越小；`seal_tier` 分级为 2（≥0.99 封死非一字）、1（0.96~0.99 较强）、0（<0.96 分歧大）。

### 3.2 历史实证（2024-01 ~ 2026-12，Tushare 复权面板）

| 分类 | 样本 | 次日 ≥4% | 不亏率 | 平均次日涨幅 | 可买进 |
|---|---|---|---|---|---|
| 封死 ≥0.99 全部（旧口径） | 1152 | 59.03% | 70.57% | +4.84% | ❌ 含 968 笔一字板 |
| └ 其中一字板 | 968 | 61.36% | 71.28% | +5.15% | ❌ 买不进 |
| └ **非一字板封死** | **184** | **46.74%** | **66.85%** | **+3.27%** | ✅ |
| 较强 0.96~0.99（非一字） | 1204 | 42.44% | 57.56% | +1.98% | ✅ |
| 分歧大 <0.96（非一字） | 26762 | 33.38% | 54.64% | +1.58% | ✅ |

剔除一字板后（28150 笔可买池）：原排序 top10 次日 ≥4% 为 33.32%，封板分层优先 top10 为 **34.70%**（不亏率 57.16%、均值 +1.94%），提升 1.38 个百分点。分年衰减：2024 37.6% → 2025 34.1% → 2026 31.6%（含一字板口径）。

**板块共振度**（展示字段，不参与排序）：`board_resonance` / `hot_board` 来自益盟本地 996 个板块成分，统计当日全市场涨停股在同一题材板块的共振数。共振 ≥8 只时次日 ≥4% 胜率 39.84%、不亏率 60.8%、均值 +2.38%；但纳入排序未提升 top10 胜率，故保留为复盘观察字段。

**大盘档位**（出手力度开关，不改动硬门槛与排序）：`market_regime` 按当日全 A 上涨家数占比分档，阈值由回测三分位定死（弱势 <0.434 / 中性 0.434~0.724 / 强势 ≥0.724）。次日 ≥4% 胜率：强势 37.99%（不亏率 61.64%、均值 +2.49%）、中性 30.57%、弱势 33.00%；与封板质量叠加后「可买进封死 × 强势档」达 56.5%（n=46），「× 弱势档」39.5%（n=76）。派单时强势档正常出票，中性/弱势档只做高封板评级并减半仓位。政策与新闻目前不作为正向选股因子：政策常提前定价、新闻为滞后归因，个股利好/利空报告仅进关注池跟踪。

### 3.3 使用流程与派单纪律

```bash
# 1. 生成某交易日推荐（默认最新交易日 20261225）
python -m src.strategy.gain4_pick --as-of 20261225 --top-n 10

# 2. 把推荐归档（落 var/pick_archive/<YYYYMMDD>.json）
python -m src.strategy.verify_picks --archive 20261225

# 3. 次日收盘后对账（用次日复权收益率出 Markdown 报告）
python -m src.strategy.verify_picks --verify 20261225
```

纪律：只做非一字板；优先 `low/close ≥ 0.96`；结合 `market_regime` 调出手力度（强势正常、中性/弱势收紧到高封板评级并减半仓位）；次日开盘即评估，高开 ≥3% 可兑现、不死等 4%；低开或跌破前日涨停价无条件离场；单票仓位 ≤10%；只做次日这一笔，不恋战不加码。

---

## 4. 核心能力二：价格冲击因子八步研究流水线

模块：`src/factor/price_impact.py`、`src/factor/tushare_data.py`
报告产物：`output/价格冲击因子回测报告_*.md`、`output/price_impact_chart_*.png`、`output/price_impact_metrics*.json`

因子定义：`(-ret / amount) × 1e5`，仅下跌日，20 日窗口累加 ÷ 下跌天数；因子越高代表价格冲击越强、小盘暴露越高。

八步：取数（Tushare 逐日断点缓存，170 次/分钟限速 + 40203 限频 62 秒退避）→ 复权（`close × adj_factor`，剔除上市不满 180 天、ST、零成交）→ 因子 → 排序 → Rank IC → 5 分位分组（不重叠 5 日调仓复利）→ 纯多头等权回测（三档成本：手续费 0.3‰ + 滑点双边 1‰ + 卖出印花税 1‰）→ Beta/Alpha/波动率归因。

实测结果（2024-02 ~ 2026-12）：全区间 IC 0.0424、IR 0.251、净值 2.66、年化 41.8%、Beta 1.134、Alpha +35.3%；**2026 单年 IC 0.0328、净值 0.60、年化 -44.7%、Beta 0.671、Alpha -31.1%**，结论「效果不明显」——样本外选股能力失效，不可继续按旧参数实盘。

```bash
python -m src.factor.price_impact --start 20240102 --end 20261225
```

---

## 5. 核心能力三：计算内核

### 5.1 滚动样本外回测 `src/backtest/rolling.py`

按 `sample_out_sizes` 切分互不重叠样本外区间，当日仓位取前一日信号（`shift(1)`），`run_walk_forward` 每折只用此前数据选参。`win_rate` 只统计已闭合交易；`simulate` 支持手续费、滑点、涨跌停/停牌与整手约束。

```python
import numpy as np, pandas as pd
from src.backtest.rolling import RollingBacktestEngine, RollingBacktestParams

dates = pd.date_range("2024-01-02", periods=300, freq="B")
data = pd.DataFrame({"close": np.linspace(3000, 3300, 300)}, index=dates)
signals = (data["close"] > data["close"].rolling(20).mean()).astype(int)
engine = RollingBacktestEngine(RollingBacktestParams(sample_out_sizes=[60], rolling_window=60))
results = engine.run(data, signals, initial_capital=100_000, transaction_cost=0.001)
```

### 5.2 横截面评分 `src/scoring/engine.py`

四因子百分位排名加权：`momentum`（20 日收益）、`volatility`（20 日波动，越低越好）、`volume_ratio`（近 5 日 / 前 15 日均量）、`market_cap`。严格只用 `index <= as_of` 的数据；算不出的因子写入 `factor_errors`，不用 0 补；可用因子少于 2 个时 `score=None`。归一后权重在 `factor_weights` 中暴露。

### 5.3 安全公式 DSL `src/core/dsl_parser.py`

白名单解析器，**不使用 eval/exec**。支持四则运算、比较、`and/or/not`、`ma(close, 5)`、`close.shift(1)`、`if_then_else(...)` 与中文术语转表达式；未知函数/变量直接报错。

### 5.4 快照、事件总线与插件

`src/core/snapshot_mgr.py` 按时点筛选分块存储、加载逐块校验和；`event_bus.py` 发布订阅；`plugin_manager.py` 自动发现 `src/plugins/`（动量因子、市场阶段检测、惰性因子、多盘快照、通知、TDX 数据源）。

---

## 6. 其他选股与复盘能力

| 能力 | 模块 | 入口 / 产物 |
|---|---|---|
| 集合竞价双方案 | `src/strategy/auction_picks.py` | A 竞价强势动量 / B 温和高开性价比；`--mode auction\|track\|evaluate`；结果落 `var/auction_picks/` |
| 昨日首板池（v2） | `src/strategy/first_board.py` | 优先从 15:30 全市场涨停建档 `var/limitup_archive/<date>.json` 构造首板池（主板非 ST/退、非银行证券、连板剔除），归档缺失才降级关注池快照 + 妙想连板查询；落盘 `var/auction_picks/prev_day_first_board.json`，09:27 一进二正式竞价候选池 |
| 智能/技术/尾盘选股 | `src/data/screening_fallback.py`、`src/strategy/` | `/api/screening/smart`、`/api/screening/tech`、`/api/screening/endday`；通达信配额耗尽自动降级妙想并标注 `degraded` |
| 每日选股归档 | `src/strategy/daily_picks.py` | `/api/daily-picks`、`var/daily_picks/` |
| 关注池跟踪 | `src/data/watchlist.py` | 读 `WATCHLIST_CSV`，落 `var/watchlist.json` 与 `var/watchlist_snapshots/` |
| 大盘复盘 | `src/data/market_review.py`、`market_review_generator.py` | 只读同步 `DSA_DB_PATH` 复盘库 → `var/market_reviews.json` |
| 个股利好 | `src/data/stock_news.py`、`stock_analysis.py` | 解析 `个股利好提取V1.3/个股利好报告/` → `var/stock_news.json` |
| 本地板块解析 | `src/data/em_stock_codes.py` | 益盟 `SStockCodes.dat` + 996 个 `.BLK`：30088 条代码→名称；沪市 `GoodsID=代码数字`，深市/北交所 `GoodsID=1000000+代码数字` |
| 补充数据模块 | `src/data/board_catalog.py`、`chip_distribution.py`、`market_breadth.py` | 板块目录、筹码分布、市场广度 |
| 持仓跟踪 | `var/portfolio_holdings.json` | 老板真实持仓：002077 大港股份、600877 电科芯片、002733 雄韬股份各 1000 股（2026-12-21 下午买入，含 `cost` 与 `cost_high` 两档成本） |
| 短线主线情报验证（只读情报层） | `src/strategy/mainline_intel.py` | 定时抓取全网板块热度/政策/行业新闻并生成动态关键词替换静态列表；Tushare 个股超大单/大单资金流 × 益盟板块成分聚合板块资金，判定持续流入/脉冲流入/逆势流入/资金回流，与公开催化交叉核验后输出①共识主线②逆势抱团支线③一日游脉冲热点、避雷清单与收盘档案校验；只读端点 `/api/mainline-intel`，严禁干预 `gain4_pick.py` 出票排序 |
| 一进二战法研究（只读研究层） | `src/strategy/one_into_two.py` | 官方涨停状态（Tushare `daily_basic.limit_status`）+ 妙想首封时间/封单/炸板次数 + 本地日线历史，执行盘后五步剔除与封板换手收敛，逐日验证前一日观察池并写入研究台账；严禁干预 `gain4_pick.py` |
| 冷门低价股池（只读研究层） | `src/strategy/cold_pool.py` | 4-15元银行/证券/保险/多元金融逐日建档（行情/估值/技术/moneyflow资金/利空/缺失字段）、T+1验证、近20日同口径基线与一个月积累台账；只读端点 `/api/cold-pool`，不干预 `gain4_pick.py` 与 `screening_filter.py` |
| 热点主线看板接入 | `热点主线.html`、`src/data/hot_mainline.py` | 移植看板四路上游（选股宝涨停池 / 东财 push2ex 涨停池 / 东财概念+行业板块行情 / 东财题材热度）与 100 分主线评分；每日 15:12 落 `var/hot_mainline/hot_mainline_<YYYYMMDD>.json`，只读端点 `/api/hot-mainline`、看板 `/hot-mainline`；看板同源加载系统快照；板块共振接入 `limitup_heat_pick.py`，不改硬门槛与 `gain4_pick.py` |
| 涨停股建档与月度复盘（v1.2） | `src/strategy/limitup_heat_pick.py`、`config/limitup_heat_rule.json` | 每交易日 15:30 全市场涨停建档 `var/limitup_archive/<YYYY-MM-DD>.json` + 次日合格池个股档案（上限 20），并自动幂等刷新当月台账 `var/limitup_archive/monthly_<YYYY-MM>.json` 与 `output/涨停股月度复盘_<YYYY-MM>.md`；次日 09:30 首板/2板 4–15 元六维热度三选；命令 `python -m src.strategy.limitup_heat_pick archive|pick|monthly --month YYYY-MM` |
| 30 日滚动活股池与每日资金覆盖核对清单（尾盘唯一范围，v2.0） | `src/strategy/active_stock_pool.py`、`src/strategy/active_pool_checklist.py`、`config/active_stock_pool.json` | 近 30 个交易日涨停/炸板活股（本地日线 parquet + 交易日历 + 东财 push2ex 涨停/炸板池），4–15 元、沪深主板、固定剔除 300/688/920/北交所/ST/银行证券/新增公开利空风险股，按交易日计时满 30 个交易日无再次活跃移出；东财 `ulist.np/get` 批量补当日主力净额 f62 与占比 f184 并写入个股档案 `main_net_history`；Tushare moneyflow 近 5 日净流入与连续流入天数，本地日线量能健康，热点主线快照主线匹配；板块内按「涨停时间>连板高度>板块资金强度>封板质量」标龙一/龙二/龙三（炸板注明烂板）；每日 14:20/15:40 随池更新生成固定模板 `output/活股池资金覆盖核对清单_<YYYYMMDD>.md`（13 列）与 `var/active_stock_pool/checklist_<YYYYMMDD>.json`；`endday_flow.py` 硬限制仅清单标记【保留参与尾盘选股】标的，龙一/龙二加权，清单缺失 fail-closed，不改 `gain4_pick.py` 与核心打分门槛 |

### 6.1 短线主线情报验证智能体（只读边界）

- 命令：`python -B -m src.strategy.mainline_intel --mode open|close --as-of YYYYMMDD`；产物 `output/短线主线情报复盘_<YYYYMMDD>.md`、`output/开盘前置情报_<YYYYMMDD>.md`，运行缓存 `var/mainline_intel/`（板块资金、新闻、动态关键词、结构化情报）。
- 资金口径：主力净额 = Tushare `moneyflow` 大单+超大单买卖净额（万元，与东方财富板块主力净流入同量级）；Tushare `net_mf_amount` 为另一套口径，单独保留参考、不混用。连续 3 周期净流入且排名前 20% 判「持续流入」；弱势/中性 + 持续流入 + 红盘占比 ≥50% 判「逆势抱团候选」；单周期大额无跟进判「【游资脉冲，存疑】」；由正转负判「【资金兑现风险】」。
- 有效主线必须同时具备「持续/逆势资金流入 + 公开催化线索」，纯资金偷袭标记「不推荐进入主选股」；证据区分「已经落地政策」「传闻」「公开行业催化」「纯资金异动」，仅在板块名上下文窗口内判定避免跨段误归因。
- 大盘联动：强势正常输出主线清单；中性仅保留明确政策催化；弱势优先逆势抱团、仅作人工观察池不自动推送；极端弱势（上涨占比 ≤10%）只做情报收集不推荐标的。
- 定时任务：工作日 08:55 开盘前置情报、15:05 收盘档案校验与主线复盘；`mainline.py` 优先加载 `var/mainline_intel/dynamic_keywords.json` 替换 `config/strategy.json` 静态政策关键词。所有政策/新闻仅做验证、避雷、复盘，不做隔日正向收益预测。

### 6.2 一进二战法研究闭环（只读研究层）

- 命令：`python -B -m src.strategy.one_into_two --mode analyze|verify|daily --as-of YYYYMMDD`（默认 `daily`）；产物 `output/一进二复盘_<YYYYMMDD>.md`、`output/一进二验证_<YYYYMMDD>.md`，运行缓存与研究台账 `var/one_into_two/`（官方涨停状态、盘口覆盖、分析摘要、验证明细、`research_ledger.json`）。
- 规则版本 `v1.0`：盘后五步（流通市值≤300亿、股价≤30元、半年涨停≥3次、板块联动≥2只、一年内无四连板）→ 封板换手收敛（非一字、首封≤10:30、炸板≤2次、首板量能≥前日0.8倍、换手≥3%）→ 次日竞价确认（高开2%~6%、竞价量占前日5%~10%、>20%爆量放弃，单票≤30%）；连板晋级率<10% 触发降仓/空仓纪律。
- 逐日验证：`verify_pool()` 用交易日历取前一交易日观察池，核验次日高开幅度（开盘价精确计算）、晋级二板、最高/收盘涨幅、低开止损触发，并与全市场连板晋级率对照；集合竞价成交量当前数据源未覆盖，如实标注、不臆测。
- 修正纪律（防过拟合）：累计样本同时达到 20 只且 10 个验证场次前，台账只记录证据、不调整任何阈值；达标后仅输出复盘建议，参数变更须留痕 `parameter_changes`，脚本不自动改阈值。
- 定时任务：工作日 15:30 执行「一进二战法·每日验证与修正」，与 15:05 主线情报串行不冲突。2026-12-25 首期基线观察池 5 只（002702 海欣食品、002235 安妮股份、002474 榕基软件、603906 龙蟠科技、603138 海量数据），待 12-28 验证。

### 6.3 冷门低价股池与每日建档（只读研究层）

- 目的：系统 `screening_filter.py` 默认排除银行/证券/保险等冷门板块；本模块独立建池逐日积累档案，一个月后用实证检验冷门排除是否合理，**不自动改排除规则、不进入次日 4% 出票列表**。
- 池规则：收盘价 4~15 元，行业为银行/证券/保险/多元金融，剔除 ST/退市、上市不足 60 交易日、当日停牌；按最新收盘价逐日重筛，变更留痕在 `var/cold_pool/ledger.json`。
- 命令：`python -B -m src.strategy.cold_pool --mode daily|baseline|assess --as-of YYYYMMDD`（默认 `daily`）；产物 `output/冷门池个股档案_<YYYYMMDD>.md`，缓存 `var/cold_pool/daily/`、`verify/`、`funds/`、`baseline.json`、`ledger.json`；累计满 20 个交易日额外输出 `output/冷门池月度评估_<YYYYMMDD>.md`。
- 档案字段：行情/估值/均线与技术位（本地日线面板）、主力净额/净额占比/超大单与大单拆分/5日与15日净流入/连续净流入天数（Tushare `moneyflow`，大单+超大单口径）、`stock_news` 利空计数；`主买净额`、`摘帽属性` 当前数据源不覆盖，置空并列入缺失清单，不臆造。
- 验证与基线：每日用本地日线验证前一日池次日高开、最高≥4%命中率、收盘不亏率与平均收盘涨幅；另给近 20 交易日同口径历史基线作对照（集合竞价成交量不覆盖，不臆测爆量）。
- 定时任务：工作日 15:45 执行「冷门低价股池·每日个股档案与积累」，与 15:30 一进二任务串行不冲突。

### 6.4 妙想互查·推荐前最后一道关口（只读终审层）

- 定位：所有「次日 4% 推荐出口」在给出清单前必须先经东方财富妙想互查；只放行无阻断问题的标的，绝不「先推荐再补查」。**不改 `gain4_pick.py` 打分、量价硬门槛、大盘档位闸门与原排序**，仅在其输出后剔除拦截项，放行项保持原相对顺序。
- **板别硬排除**：仅沪深主板（600/601/603/605/000/001/002/003），排除创业板（300/301）、科创板（688/689）与北交所（4/8/920），三类按同一白名单口径拦截；`with_gate=False` 研究对照与 fail-closed 分支同样不放行非主板。
- 三层互查（`src/strategy/mx_final_gate.py`，`run_final_gate()`）：
  1. 行情/身份互查：`mx_comprehensive_finance_data` 批量核对名称、收盘价、涨跌幅、换手率、流通市值、主力净流入与本地 Tushare 面板，并验证 10% 板涨停口径（如 001326 联域股份本地判涨停但妙想仅 +9.74%，拦截）；
  2. 公告/新闻风险互查：`mx_finance_search_notice`（逐只查询，避免单次 50 条上限在批量合并时截断漏报异动公告）+ `mx_finance_search_news` 查近 7 日（含推荐时刻可见的次日凌晨公告），严格按标的归属、时间窗、否定上下文过滤，识别异常波动公告、风险提示公告、澄清公告、立案调查、行政处罚、减持计划、停牌核查、退市风险等阻断级风险；融资净偿还、大宗交易、定增等仅作提示；
  3. 本地利空库交叉：`var/stock_news.json` 近 7 日个股利空命中即拦截。
- **fail-closed**：妙想不可用、调用异常、行情未覆盖或数据冲突时，approved 为空、暂不推荐任何标的；`with_gate=False` 仅供研究/回测对照，推荐出口禁止关闭。
- 实跑示例（2026-12-25，16 只硬门槛候选）：放行 8 只、拦截 8 只（6 只异动/风险提示公告 + 1 只涨停口径冲突 + 1 只创业板 300340 科恒股份板别排除），公告逐只查询后妙想调用 21 次，证据含公告发布时间与 PDF 链接；产物 `output/次日4%互查终审_20261225.md`、`var/mx_final_gate/gate_20261225.json`。
- 定时任务：工作日 15:50 执行「次日4%候选·妙想互查终审（最后一道关口）」，与 15:45 冷门池任务串行不冲突；只读端点 `/api/gain4-pick/final-gate` 查终审留痕。

### 6.5 盘中双时点推票（09:27 一进二 / 14:30 尾盘）

- 模块：`src/strategy/intraday_picks.py`（09:27 竞价）、`src/strategy/endday_flow.py`（14:30 尾盘资金主线）；命令：
  `python -B -m src.strategy.intraday_picks --mode bid --as-of YYYYMMDD --top-n 3`、
  `python -B -m src.strategy.endday_flow --as-of YYYYMMDD --top-n 3`（等价 `--mode endday`；`--verify` 做次日/3~5 日复盘）。
  **所有推荐出口同样过妙想互查终审**，不改 `gain4_pick.py` 与 `one_into_two.py` 研究阈值。
- 09:27 一进二竞价：承接 `one_into_two` 最近一期 `refined_codes` 观察池，用妙想实时行情核验开盘价与昨收，仅保留高开 2%~6%，按接近 4% 中值、流通市值升序排序；集合竞价成交量当前数据源未覆盖，竞价量占比 5%~10% / >20% 爆量无法判定，如实标注不臆测。
- 14:30 尾盘资金主线 + N 字结构（13:30–14:57，目标次日溢价、不强制封板、单日上限 3 只）：
  - 前置总池：价格 4~15 元、流通市值 <250 亿、仅沪深主板，剔除 ST/*ST/S/退、创业板/科创板/北交所、银行/证券/农业食品板块；摘帽仅以公告命中撤销风险警示加分。
  - 第一步（优先级最高）：板块主力净额、净额占板块成交比、连续净流入天数与排名（妙想板块 screener + Tushare moneyflow × 益盟板块历史），排除「前日正当日转负」资金兑现；只在资金确认的主线板块内选股，非主线仅个股主力净额占比 ≥6% + 独立催化可豁免。
  - 第二步：个股主力净额净流入，L2 兼容（超大单/大单同步优先，缺失按大单近似替代）；占比 <2% 视为假流入剔除；5 日净流入为正、连续 ≥2 日加分。
  - 第三步：N 字结构（MA5>MA20 且拐头向上、不有效跌破 MA10/MA20、回调 8%~25% / 3~15 日、低点回升 3%~10%、尾盘涨幅 2%~5% 最优，>7% 谨慎、>8% 排除）；第四步 KDJ/MACD 仅可选加分不硬卡；第五步回升放量/回调缩量、量比 >3 异常爆量剔除。
  - 第六步风控与档案：持有 3~5 交易日、-5% 无条件止损、+5% 减半仓后移动止盈（最高价回撤 3%）；出票回填 `var/endday_flow/archive_<YYYYMMDD>.json`（板块主力数据、个股主力净额、占比、连续流入天数、N 字参数），次日 `--verify` 落 `output/尾盘资金复盘_<YYYYMMDD>.md`，标记「资金好看但走坏」标的并供每周更新资金阈值。
  - 数据缺口如实标注：早盘/午后分时资金流、尾盘最后几分钟诱多、L2 主买净额与摘帽属性无稳定源，已用连续净流入与净额占比代理，不臆造。
  - **盘面动态权衡层**（`src/strategy/endday_judgement.py`，核心原则：规则是工具，不是枷锁；优先选优质标的，跟随盘面风云变化灵活把关，不死板硬套公式出票）：基础门槛只筛「入围候选」，出票前再做动态把关——① 主线变化（板块资金兑现/退潮则达标票也不出，留观察池）；② 资金真假（尾盘偷袭、对倒做量代理命中直接剔除；强势盘面下最强主线 + 连续稳步进场 + 实质催化，可审慎包容最多 1 项非核心参数小幅偏离，核心参数与红线永不包容）；③ 情绪环境（极端弱势冻结、弱势最多 1 只、主线共振强可适度放宽非核心参数；盘中大盘上涨占比无缓存时以主线资金广度代理并标注）；④ 个股质地（优先逻辑支撑与辨识度，放弃纯技术图形票与隐性利空）。
  - **绝对红线**：ST/风险警示/板别/禁选板块、-5% 无条件止损纪律、明显诱多（尾盘急速拉升/高位放量出货）、假资金与妙想互查 fail-closed，无论盘面如何变化均不妥协。
  - 输出区分「标准完全吻合」与「动态权衡择优」并逐条写取舍理由与偏离项；达标但盘面环境不支持的标的保留到观察池，不强行出票；`--verify` 复盘新增「取舍手感复盘」（哪些地方没有死套规则、取舍是否正确、标准组 vs 动态组次日溢价率、观察池是否避开回撤），供每周优化判断手感。
- 盘中终审 `run_intraday_gate()`：板别白名单（仅沪深主板）+ 妙想盘中身份/价格/涨跌幅核对 + 公告逐只查询 + 近 7 日新闻批量 + `var/stock_news.json` 利空交叉；fail-closed，放行项保持原相对顺序；合格不足 3 支按实际数量输出，不放宽阈值、不硬凑。
- 产物：`output/一进二竞价推票_<YYYYMMDD>.md`、`output/尾盘选股推票_<YYYYMMDD>.md`、`output/尾盘资金复盘_<YYYYMMDD>.md`；留痕 `var/intraday_gate/gate_bid|endday_<YYYYMMDD>.json`、`var/endday_flow/archive|verify_<YYYYMMDD>.json`（含 `market_context`、`decisions`、`watchlist`、`redline_blocks`、`judgement_review`）。定时任务：工作日 09:27（id=800e48e3-f21f-441f-b268-a0210fb045e6）、14:30（id=c349bfe5-c280-4e5e-b04e-c131dea1554c），周六复盘同步核对两份盘中留痕与尾盘资金成绩。

**每周复盘自动化**：每周六 10:00 自动执行，A 归档对账与命中率（含妙想互查终审有效性：互查前 vs 终审放行、被拦标的次日表现）、B 封板质量分组、C 板块共振分组、D 大盘强弱档分组、E 持仓纪律跟踪、F 尾盘资金主线链路复盘与每周资金判定阈值更新建议，报告落 `output/次日4%选股复盘_YYYYMMDD.md`。所有统计强制使用「剔除一字板」的可买进口径，不引用已作废的 59.03% / 38.66% 旧数字。

---

## 7. HTTP 服务与工具目录

后端 `src/services/api.py` 共 60 个路由，提供 `/api/health`、`/api/dsl/parse`、`/api/backtest`、`/api/scoring`、选股/复盘/利好/档案/关注池/竞价/次日4%选股（默认过妙想互查终审）/主线情报/冷门池/终审留痕等端点。参数不合法返回 400 并写明原因。

`/api/tools/catalog` 返回 21 项工具发现目录，`POST /api/tools/call` 按名称统一分发：

`screen_stocks`、`screen_smart`、`screen_tech`、`screen_endday`、`market_review`、`market_review_generate`、`stock_news`、`stock_profile`、`stock_profile_history`、`stock_analysis`、`build_stock_profiles`、`daily_picks`、`watchlist`、`auction_picks`、`first_board_pool`、`auction_track`、`gain4_pick`、`strategy_catalog`、`mainline_intel`、`cold_pool`、`mx_final_gate`。

例：`{"name": "gain4_pick", "arguments": {"as_of": "20261225", "top_n": 10}}`（默认 `with_gate=true`，返回经妙想互查放行的 `results`，并在 `final_gate` 附拦截证据；终审留痕另可由 `/api/gain4-pick/final-gate` 读取）。

---

## 8. 数据源与缓存

| 数据源 | 模块 | 说明 |
|---|---|---|
| Tushare Pro | `src/factor/tushare_data.py` | HTTPS 取数，逐日断点缓存到 `var/factor_cache/raw/`；`stk_mins` 5 分钟线可用但限频 1 次/小时，只适合单票事后精查 |
| 通达信 | `src/data/tdx_client.py`、`src/plugins/tdx_local.py` | 实时行情、日 K、十档盘口、F10、选股；配额耗尽自动降级 |
| 东方财富妙想 | `src/data/mx_client.py`、`screening_fallback.py` | 条件选股与行情兜底，统一 `ScreeningQuote` 契约，标注 `volume_unit`（手/股） |
| 益盟本地 | `src/data/em_stock_codes.py`、`src/factor/seal_quality.py` | 996 板块成分与 `NMin5.dat` 5 分钟 K 线格式（100 字节/条，48 根/块）；**2026-12-27 实测已覆盖至 2026-12-25 15:00**（12-25 约 4057 只 × 48 根 = 194726 条记录，与 12-24 的 194370 条持平；文件最后写入 12-26 01:34，旧记录「数据至 12-24」系误判）；索引到代码的私有映射仍未打通，故分钟线未进生产链路 |
| TSP 本地 | `src/data/tsp_local.py` | 历史股本 `float_shares_for`、Parquet 日线（需 `TSP_DATA_DIR`） |

`var/` 下缓存与运行日志（含 `ui_server.log`）为运行时资产，请勿手工删除；`var/factor_cache/` 约 335MB，是回测与选股复用的数据基座。

---

## 9. 目录结构

```
src/
  backtest/rolling.py         滚动样本外回测
  core/                       DSL / 事件总线 / 插件管理 / 快照
  data/                       多源接入、降级、关注池、档案、板块、筹码、广度
  factor/                     Tushare 面板、价格冲击因子、封板质量、分钟线查询
  frontend/                   React + TS + Vite 前端
  plugins/                    动量因子、市场阶段、通知、TDX 插件
  scoring/engine.py           横截面评分
  services/api.py             HTTP 服务与工具目录
  strategy/                   次日4%选股、对账、竞价、首板、技术/情绪/主线选股
tests/                        pytest 测试（342 passed / 1 skipped）
config/                       strategy.json、strategy_catalog.json
var/                          缓存、推荐归档、持仓清单、运行日志（gitignore）
output/                       选股清单、对账报告、回测报告与图表（gitignore）
docs/                         架构总纲与配置指南
```

---

## 10. 审计结论与已知遗留项

2026-12-26 深度代码审计（`output/股票系统代码审计报告_20261226.md`）识别的问题已修复绝大多数：密钥从文档移除、接口可选 Token 鉴权、walk-forward 因果化、训练段选参、全量股票名单与历史股本、SQLite/HTTP→HTTPS/原子写、`volume_unit` 标注、日期依赖脆弱测试修复等。当前全量测试 **342 passed / 1 skipped**，无 `eval/exec/shell=True`，SQL 全参数化，路径穿越已堵。

**仍需注意的遗留项（非阻塞，按优先级）**：

| 项 | 说明 | 处理 |
|---|---|---|
| `.env` 明文凭证 | SMTP 授权码、TDX Key 等；已 gitignore，但审计过程已暴露 | 需在服务商后台轮换 |
| `POST /api/settings` 返回密钥字段 | loopback 下低危，前端读取配置需要 | 如需对外暴露，先改为脱敏返回 |
| `auction_picks` 输出文本硬编码「27 只 / 6 板块」 | `universe=first_board` 时部分标题仍显示对照口径数字 | 后续改数据驱动 |
| `tech_picker` / `emotion_picker` 单日快照写进 docstring | 2026-12-24 文案写死，仅影响说明文字 | 后续移入配置 |
| `stock_profile.save_name` 无锁 read-modify-write | 并发调用可能丢更新 | 后续加文件锁 |
| `seal_quality.t_score` HHMM 线性映射 | 午间 11:30→13:00 边界未处理 | 按需修正 |
| 价格冲击因子 2026 年 Alpha 转负 | 样本外选股能力失效（-31.1%） | 已停用旧参数实盘，每周复盘监控 |

---

## 11. 免责声明

> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
