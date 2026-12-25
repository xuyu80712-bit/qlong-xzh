# QLONG-XZH 股票量化研究系统

用 pandas 做日线级别的回测、评分、公式解析和快照管理，并提供 HTTP 接口。
计算内核只使用 pandas / numpy。

## 功能一览

| 模块 | 做什么 | 状态 |
|---|---|---|
| 滚动样本外回测 `src/backtest/rolling.py` | 按信号模拟持仓，把数据切成互不重叠的样本外区间逐段评估 | 可用 |
| 评分引擎 `src/scoring/engine.py` | 4 个因子在股票池横截面上做百分位排名后加权 | 可用（市值因子需要提供 `market_cap` 或 `shares` 列） |
| 公式解析 `src/core/dsl_parser.py` | 语法解析 + 函数白名单 + 在 DataFrame 上求值；中文术语可转成表达式 | 可用 |
| 快照管理 `src/core/snapshot_mgr.py` | 按 `as_of` 时点筛选数据后分块存储，加载时核对校验和 | 可用 |
| 事件总线 / 插件管理器 `src/core/` | 发布订阅；按模块名或文件路径加载插件，自动发现 `src/plugins` 下的插件 | 可用 |
| 插件 `src/plugins/` | 动量因子、市场阶段检测、惰性因子、多盘快照、通知、TDX 数据源 | 全部可用（TDX 需配置 API Key） |
| HTTP 接口 `src/services/api.py` | 公式解析、回测、评分、插件列表、信号查询 | 可用 |
| 前端组件 `src/frontend/` | 通过 HTTP 接口操作的 React 组件 | 已配置 vite 工程并通过编译 |
| 通知 `src/plugins/notifier.py` | 飞书/企业微信群机器人 webhook | 可用（需配置 webhook 地址） |

## 安装与测试

要求 Python 3.11+。若默认 `python` 指向的解释器没有项目依赖，请用已安装依赖的解释器（例如 `py -3.12`），或先执行安装命令。

```bash
python -m pip install -r requirements.txt   # pandas、numpy、httpx、pyarrow、pytest
python -m pip install fastapi uvicorn       # 可选：运行 HTTP 接口
python -m pytest                            # 在项目根目录运行
```

所有示例都在项目根目录执行。

## 快速开始

### 1. 滚动回测

数据用 `DatetimeIndex`（交易日）的 DataFrame，至少有 `close` 列；信号与数据索引对齐，1 = 持有多头，0 = 空仓，-1 = 卖出。
当日仓位取前一交易日的信号，在当日收盘价成交，计入手续费。

```python
import numpy as np
import pandas as pd
from src.backtest.rolling import RollingBacktestEngine, RollingBacktestParams

dates = pd.date_range("2024-01-02", periods=300, freq="B")
data = pd.DataFrame({"close": np.linspace(3000, 3300, 300)}, index=dates)
signals = (data["close"] > data["close"].rolling(20).mean()).astype(int)

engine = RollingBacktestEngine(RollingBacktestParams(sample_out_sizes=[60], rolling_window=60))
results = engine.run(data, signals, initial_capital=100_000, transaction_cost=0.001)
print(len(results), "段")                      # (300 - 60) / 60 = 4 段
r = results[0]
print(r.start_date.date(), r.end_date.date(), r.total_return, r.sharpe_ratio, r.max_drawdown, r.trades[0])
print(engine.aggregate_results()["by_sample_out"]["60"])
```

- `sample_out_sizes`：每段样本外的交易日数；`rolling_window`：第一段起点之前的交易日数。
- `win_rate` 是盈利的闭合交易笔数占比；区间内没有闭合交易时为 `None`。
- `run_walk_forward(data, signal_func, param_grid)`：每段先用此前的数据在参数表里选参数，再在紧随其后的样本外区间评估。
- 数据不足、索引不是日期、信号取值不合法时直接抛出 `ValueError`，不会跳过任何一段。

### 2. 股票池评分

