"""
时间触发出票模块 (pick_logic)

触发窗口：
- 早盘 09:27          (09:27 ~ 11:30 区间，当日首次命中触发)
- 尾盘 14:30 ~ 14:57  (区间，当日首次命中触发)

主链路 (execute_pick)：
gain4 候选 → 字段对齐(enrich，可选实时资金流) → 多因子评分(可选真实历史)
→ 风控过滤(risk_control，含一字板剔除) → 排序 → 输出到 output/

资金流三级优先（见 data_enrich）：
快照 money_flow → fund_fetcher（TDX F10 实时主力净额）→ 成交额代理。
生产启用实时资金流：PickTrigger(fund_fetcher=make_tdx_fund_fetcher())

评分接线（ScoringEngine.score_universe 真实 API）：
评分引擎需要「多日历史」（每票 >= 21 个交易日的 DatetimeIndex 长表：
stock / close / volume），单日快照无法满足。通过 history_provider 注入：
生产用 make_kline_history_provider()（TDX 云端日线逐票拉取拼接）。
任何环节失败均回退 gain4.score 排序，不阻断出票（回退原因写入 info["score_note"]）。
"""

import datetime
import os
import logging
import pandas as pd

from src.components.data_enrich import enrich_candidates
from src.components.risk_control import RiskControl
from src.core.snapshot_mgr import SnapshotManager

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _strip_market_prefix(code):
    """'sh600000' → '600000'（TDX 云端接口需要裸代码）"""
    bare = str(code).strip().lower()
    if bare[:2] in ("sh", "sz", "bj"):
        bare = bare[2:]
    return bare


def make_tdx_fund_fetcher(client=None):
    """构建 TDX F10 实时资金流抓取器（连接云端，仅在调用时发生网络请求）。

    用法：
        trigger = PickTrigger(fund_fetcher=make_tdx_fund_fetcher())
        trigger.execute_pick(candidates)   # 快照无 money_flow 时自动逐票抓取
    """
    def _fetch(code):
        from src.data.tdx_client import get_client
        c = client if client is not None else get_client()
        return c.capital_flow(_strip_market_prefix(code))
    return _fetch


def make_kline_history_provider(client=None, days=60):
    """构建基于 TDX 云端日线的多日历史提供者（评分引擎接线，生产用）。

    契约（ScoringEngine.score_universe 的 data 输入要求）：
    - 返回长表 DataFrame：DatetimeIndex + stock / close / volume 列
    - stock 取值与候选 code 完全一致（如 'sh600000'，含市场前缀）
    - 每票应有 >= 21 个交易日历史（动量/波动率/量比均需 21 日）

    单票拉取失败仅跳过该票（其可用因子不足时不评分，原因可审计），
    不影响其他票；全部失败返回空表，execute_pick 自动回退 gain4.score。

    注意：云端逐票拉取，候选多时耗时与配额随票数线性增长；
    days 只取最近 days 根 K 线（默认 60，满足 21 日因子窗口且有冗余）。
    """
    def _provider(codes):
        from src.data.tdx_client import get_client
        c = client if client is not None else get_client()
        frames = []
        for code in codes:
            try:
                k = c.kline(_strip_market_prefix(code), want_num=days)
            except Exception as e:
                logger.warning(f"[history_provider] {code} K 线拉取失败：{e}")
                continue
            if k is None or k.empty:
                continue
            f = k[["close", "volume"]].copy()
            f["stock"] = str(code).strip().lower()
            frames.append(f)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames)
    return _provider


