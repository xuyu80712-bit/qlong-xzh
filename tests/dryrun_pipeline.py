# -*- coding: utf-8 -*-
"""
干跑（dry-run）：用真实历史数据验证出票主链路连通性。
数据源：var/daily_basic_20261225.pkl（2026-12-25 全市场日线面板，真实代码/收盘价）
两轮验证：
  Round A：快照含 amount 列 → 验证「成交额代理」路径（选中→排序→落盘）
  Round B：快照不含 money_flow/amount，传 TDX fund_fetcher → 验证「实时资金流」路径（真实网络调用）
候选构造：真实涨停池（limit_status==1）+ 边界样本（一字板/快照缺失/低价股）
声明：seal_proxy 与 momentum_20d 为合成值（历史文件无盘中最低价/20日动量），仅用于验证分支逻辑。
"""
import io
import sys
import os
import glob

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import datetime
import pandas as pd

from src.core.snapshot_mgr import SnapshotManager
from src.components.pick_logic import PickTrigger, make_tdx_fund_fetcher

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AS_OF = "2026-12-25"


def load_panel():
    df = pd.read_pickle(os.path.join(PROJECT, "var", "daily_basic_20261225.pkl"))
    df = df.copy()
    df["code"] = df["ts_code"].str.split(".").str[0]  # 603106.SH -> 603106
    return df


def build_snapshot(panel, include_amount):
    snap = pd.DataFrame({
        "code": panel["code"],
        "close": panel["close"].astype(float),
        "turnover": panel["turnover_rate"].astype(float),
        "vol_ratio": panel["volume_ratio"].astype(float),
        "float_mv": panel["circ_mv"].astype(float),
    })
    # 合成因子列（历史文件无动量数据，仅用于验证评分链路是否接通）
    snap["momentum_20d"] = ((panel["close"] % 17) / 17.0 * 20 - 10).round(2)
    if include_amount:
        # 合成成交额代理（验证 amount 回退路径；真实生产由 fund_fetcher 替代）
        snap["amount"] = (panel["circ_mv"] * 0.02).round(1)
    idx = pd.to_datetime(panel["trade_date"], format="%Y%m%d")
    snap.index = pd.DatetimeIndex(idx)
    return snap


def build_candidates(panel, n_pool=10):
    pool = panel[panel["limit_status"] == 1].copy()
    pool = pool.sort_values("turnover_rate", ascending=False).head(n_pool)
    rows = []
    # 三档 seal_proxy：强封(2分)/正常封(1分)/弱封(0分被拒)
    seals = [0.995, 0.995, 0.996, 0.99, 0.97, 0.97, 0.96, 0.90, 0.995, 0.98]
    for i, (_, r) in enumerate(pool.iterrows()):
        rows.append({
            "code": r["code"], "name": f"涨停池{i+1}", "score": 80 - i,
            "is_yizi": False, "seal_proxy": seals[i % len(seals)],
        })
    # 边界样本 1：一字板（应被剔除，实盘不可买）
    yizi_code = pool.iloc[0]["code"] if len(pool) else "600001"
    rows.append({"code": yizi_code, "name": "一字板样本", "score": 99,
                 "is_yizi": True, "seal_proxy": 1.0})
    # 边界样本 2：快照中不存在的代码（缺价格分支）
    rows.append({"code": "999998", "name": "缺失样本", "score": 90,
                 "is_yizi": False, "seal_proxy": 0.99})
    # 边界样本 3：低价股 close<4（价格区间拒绝）——从面板找真实低价股
    low = panel[panel["close"] > 0]
    if len(low):
        low = low.sort_values("close").iloc[0]
        rows.append({"code": low["code"], "name": "低价样本", "score": 70,
                     "is_yizi": False, "seal_proxy": 0.995, "_real_close": float(low["close"])})
    cands = pd.DataFrame(rows)
    return cands


def run_round(tag, panel, include_amount, use_fund_fetcher):
    print("=" * 62)
    print(f"[{tag}] include_amount={include_amount} fund_fetcher={use_fund_fetcher}")
    print("=" * 62)

    snap = build_snapshot(panel, include_amount)
    cands = build_candidates(panel)
    if "_real_close" in cands.columns:
        real_close = cands.dropna(subset=["_real_close"])["_real_close"].iloc[0] if cands["_real_close"].notna().any() else None
        print(f"  低价样本真实 close = {real_close}")

    # 快照写入（PickTrigger 内部自建 SnapshotManager，这里替换为已灌入数据的实例）
    mgr = SnapshotManager()
    meta = mgr.create_snapshot(snap, source="dryrun", as_of=pd.Timestamp(AS_OF))
    print(f"  快照已建：{meta.row_count} 行, key={meta.key[:8]}...")

    trigger = PickTrigger(config_path=os.path.join(PROJECT, "config", "strategy.json"))
    trigger._snapshots = mgr

    fetcher = make_tdx_fund_fetcher() if use_fund_fetcher else None
    selected, rejected, info = trigger.execute_pick(
        cands, as_of=AS_OF, trigger_label=tag, save=True, fund_fetcher=fetcher)

    print(f"\n  --- 审计信息 ---")
    for k, v in info.items():
        print(f"  {k}: {v}")
    print(f"\n  --- 入选 {len(selected)} 只 ---")
    if len(selected):
        cols = [c for c in ["code", "name", "price", "structure_score", "money_flow",
                            "composite_score", "score"] if c in selected.columns]
        print(selected[cols].to_string(index=False))
    print(f"\n  --- 拒绝 {len(rejected)} 只（原因分布）---")
    if len(rejected):
        print(rejected.groupby("reject_reason")["code"].apply(list).to_string())
    return selected, rejected, info


def main():
    panel = load_panel()
    print(f"面板：{len(panel)} 只，涨停池(status==1) {int((panel['limit_status']==1).sum())} 只\n")

    # Round A：本地代理链路（amount 列回退）
    selA, rejA, infoA = run_round("DRYRUN_A", panel, include_amount=True, use_fund_fetcher=False)

    # Round B：实时资金流链路（TDX F10 真实网络调用）
    try:
        selB, rejB, infoB = run_round("DRYRUN_B", panel, include_amount=False, use_fund_fetcher=True)
    except Exception as e:
        print(f"\n[Round B] 网络路径失败：{type(e).__name__}: {e}")
        selB, rejB, infoB = None, None, {"error": str(e)}

    # 落盘验证
    files = sorted(glob.glob(os.path.join(PROJECT, "output", f"pick_{AS_OF}_DRYRUN_*.csv")))
    print("\n" + "=" * 62)
    print("落盘文件：")
    for f in files:
        print(f"  {f}  ({os.path.getsize(f)} bytes)")

    # 结论断言
    print("\n" + "=" * 62)
    ok = True
    checks = [
        ("Round A 链路跑通（无 error）", "error" not in infoA),
        ("Round A 有入选（代理路径）", selA is not None and len(selA) > 0),
        ("一字板被剔除", rejA is not None and "一字板" in "".join(reja_ := rejA["reject_reason"].astype(str).tolist())),
        ("缺失代码被拒绝", rejA is not None and "999998" in "".join(rejA["code"].astype(str).tolist())),
        ("落盘 CSV 生成", len(files) >= 1),
    ]
    for label, passed in checks:
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}")
        ok = ok and passed
    print("=" * 62)
    print("干跑结论：", "全链路连通 ✅" if ok else "存在断点 ❌（见上）")


if __name__ == "__main__":
    main()
