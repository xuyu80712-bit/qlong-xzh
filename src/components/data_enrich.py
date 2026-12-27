"""
数据字段契约对齐模块 (data_enrich)

职责：
将 gain4_pick 的输出字段，补齐为 risk_control 所需的输入字段，
弥合「选股输出」与「风控输入」之间的字段鸿沟。

字段契约（输出 → 风控输入）：
- price           : 当日收盘价         来源：快照的 close 列（硬依赖，缺失则报错）
- structure_score : 结构分（代理）     由 seal_proxy 派生：>=0.99→2, >=0.95→1, 否则→0
- money_flow      : 资金（三级优先）   ① 快照 money_flow 列（批量、免费）
                                       ② fund_fetcher 回调（TDX F10 实时主力净额，
                                          逐票网络调用，受 max_fund_fetch 上限约束）
                                       ③ 快照 amount（成交额代理，资金约束被放宽）
                                       均无 → NaN（风控拒绝，原因可审计）
"""

import logging
import pandas as pd

logger = logging.getLogger(__name__)

# seal_proxy 阈值（low/close，越接近 1 封板越稳）
STRONG_SEAL = 0.99
NORMAL_SEAL = 0.95


def _derive_structure_score(row):
    """
    由封板稳定度派生结构分。

    方向：seal_proxy = low/close ∈ [0,1]，越大封板越稳
    - >= 0.99 → 2（强封）
    - >= 0.95 → 1（正常封板）
    - < 0.95  → 0（弱封/炸板，风控会拒绝）
    """
    sp = row.get("seal_proxy")
    if sp is None or pd.isna(sp):
        return 0
    if sp >= STRONG_SEAL:
        return 2
    if sp >= NORMAL_SEAL:
        return 1
    return 0


def _fetch_money_flows(codes, fund_fetcher, max_fetch):
    """逐票调用 fund_fetcher 获取主力净额；返回 ({code: float|None}, n_fail)。"""
    capped = list(codes)[:max_fetch]
    flows, n_fail = {}, 0
    for code in capped:
        try:
            r = fund_fetcher(code)
            v = r.get("net_inflow") if isinstance(r, dict) else None
            v = float(v) if v is not None else None
        except Exception as e:
            logger.warning(f"[data_enrich] 资金流获取失败 {code}: {e}")
            v = None
        if v is None:
            n_fail += 1
        flows[code] = v
    return flows, n_fail


def enrich_candidates(result_df, snapshot_df, fund_fetcher=None, max_fund_fetch=50):
    """
    为 gain4 的候选股票补齐风控所需字段。

    Args:
        result_df: gain4_pick.pick_next_day_4pct 的返回值
                   （列：code, name, score, is_yizi, seal_proxy, seal_tier, ...）
        snapshot_df: snapshot_mgr.get_snapshot(as_of) 的返回值
                     （硬依赖：code, close 列）
        fund_fetcher: 可选回调 (code) -> dict（需含 net_inflow 键，单位元）。
                      仅当快照无 money_flow 列时启用；逐票网络调用，
                      失败/无记录置 NaN（风控拒绝）。生产环境用
                      pick_logic.make_tdx_fund_fetcher() 构建。
        max_fund_fetch: fund_fetcher 单次最大调用数（防配额爆炸），超限置 NaN。

    Returns:
        (enriched_df, enrich_info)
        - enriched_df: 补齐字段后的 DataFrame
        - enrich_info: 数据质量说明字典（用于审计）
    """
    info = {
        "price_source": None,
        "money_flow_source": None,
        "enriched_count": 0,
        "missing_price_count": 0,
        "warnings": [],
    }

    # 硬依赖校验：快照必须有 code + close
    for col in ("code", "close"):
        if col not in snapshot_df.columns:
            raise ValueError(f"快照缺少硬依赖列 '{col}'，无法补齐价格")

    # 防御：移除候选中可能与快照冲突的同名列
    df = result_df.copy()
    for col in ("close", "money_flow", "price", "structure_score"):
        if col in df.columns:
            df = df.drop(columns=[col])

    # 价格：快照 close → price（硬依赖）
    snap = snapshot_df[["code", "close"]].copy()
    df = df.merge(snap, on="code", how="left")
    df = df.rename(columns={"close": "price"})

    # 资金字段：三级优先 ① 快照 money_flow ② fund_fetcher ③ amount 代理
    if "money_flow" in snapshot_df.columns:
        df = df.merge(snapshot_df[["code", "money_flow"]], on="code", how="left")
        info["money_flow_source"] = "snapshot.money_flow (真实资金流)"
    elif fund_fetcher is not None:
        flows, n_fail = _fetch_money_flows(df["code"].unique(), fund_fetcher, max_fund_fetch)
        df["money_flow"] = df["code"].map(flows)
        info["money_flow_source"] = "TDX F10 实时主力净额 (fund_fetcher)"
        if len(df["code"].unique()) > max_fund_fetch:
            info["warnings"].append(
                f"候选数超过资金流抓取上限 {max_fund_fetch}，超出部分置 NaN（风控将拒绝）")
        if n_fail:
            info["warnings"].append(
                f"{n_fail} 只股票资金流获取失败/无记录，置 NaN（风控将拒绝，原因可审计）")
    elif "amount" in snapshot_df.columns:
        df = df.merge(
            snapshot_df[["code", "amount"]].rename(columns={"amount": "money_flow"}),
            on="code", how="left")
        info["money_flow_source"] = "snapshot.amount (成交额代理，资金约束实际被放宽)"
        info["warnings"].append(
            "无真实资金流数据（未传入 fund_fetcher），使用成交额作为 money_flow 代理")
    else:
        df["money_flow"] = float("nan")
        info["money_flow_source"] = "none"
        info["warnings"].append(
            "快照既无 money_flow 也无 amount，且未传入 fund_fetcher，资金约束无法校验（全部按 NaN → 拒绝）")

    # 派生结构分
    df["structure_score"] = df.apply(_derive_structure_score, axis=1)

    # 数据质量统计
    n_missing_price = int(df["price"].isna().sum())
    info["missing_price_count"] = n_missing_price
    info["enriched_count"] = len(df) - n_missing_price
    info["price_source"] = "snapshot.close"

    if n_missing_price:
        info["warnings"].append(f"{n_missing_price} 只候选在快照中未匹配到价格（风控将拒绝）")

    # 输出警告日志
    for w in info["warnings"]:
        logger.warning(f"[data_enrich] {w}")

    return df, info