class PickTrigger:
    """时间触发出票逻辑"""

    def __init__(self, config_path=None, output_dir=None, fund_fetcher=None,
                 history_provider=None):
        """
        初始化出票触发器。

        Args:
            config_path: 可选的配置文件路径（用于风控阈值等）
            output_dir: 可选的输出目录（默认为项目根目录下的 output/）
            fund_fetcher: 可选的实时资金流抓取器（见 make_tdx_fund_fetcher）；
                          不传则资金字段回退到快照 money_flow / 成交额代理
            history_provider: 可选的多日历史提供者（见 make_kline_history_provider）；
                          不传则不做多因子评分，按 gain4.score 排序出票
        """
        self.morning_time = "09:27"
        self.afternoon_start = "14:30"
        self.afternoon_end = "14:57"

        # 风控模块（支持配置）
        self._risk = RiskControl(config_path=config_path)

        # 快照管理器
        self._snapshots = SnapshotManager()

        # 输出目录
        self.output_dir = output_dir or os.path.join(_PROJECT_ROOT, "output")

        # 实时资金流抓取器（可选）
        self.fund_fetcher = fund_fetcher

        # 多日历史提供者（可选，评分接线）
        self.history_provider = history_provider

        # 当日去重标志：{date_str: set(trigger_labels)}
        self._triggered = {}

    # ---------- 时间判断（加固：区间 + 去重） ----------

    def is_trigger_time(self, now=None):
        """
        判断当前是否应该触发出票。

        Returns:
            (triggered: bool, label: str)
            - 早盘：09:27 ~ 11:30 区间触发，每日仅一次
            - 尾盘：14:30 ~ 14:57 区间，每日仅一次
            同日触发后不再重复触发（去重）
        """
        now = now or datetime.datetime.now()
        today = now.strftime("%Y-%m-%d")
        hhmm = now.strftime("%H:%M")
        done = self._triggered.get(today, set())

        # 早盘：09:27 ~ 11:30（区间触发，每日一次）
        if "MORNING" not in done and "09:27" <= hhmm <= "11:30":
            return True, "MORNING_TRIGGER"

        # 尾盘：14:30 ~ 14:57，每日一次
        if "AFTERNOON" not in done and "14:30" <= hhmm <= "14:57":
            return True, "AFTERNOON_TRIGGER"

        return False, "IDLE"

    def mark_triggered(self, label, now=None):
        """
        标记已触发，防止同日重复触发。

        Args:
            label: 触发标签（MORNING_TRIGGER 或 AFTERNOON_TRIGGER）
            now: 可选的时间（用于测试）
        """
        now = now or datetime.datetime.now()
        today = now.strftime("%Y-%m-%d")
        key = "MORNING" if "MORNING" in label else "AFTERNOON"
        self._triggered.setdefault(today, set()).add(key)

    # ---------- 多因子评分（真实 API 接线） ----------

    def _score_candidates(self, df, as_of, history_provider):
        """
        多因子横截面评分（ScoringEngine.score_universe 真实 API）。

        数据契约：history_provider(codes) -> 长表 DataFrame
        （DatetimeIndex + stock/close/volume，stock 与候选 code 一致；
        每票 >= 21 个交易日历史）。生产用 make_kline_history_provider()。

        任何环节失败均回退 gain4.score（不抛异常、不阻断出票）。

        Returns:
            (df, score_source, score_note)
            - 评分成功时 df 增加 composite_score 列（未评分股票为 NaN）
        """
        if history_provider is None:
            return df, "gain4.score", "未提供 history_provider，按 gain4.score 排序"

        codes = list(df["code"].unique())
        try:
            hist = history_provider(codes)
        except Exception as e:
            return df, "gain4.score", f"history_provider 调用失败：{e}"
        if hist is None or len(hist) == 0:
            return df, "gain4.score", "history_provider 返回空历史"

        try:
            from src.scoring.engine import ScoringEngine
            results = ScoringEngine().score_universe(hist, codes, as_of)
        except Exception as e:
            return df, "gain4.score", f"评分引擎调用失败：{e}"

        valid = [(r.universe_id, float(r.score)) for r in results if r.is_valid]
        if not valid:
            why = next((r.score_unavailable_reason for r in results
                        if r.score_unavailable), "未知原因")
            return df, "gain4.score", f"多因子评分不可用（{why}）"

        df["composite_score"] = df["code"].map(dict(valid))
        n_un = sum(1 for r in results if r.score_unavailable)
        for r in results:
            if r.score_unavailable:
                logger.info(f"[scoring] {r.universe_id} 未评分：{r.score_unavailable_reason}")
        note = f"多因子评分 {len(valid)}/{len(codes)} 只"
        if n_un:
            note += f"，{n_un} 只未评分（原因见日志）"
        return df, "scoring.engine.score_universe", note

    # ---------- 主链路 ----------

    def execute_pick(self, candidates, as_of=None, trigger_label="MANUAL",
                     save=True, fund_fetcher=None, history_provider=None):
        """
        触发出票动作（真实实现，接通评分 + 风控 + 输出）。

        流程：
        1. 字段对齐：补齐 price / structure_score / money_flow（三级优先）
        2. 多因子评分：history_provider 提供多日历史时走 ScoringEngine，
           否则/失败时回退 gain4.score（原因写入 info["score_note"]）
        3. 风控过滤：价格区间 + 结构 + 资金；剔除一字板（不可实盘买入）
        4. 按 composite_score（或 score）降序排序，未评分票排最后
        5. 输出到 output/ 目录（CSV）
        6. 返回 (selected_df, rejected_df, info)

        Args:
            candidates: gain4_pick.pick_next_day_4pct 的返回值（DataFrame）
            as_of: 快照日期（默认今天）
            trigger_label: 触发来源标签（MORNING_TRIGGER / AFTERNOON_TRIGGER / MANUAL）
            save: 是否落盘到 output/
            fund_fetcher: 本次调用的资金流抓取器（覆盖构造时的默认值）
            history_provider: 本次调用的历史提供者（覆盖构造时的默认值）

        Returns:
            (selected_df, rejected_df, info)
            - selected_df: 入选股票（已排序、已落盘）
            - rejected_df: 被拒绝的股票（含拒绝原因）
            - info: 审计信息（评分来源、数据质量告警等）
        """
        if candidates is None or len(candidates) == 0:
            logger.warning("候选清单为空，跳过本次选股")
            return pd.DataFrame(), pd.DataFrame(), {"error": "empty_candidates"}

        as_of = as_of or datetime.datetime.now().strftime("%Y-%m-%d")

        # ---- 1. 字段契约对齐（price / structure_score / money_flow） ----
        snapshot_df = self._snapshots.get_snapshot(as_of)
        if snapshot_df is None or len(snapshot_df) == 0:
            logger.error(f"快照日期 {as_of} 无数据，无法补齐风控字段，选股终止")
            return pd.DataFrame(), pd.DataFrame(candidates), {"error": f"no_snapshot:{as_of}"}

        fetcher = fund_fetcher or self.fund_fetcher
        df, enrich_info = enrich_candidates(candidates, snapshot_df, fund_fetcher=fetcher)

        # NaN 兜底：风控会按区间/资金规则拒绝，避免比较异常
        df["price"] = df["price"].fillna(-1.0)
        df["money_flow"] = df["money_flow"].fillna(0.0)

        # ---- 2. 多因子评分（真实 API；失败自动回退 gain4.score） ----
        provider = history_provider or self.history_provider
        df, score_source, score_note = self._score_candidates(df, as_of, provider)
        if score_source != "gain4.score":
            logger.info(f"评分来源：{score_source}（{score_note}）")
        else:
            logger.info(f"评分回退：{score_note}")

        # ---- 3. 风控过滤（含剔除一字板不可实盘买入） ----
        selected_rows, rejected_rows = [], []
        for _, row in df.iterrows():
            stock = row.to_dict()

            # 剔除一字板（实盘不可买入）
            if stock.get("is_yizi", False):
                stock["reject_reason"] = "一字板不可实盘买入"
                rejected_rows.append(stock)
                continue

            # 风控校验
            ok, reason = self._risk.validate_stock(stock)
            if ok:
                selected_rows.append(stock)
            else:
                stock["reject_reason"] = reason
                rejected_rows.append(stock)

        selected = pd.DataFrame(selected_rows)
        rejected = pd.DataFrame(rejected_rows)

        # ---- 4. 排序（composite_score 优先；未评分票排最后） ----
        if not selected.empty:
            sort_col = "composite_score" if "composite_score" in selected.columns else "score"
            selected = selected.sort_values(
                sort_col, ascending=False, na_position="last").reset_index(drop=True)

        # ---- 5. 落盘 ----
        if save and not selected.empty:
            os.makedirs(self.output_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            fpath = os.path.join(self.output_dir, f"pick_{as_of}_{trigger_label}_{ts}.csv")
            selected.to_csv(fpath, index=False, encoding="utf-8-sig")
            logger.info(f"选股结果已落盘：{fpath}（共 {len(selected)} 只）")

        # ---- 6. 审计信息 ----
        info = {
            "as_of": as_of,
            "trigger_label": trigger_label,
            "score_source": score_source,
            "score_note": score_note,
            "selected_count": len(selected),
            "rejected_count": len(rejected),
            **enrich_info,
        }
        logger.info(
            f"[{trigger_label}] 选股完成：入选 {len(selected)} 只 / 拒绝 {len(rejected)} 只 "
            f"(as_of={as_of}, 排序依据={score_source})"
        )
        return selected, rejected, info