数据是长表：`DatetimeIndex` + `stock`、`close` 列，可选 `volume`、`market_cap`（或 `shares`）。
只用不晚于 `as_of` 的数据。

```python
import pandas as pd
from src.scoring.engine import ScoringEngine

dates = pd.date_range("2024-01-02", periods=40, freq="B")
rows = []
for code, drift, shares in (("A", 0.5, 1e9), ("B", -0.2, 2e10)):
    for i, d in enumerate(dates[:40]):
        rows.append({"stock": code, "date": d, "close": 10 + drift * i, "volume": 1e6, "shares": shares})
stock_data = pd.DataFrame(rows).set_index("date")

for res in ScoringEngine().score_universe(stock_data, ["A", "B", "C"], dates[39]):
    print(res.universe_id, res.score, res.percentile, res.factor_errors)
```

- 因子：`momentum`（20 日收益）、`volatility`（20 日波动，越低越好）、`volume_ratio`（近 5 日 / 前 15 日均量）、`market_cap`。
- 因子算不出来时写进 `factor_errors`，不用 0 代替；可用因子少于 2 个（或股票池里能排名的股票不足 2 只）时 `score` 为 `None` 并给出原因。
- `res.to_dict()` 输出 8 字段契约：`universe_id`、`normalization_version`、`score_unavailable`、`score_unavailable_reason`、`valid_sample_n`、`as_of`、`universe_membership`、`benchmark_scope`。

### 3. 公式解析与求值

```python
import numpy as np
import pandas as pd
from src.core.dsl_parser import DSLContext, NaturalLanguageDSLParser, evaluate, list_functions, parse_dsl

data = pd.DataFrame({"close": np.linspace(3000, 3300, 300)},
                    index=pd.date_range("2024-01-02", periods=300, freq="B"))

parsed = parse_dsl("close.pct_change() > 0.05")
print(parsed.is_valid, parsed.expression, parsed.variable_names)
print(evaluate(parsed, data).sum())            # 满足条件的天数
print(parse_dsl("a +").is_valid)               # False
print(parse_dsl("close / open", DSLContext({"close": ""})).errors)   # ['未知变量：open']
print(list_functions())                        # 支持的函数

nl = NaturalLanguageDSLParser()
print(nl.parse("动量 + 波动率").expression)      # ((close / close.shift(20)) - 1) + close.pct_change().rolling_std(20)
print(nl.parse("今天天气不错").is_valid)        # False
```

- 支持的写法：四则运算、`^`、比较、`and` / `or` / `not`、函数调用 `ma(close, 5)`、方法调用 `close.shift(1)`、`if_then_else(条件, 1, 0)`。
- 只能使用 `list_functions()` 中的函数，不使用 `eval`。
- `evaluate` 返回与数据等长的 `Series`；数据里没有表达式中的变量时抛出 `ValueError`。

### 4. 快照

```python
import numpy as np
import pandas as pd
from src.core.snapshot_mgr import FileSnapshotStore, SnapshotManager

dates = pd.date_range("2024-01-02", periods=300, freq="B")
data = pd.DataFrame({"close": np.linspace(3000, 3300, 300)}, index=dates)
sm = SnapshotManager(FileSnapshotStore("snapshots"))
meta = sm.create_snapshot(data, source="demo", as_of=dates[199], chunk_size=100)
print(meta.row_count, len(meta.chunk_ids))                       # 200 行，2 块
print(len(sm.load_snapshot(meta.key)))                           # 200
print(sm.get_snapshot_at("demo", dates[199]).key == meta.key)     # True
```

- 只保留索引不晚于 `as_of` 的行；列只能是数值、布尔或字符串，时间放在索引里。
- 加载时逐块核对校验和，内容被改动会抛出 `SnapshotChecksumError`；查询不存在的快照抛出 `SnapshotNotFoundError`。

### 5. 插件与事件总线

