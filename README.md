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

要求 Python 3.11+。

```bash
pip install -r requirements.txt      # pandas、numpy、pytest
pip install fastapi uvicorn          # 可选：运行 HTTP 接口
python -m pytest                     # 在项目根目录运行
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

## HTTP 接口

```bash
uvicorn src.services.api:app --port 8000
```

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/plugins` | 已加载的插件 |
| GET | `/api/signals` | 最近收到的信号 |
| POST | `/api/dsl/parse` | `{"expression": "...", "variables": ["close"]}`（`variables` 可省略） |
| POST | `/api/backtest` | `{"dates": [...], "close": [...], "signals": [...], "sample_out_sizes": [60], "rolling_window": 60}` |
| POST | `/api/scoring` | `{"rows": [{"date", "stock", "close", ...}], "universe": [...], "as_of": "2024-12-31"}` |
| POST | `/api/screening` | 选股：`{"scope": "market", "query": "主力净流入"}` 或 `{"scope": "board", "board": "白酒"}` |

参数不合法时返回 400，并在 `detail` 中写明原因。

## 目录结构

```
src/
  backtest/rolling.py        滚动回测
  core/dsl_parser.py         公式解析与求值
  core/event_bus.py          事件总线
  core/plugin_manager.py     插件管理器
  core/snapshot_mgr.py       快照管理
  data/tdx_client.py         通达信数据服务客户端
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
npm run dev          # 开发服务器，/api 代理到 http://127.0.0.1:8000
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

