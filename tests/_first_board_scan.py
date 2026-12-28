# -*- coding: utf-8 -*-
"""扫描 12-25 涨停股 -> 判定首板 -> 输出候选池（供 9:27 竞价推荐用）"""
import sys, json, time
sys.path.insert(0, r"G:\qlong-xzh")
import pandas as pd
from src.data.tdx_client import get_client

# 1) 全市场涨停名单（limit_status=2 语义已校验）
df = pd.read_pickle(r"G:\qlong-xzh\var\daily_basic_20261225.pkl")
lu = df[df["limit_status"] == 2].copy()
print("涨停总数:", len(lu))

client = get_client()

def board_limit_ratio(code: str) -> float:
    """涨停幅度：创业板(30)20%，主板(00/60)10%"""
    return 1.20 if code.startswith("30") else 1.10

rows = []
for _, r in lu.iterrows():
    code6 = r["ts_code"].split(".")[0]
    code = code6  # TDX 用 6 位代码
    rec = {"code": code, "close_1225": float(r["close"]),
           "turnover": float(r["turnover_rate"]), "vol_ratio": float(r["volume_ratio"]),
           "circ_mv_yi": round(float(r["circ_mv"]) / 1e4, 1)}
    try:
        setcode = '1' if code.startswith(('6',)) else '0'
        k = client.kline(code, setcode=setcode, want_num=10)
        k = k.reset_index()
        # 统一列名
        cols = {c.lower(): c for c in k.columns}
        date_col = cols.get("datetime") or cols.get("date") or k.columns[0]
        k["d"] = pd.to_datetime(k[date_col]).dt.strftime("%Y-%m-%d")
        k = k.sort_values("d").reset_index(drop=True)
        # 取 12-23 / 12-24 / 12-25
        kd = {row["d"]: row for _, row in k.iterrows()}
        days = sorted(kd.keys())
        rec["last_days"] = days[-3:]
        if "2026-12-25" in kd:
            row25 = kd["2026-12-25"]
            o = float(row25[[c for c in k.columns if c.lower() == "open"][0]])
            lo = float(row25[[c for c in k.columns if c.lower() == "low"][0]])
            cl = float(row25[[c for c in k.columns if c.lower() == "close"][0]])
            rec["open_1225"] = o
            rec["low_1225"] = lo
            rec["yizi"] = (o == lo == cl)  # 一字板：全天封死
        if "2026-12-24" in kd and len(days) >= 2:
            c24 = float(kd["2026-12-24"][[c for c in k.columns if c.lower() == "close"][0]])
            rec["close_1224"] = c24
            ratio = float(r["close"]) / c24
            rec["pct_1225"] = round((ratio - 1) * 100, 2)
            if "2026-12-23" in kd:
                c23 = float(kd["2026-12-23"][[c for c in k.columns if c.lower() == "close"][0]])
                ratio_prev = c24 / c23
                lim = board_limit_ratio(code)
                # 前日涨幅达到涨停幅度(留 0.3% 容差，四舍五入误差) => 昨日也涨停 => 连板
                rec["prev_limit_up"] = ratio_prev >= lim - 0.003
                rec["pct_1224"] = round((ratio_prev - 1) * 100, 2)
            else:
                rec["prev_limit_up"] = None
        else:
            rec["prev_limit_up"] = None
        rec["ok"] = True
    except Exception as e:
        rec["ok"] = False
        rec["err"] = str(e)[:120]
    rows.append(rec)
    time.sleep(0.15)  # 温和限速

res = pd.DataFrame(rows)
# 分类
res["is_first_board"] = res["ok"] & (res.get("prev_limit_up") == False)
res["is_lianban"] = res["ok"] & (res.get("prev_limit_up") == True)

pd.set_option("display.width", 200)
print("\n=== 连板（剔除） ===")
print(res[res["is_lianban"]][["code", "close_1225", "pct_1224", "pct_1225"]].to_string(index=False) if res["is_lianban"].any() else "(无)")
print("\n=== 首板 ===")
fb = res[res["is_first_board"]]
print(fb[["code", "close_1225", "pct_1225", "turnover", "vol_ratio", "circ_mv_yi", "yizi"]].to_string(index=False))
print("\n=== 数据异常 ===")
bad = res[~res["ok"]]
print(bad[["code", "err"]].to_string(index=False) if len(bad) else "(无)")
print("\nprev_limit_up 缺失(ok但无前日数据):", res[res["ok"] & res["prev_limit_up"].isna()]["code"].tolist())

# 保存候选池
out = fb.drop(columns=[c for c in ["last_days"] if c in fb.columns])
out.to_json(r"G:\qlong-xzh\var\auction_picks\2026-12-28_first_board_candidates.json",
            orient="records", force_ascii=False, indent=1)
print("\n候选池已保存: var/auction_picks/2026-12-28_first_board_candidates.json, 共", len(out), "只")