```python
import asyncio

import numpy as np
import pandas as pd
from src.core.event_bus import EventBus, EventType
from src.core.plugin_manager import discover_plugins
from src.plugins.market_stage_detector import MarketStageDetectorPlugin

pm = discover_plugins()
print(sorted(pm.plugins))     # lazy_load_factor, market_stage_detector, momentum_factor, multi_disk_snapshot, notifier, tdx_local

async def demo():
    got = []
    bus = EventBus()
    bus.subscribe(EventType.SIGNAL_GENERATED, lambda e: got.append(e.payload))
    await bus.publish(EventType.SIGNAL_GENERATED, {"stock": "600000"})
    print(got)

    detector = pm.get_plugin("market_stage_detector")
    market = pd.DataFrame({"close": np.linspace(3000, 3300, 80), "limit_up": 80, "limit_down": 20,
                           "up_count": 3500, "down_count": 1500},
                          index=pd.date_range("2024-01-02", periods=80, freq="B"))
    stage = await detector.detect_market_stage(market, market.index[-1])
    print(stage.stage_name, stage.net_score)

asyncio.run(demo())
```

- 处理函数出错时，事件总线在调用完全部处理函数后抛出 `EventBusError`。
- `pm.unload_plugin("momentum_factor")` 卸载插件；`PluginManager().load_plugin("src.plugins.momentum_factor")` 或传入 `.py` 路径单独加载。
- 市场阶段检测需要 `close`、`limit_up`、`limit_down`、`up_count`、`down_count` 五列（`volume` 可选），缺少时抛出 `ValueError`；结果为 `BULLISH` / `BEARISH` / `RANGE`。

## UI 面板与 HTTP 接口

**一键启动**：双击项目根目录的 `start_ui.bat`（或在根目录执行 `start_ui.bat`），脚本会自动选择带依赖的 Python 解释器、启动后端并在浏览器打开面板 `http://127.0.0.1:8002`。若 `src/frontend/dist` 尚未构建会自动执行 `npm run build`；关闭脚本窗口即停止服务。若 8002 已被占用，脚本只打开浏览器，不会重复启动进程。

手动启动：

```bash
uvicorn src.services.api:app --port 8002
```

端口 8000 常被本机其他程序占用，如 8002 也冲突可修改 `start_ui.bat` 中的 `PORT` 或换其他空闲端口。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/plugins` | 已加载的插件 |
| GET | `/api/signals` | 最近收到的信号 |
| POST | `/api/dsl/parse` | `{"expression": "...", "variables": ["close"]}`（`variables` 可省略） |
| POST | `/api/backtest` | `{"dates": [...], "close": [...], "signals": [...], "sample_out_sizes": [60], "rolling_window": 60}` |
| POST | `/api/scoring` | `{"rows": [{"date", "stock", "close", ...}], "universe": [...], "as_of": "2024-12-31"}` |
| POST | `/api/screening` | 选股：`{"scope": "market", "query": "主力净流入"}` 或 `{"scope": "board", "board": "白酒"}`；默认 `exclude_cold=true` 剔除创业板/科创板/北交所/B股/银行/证券/保险/ST，传 `false` 可关闭；通达信配额耗尽时自动降级妙想并在响应里带 `degraded`/`provider`/`quote_time` |
| GET | `/api/screening/smart` | 按大盘情绪自动选股（`?top_n=3&price_min=4&price_max=15`）：主线资金跟随 + 不追高，返回策略档位与主力净额排序结果 |
| GET | `/api/screening/tech` | 8 条件技术形态选股（`?top_n=3&price_min=4&price_max=15`）：涨幅 2–5%、流通市值 50–200 亿、换手 4–10%、量比>1、成交量>1、量价齐升、均线多头排列、强于大盘、分时主力流入；前 5 项+主力流入为硬门槛，形态项按命中数+主力净额排序 |
| GET | `/api/screening/endday` | 尾盘选股（`?top_n=5&price_min=4&price_max=15`）：14:30~14:55 全市场，涨幅 2~5% + 量比>1.5 + 换手 3~15% + 站上 5/10 日均线（均线多头近似）+ 收阳（隐含）+ 排除科创/创业/ST/银行/证券/保险；收盘位置 (C-L)/(H-L)>0.8 因选股器无字段需人工复核 |
| GET | `/api/market/review` | 大盘复盘（默认最新交易日，可加 `?date=YYYY-MM-DD`） |
| GET | `/api/market/reviews` | 大盘复盘历史列表 |
| POST | `/api/market/review/sync` | 从 Daily Stock Analysis 复盘库同步最新复盘 |
| GET | `/api/stock-news` | 个股利好细化报告（默认最新交易日，可加 `?date=YYYY-MM-DD`） |
| GET | `/api/stock-news/history` | 个股利好报告历史列表 |
| POST | `/api/stock-news/sync` | `{"run_extractor": false}` 同步报告；`true` 先调用提取器无界面抓取一次 |
| GET | `/api/stock-profiles` | 已建档个股列表（本地 `var/stock_profiles/`） |
| POST | `/api/stock-profiles/build` | 批量建档：`{"codes": [...]}` 传代码清单，或 `{"fetch": true}` 按档案建立范围（4~15元、流通市值<250亿、剔除ST/低价值板块）取候选建档 |
| GET | `/api/stock-profile/{code}` | 建立或读取个股档案（`?cached=true` 只读本地缓存）：行情/估值/财务/技术/利好事件，标注来源与时点 |
| GET | `/api/stock-profile/{code}/history` | 个股历史档案：从 `data/legacy/` 只读查询资金画像、股性快照与涨停事件 |
| GET | `/api/daily-picks` | 每日选股归档：返回按交易日倒序的日期列表与最新一日入选股票 |
| GET | `/api/daily-picks/{date}` | 按指定交易日读取每日选股归档（`YYYY-MM-DD`） |
| POST | `/api/daily-picks/generate` | 执行当日选股（大盘情绪 + 8 条件技术形态 + 尾盘选股）并落盘到 `var/daily_picks/`，供 UI 展示 |
| GET | `/api/watchlist` | 关注池清单 + 快照列表 + 最新跟踪快照（板块聚合 / 异动 / 利好命中） |
| GET | `/api/watchlist/snapshot` | 最新跟踪快照；`GET /api/watchlist/snapshot/{date}` 按交易日读取 |
| POST | `/api/watchlist/import` | 从 CSV 重新导入关注池（可选 `{"csv_path": "绝对路径.csv"}`，源文件只读） |
| POST | `/api/watchlist/refresh` | 批量取最近交易日行情并生成/覆盖当日跟踪快照（可选 `{"date": "YYYY-MM-DD"}`） |
| GET | `/api/auction-picks` | 集合竞价双方案选股结果（A 强势动量 / B 温和高开性价比，含全候选池因子打分、板块共振）；默认昨日首板口径，`?universe=watchlist` 取 27 只对照口径 |
| GET | `/api/first-board-pool` | 昨日首板池及连板剔除依据（妙想「连续涨停天数」字段） |
| GET | `/api/auction-picks/track` | 全天跟踪摘要：两方案自开盘价等权收益、胜率、超额、盘中回撤与优劣结论 |
| POST | `/api/auction-picks/evaluate` | 立即采样并生成收盘评估快报 `output/竞价选股_<日期>_全天评估.md` |
| GET | `/api/tools/catalog` | 工具发现目录：返回选股/复盘/利好/个股档案/每日选股/关注池/竞价选股工具清单与入参说明，供 AI Agent 按需发现 |
| POST | `/api/tools/call` | 按工具目录中的 `name` 统一分发调用，如 `{"name": "screen_tech", "arguments": {"top_n": 3}}` |

参数不合法时返回 400，并在 `detail` 中写明原因。

### 关注池跟踪

`src/data/watchlist.py` 把外部 CSV 清单（`G:/表格_20261225.csv`，可用环境变量 `WATCHLIST_CSV` 覆盖）解析为「板块 → 股票名称 + 6 位代码」的关注池，落盘 `var/watchlist.json`；启动时自动导入，源 CSV 只读、不修改。

按交易日跟踪的快照落在 `var/watchlist_snapshots/<YYYY-MM-DD>.json`：行情由东方财富妙想 `mx_ashare_finance_data` 一次批量取全部关注股（单次最多 500 只，当前 27 只一次完成）最近交易日的收盘价、涨跌幅、成交额、换手率，`as_of` 以返回列头日期为准；事件侧匹配本地 `var/stock_news.json` 最新个股利好报告。快照含逐只明细、板块聚合（平均涨跌/涨跌家数/涨停数/成交额/领涨股）、异动清单（涨停/大涨/大跌/跌停/高换手/放量/利好/利空）与上一份快照的涨跌幅环比，所有字段标注 `as_of`、`provider`、`sources`，缺失项留空并记入 `warnings`，不臆造数值。盘前/盘中口径由 `market_session` 标注，行情始终为最近交易日收盘，不冒充实时盘中价。

UI 面板「关注池跟踪」页支持快照日期切换、板块筛选、一键刷新与跳转个股档案；工具目录新增 `watchlist` 工具，`POST /api/tools/call` 可用 `{"name": "watchlist", "arguments": {"date": "YYYY-MM-DD"}}` 读取。工作日盘后有自动化任务定时刷新快照并汇报异动。

### 集合竞价双方案选股与全天跟踪

**正式候选池口径：早盘选股在「昨天的首板」基础上进行**（老板口径）。`src/strategy/first_board.py` 从上一交易日关注池快照的涨停清单出发，用妙想 `mx_ashare_finance_data` 的「连续涨停天数」字段判定：连续涨停天数 = 1 为首板，≥2 为连板并剔除，落盘 `var/auction_picks/prev_day_first_board.json`（含判定依据、被剔除连板股、来源时点）。2026-12-24 的 8 只涨停候选中，首板 6 只（002212、002708、002724、601777、603009、603106），连板剔除 2 只（002017 东信和平、002086 东方海洋，均 2 连板）。原关注池 27 只保留为对照口径（`--universe watchlist`）。

`src/strategy/auction_picks.py` 默认以首板池为候选池（`--universe first_board`），用通达信实时行情通道取竞价虚拟匹配价 / 开盘价（`HQInfo.Now`）、量比（`LB`）、竞价匹配量（`BspInfo[0]`）、涨跌停价与流通股本，按两套独立打分各取 Top N：

- **方案 A 竞价强势动量（追强）**：竞价涨幅 30 + 量比 25 + 竞价额/流通市值 20 + 净委买 10 + 板块共振 10 + 距涨停 5；硬过滤「必须高开、量比≥1、排除真一字涨停」。
- **方案 B 温和高开性价比（防高开低走）**：温和高开钟形 25 + 温和量比 15 + 竞价换手适中 10 + 昨日未过热/超跌回补 15 + 利好命中 10 + 板块共振 10 + 净委买 10 + 可买性 5；硬过滤「高开≤7%、低开≥-3%、量比 1~12、排除一字涨停」。

结果落 `var/auction_picks/<date>.json` 与 `output/竞价选股_<YYYYMMDD>_移交.md`；9:25 后 `BspInfo` 转为五档盘口量，故 09:24 竞价末段采样 `var/auction_picks/<date>_pre0925.json` 的竞价量因子会回填到 9:27 正式结果，并单独标注 `post_open_bid_lots`。全天按 9:35 / 10:35 / 11:35 / 13:35 / 14:35 / 15:35 采样，以开盘价为等权买入基准，落 `var/auction_picks/<date>_track.jsonl` 与 `_track.json`，收盘由 `--mode evaluate` 按等权收益、胜率、相对 27 只关注池等权基准超额、盘中最大回撤判定哪套方案更合适，产出 `output/竞价选股_<YYYYMMDD>_全天评估.md`。

通道降级：竞价与盘中优先走通达信实时行情；上游配额耗尽时，竞价结果回退到 `09:24` 竞价末段真实采样并标注「虚拟匹配价，非最终开盘价」，盘中采样改走 `MXClient` 直连东方财富妙想 `mx_ashare_finance_data` 取当日实时最新价（27 只一次批量，带 `HH:MM` 时点）；两条通道都失效时不写空样本、不编造价格，保留上一份摘要并记入 `<date>_track_errors.log`。

首板口径产物为 `var/auction_picks/<date>_first_board.json` 与 `output/竞价选股_<YYYYMMDD>_首板口径.md`；全天采样同时产出 `<date>_first_board_track.json`（正式口径）与 `<date>_track.json`（对照口径），收盘评估以首板口径结论为准并列出对照口径。

命令：`python -m src.strategy.auction_picks --mode auction|track|evaluate [--top 5] [--universe first_board|watchlist]`；首板池刷新 `python -c "from src.strategy import first_board; first_board.refresh_pool()"`；当日定时调度见 `var/auction_scheduler.py`。工具目录新增 `auction_picks` / `auction_track` / `first_board_pool` 工具（共 12 个）。

### 标准化选股数据模型

`src/data/standard_models.py` 定义跨数据源统一的 `ScreeningQuote` 与 `parse_screener_row` 纯函数，集中解析通达信带日期后缀的动态指标列（换手率、量比、流通市值、成交量、主力净额、形态标签），并统一输出 `as_of`（交易日）与 `provider`（来源）元数据；`screen_stocks_page`、`screen_stocks_raw` 与 8 条件技术选股共用该契约，新增数据源只需产出同样结构。

### 大盘复盘接入

`src/data/market_review.py` 只读读取 `G:\TSP\Daily Stock Analysis\data\stock_analysis.db` 中 `analysis_history` 表的 `market_review` 记录（可用环境变量 `DSA_DB_PATH` 覆盖路径），解析结构化复盘 payload 与 Markdown 正文，按交易日去重（同日保留最新生成的一条）后写入系统本地 `var/market_reviews.json`。后端启动时自动同步一次，UI 面板「大盘复盘」页默认展示最新复盘，点击「同步最新复盘」可随时增量更新；源库不存在时不影响系统启动，仍展示已保存的复盘。

### 个股利好接入

`src/data/stock_news.py` 只读解析 `个股利好提取V1.3/个股利好报告/` 中的 `YYYYMMDD_个股利好细化报告.md` 与 `历史提取记录.jsonl`（可用环境变量 `STOCK_NEWS_REPORT_DIR` 覆盖），把利好五级 / 利空三级、类别与评级分布、当日主线、风险提示、沪深主板三段代码清单及代码名称对照表规范化后写入 `var/stock_news.json`。后端启动时自动同步一次，UI 面板「个股利好」页支持评级/层级/关键词过滤、代码清单一键复制与完整 Markdown 报告查看；点击「立即提取（近24小时）」会调用 `个股利好提取器.exe --run` 无界面抓取并同步最新报告（约 10–40 秒），源报告目录不存在时静默降级、仍展示已保存报告。

## 目录结构

```
src/
  backtest/rolling.py        滚动回测
  core/dsl_parser.py         公式解析与求值
  core/event_bus.py          事件总线
  core/plugin_manager.py     插件管理器
  core/snapshot_mgr.py       快照管理
  data/tdx_client.py         通达信数据服务客户端
  data/mx_client.py          东方财富妙想回退客户端
  data/degrade.py            数据源降级判定（单一入口）
  data/market_review.py      大盘复盘只读接入与本地同步
  data/stock_news.py         个股利好提取器 v1.3 只读接入与本地同步
  data/watchlist.py          关注池与跟踪快照
  data/stock_profile.py      个股档案
  data/pool.py               股票池批量评分/回测
  data/standard_models.py    跨源统一选股数据模型
  strategy/                  主线/技术/情绪/竞价/每日选股/首板池
  plugins/                   动量因子、市场阶段、惰性因子、多盘快照、通知、TDX 数据源
  scoring/engine.py          评分引擎
  services/api.py           HTTP 接口
  services/signalMonitorService.py  信号监控
  frontend/                  React 组件与接口调用封装
tests/                       pytest 测试
docs/                        设计、审核、整改文档
```

## 前端

`src/frontend/` 下是 React + TypeScript 组件，通过 HTTP 接口调用后端。已配置 vite 工程：

```bash
cd src/frontend
npm install
npm run dev          # 开发服务器，/api 代理到 http://127.0.0.1:8002
```

## 通知

两种方式，都放在 `src/plugins/` 下：

**群机器人 webhook（飞书/企业微信）**：

```python
from src.plugins.notifier import NotifierPlugin

notifier = NotifierPlugin(webhook_url="https://open.feishu.cn/...", channel="feishu")
notifier.send("回测完成，总收益 +3.2%")
```

**邮件（默认适配 QQ 邮箱 SMTP）**：

凭据放在项目根目录的 `.env` 文件（已加入 `.gitignore`，不会提交到仓库）：

```ini
SMTP_HOST=smtp.qq.com
SMTP_PORT=465
SMTP_USER=你的@qq.com
SMTP_PASS=你的授权码
SMTP_TO=收件人
```

```python
from src.plugins.email_notifier import EmailNotifier

EmailNotifier().send("回测完成", "总收益 +3.2%")
```

未配置凭据时两种方式都会抛出 `ValueError`，不会静默丢弃消息。

## 数据源（通达信）

`src/data/tdx_client.py` 封装通达信 MCP 数据服务，`src/plugins/tdx_local.py` 把它做成插件。
API Key 放在 `.env` 的 `TDX_API_KEY`（已 gitignore），或构造时显式传入。

```python
from src.data.tdx_client import TDXClient
from src.backtest.rolling import RollingBacktestEngine, RollingBacktestParams

client = TDXClient()                       # 从 .env 读取 TDX_API_KEY
kline = client.kline("600519", setcode="1", period="4", want_num=250)   # 日 K 线 → DataFrame
quotes = client.quotes("600519", setcode="1")                            # 实时行情（含十档盘口/财务）

signals = (kline["close"] > kline["close"].rolling(20).mean()).astype(int)
results = RollingBacktestEngine(RollingBacktestParams([60], 60)).run(kline, signals)
```

- `kline()` 返回 `DatetimeIndex` 的 DataFrame，列 `open/high/low/close/volume/amount`，可直接喂给回测/评分。
- `quotes()` 返回实时快照，`BspInfo` 是十档盘口（L2 档位数据，交易时段才有值）。
- `f10(entry, code, ...)` 查询 F10 深度资料（财务报表、股东、资金流向等，接口名见 `tdx_api_data` 说明）。

### 备用数据源（东方财富妙想）

通达信返回配额耗尽或鉴权错误时，行情、日线、股票池评分/回测、决策信号与智能问答会自动回退到东方财富妙想，无需手工切换。凭证按 `MX_API_KEY` 环境变量 → `var/settings.json` 的 `mx_apikey` → `docs/MCP_妙想配置指南.md` 顺序读取（不写入代码库）。

**条件选股降级（2026-12-25 起）**：`src/data/screening_fallback.py` 把妙想 `mx_stocks_screener` 的结构化 sheet 解析成既有 `ScreeningQuote` 标准行；`TDXClient.screen_stocks_page` / `screen_stocks_raw` 捕获配额 / 鉴权 / 连接类错误后自动降级，因此 `/api/screening`、智能选股、8 条件技术形态选股、工具目录分发与每日选股共用同一条兜底。响应新增 `provider`、`degraded`、`degrade_reason`、`as_of`、`quote_time`、`coverage_note`、`notes`，前端「选股」页显示黄色降级提示条而非报错。妙想口径差异：成交量单位为股（通达信为手）、主力净额/流通市值单位为元、无通达信形态标签、条件语义由妙想筛选器解释；盘中时点从列名 `-HH:MM` 后缀提取，交易日从 `-YYYY.MM.DD` 后缀提取，均不编造。非配额类错误不降级，照常抛错。板块成分股解析仍依赖通达信接口。

实测（2026-12-25 10:34 盘中，通达信 `MCP error -32603: Your usage quota has been reached`）：`/api/screening` 返回 200、`degraded=true`、妙想命中 30 只本地过滤后取 5 只；`tests/test_screening_fallback.py` 8 项单测覆盖解析、剔除规则、双入口回退与 API 元信息。

### 股票池批量回测 / 评分

`src/data/pool.py` 提供两个入口，从通达信批量拉取股票池数据后直接跑：

```python
from src.data.pool import backtest_pool, score_pool

codes = ["600519", "601318", "601398"]          # 贵州茅台 / 中国平安 / 工商银行

# 评分：拉 K 线 + 总市值，构建横截面长表后评分
r = score_pool(codes)
for s in r.ranked():
    print(s.universe_id, s.score, s.factor_scores.get("market_cap"))

# 回测：每只股票按信号独立回测（默认 20 日均线策略）
for res in backtest_pool(codes, rolling_window=60, sample_out_sizes=[60]):
    print(res.code, [x.total_return for x in res.results] if res.ok else res.error)
```

- `score_pool` 返回 `PoolScoringResult`，`.ranked()` 按综合分从高到低排序，无法评分的排在末尾。
- `backtest_pool` 返回 `PoolBacktestResult` 列表，单只失败不中断其他股票，错误写进 `.error`。
- `setcode` 可传单个市场代码，或 `{"600519": "1", "000001": "0"}` 这类逐只指定。
- 自定义信号：`backtest_pool(codes, signal_fn=lambda kline: (kline["close"] > kline["close"].rolling(30).mean()).astype(int))`。

### 板块成分股

从通达信板块拉成分股，再直接评分或回测：

```python
from src.data.pool import backtest_board, score_board, TDXPoolDataSource

# 板块名称或板块代码均可（概念板块 880xxx 可直接取到成分股）
ds = TDXPoolDataSource()
cons = ds.get_board_constituents("880766")        # 生物医药概念板块
print(len(cons), [(c["code"], c["name"]) for c in cons[:3]])

r = score_board("880766")                          # 对整个板块成分股评分
for s in r.ranked()[:5]:
    print(s.universe_id, s.score)
```

- `get_board_constituents` 返回 `[{code, name, market, setcode}]`，`setcode` 已按成分股所属市场（沪/深）解析好。
- 板块**名称**（如「白酒」）走选股接口，行业板块、概念板块都能取到，**自动翻页**取全；板块**代码**（纯数字，如 880766）走 board_detail 接口，概念板块精确、部分行业板块（881xxx）返回空时改用名称。
- `max_constituents` 限制成分股数量，`score_board` / `backtest_board` 同样支持，适合只处理市值/涨幅靠前的 N 只。
- `score_board` / `backtest_board` 内部先解析成分股，再复用 `score_pool` / `backtest_pool`。

### 一键端到端分析

命令行一步完成「拉板块 → 评分 → 回测 → 报告（可选发邮件）」：

```bash
python -m src.cli 白酒 --max 10
python -m src.cli 白酒 --max 10 --email you@qq.com
python -m src.cli 880766 --sample-out 60 120
```

或作为库调用：

```python
from src.services.pipeline import run_analysis

report = run_analysis("白酒", max_constituents=10, email_to="you@qq.com")
print(report.to_markdown())
```

- `--max`：最多分析多少只成分股
- `--rolling-window` / `--sample-out`：回测窗口与样本外长度
- `--email`：把报告发到邮箱（用 `.env` 里的 SMTP 配置；失败只告警，不中断）

## 规划中

- 其余数据源（东方财富等）接入：通达信已封装为 `TDXLocalDataSource`，其他源可参照接入
- 前端组件与后端联调

