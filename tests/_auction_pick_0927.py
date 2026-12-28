# -*- coding: utf-8 -*-
"""9:27 竞价出票：首板池 -> 风控过滤 -> 竞价行情 -> 评分推荐 3 只"""
import sys, json, time
sys.path.insert(0, r"G:\qlong-xzh")
from datetime import datetime
from src.data.tdx_client import get_client

RISK_MIN, RISK_MAX = 4.0, 15.0  # 与 config/strategy.json 一致

with open(r"G:\qlong-xzh\var\auction_picks\2026-12-28_first_board_candidates.json", encoding="utf-8") as f:
    cands = json.load(f)

# 风控：价格 4~15 元
kept, rejected = [], []
for c in cands:
    if RISK_MIN <= c["close_1225"] <= RISK_MAX:
        kept.append(c)
    else:
        rejected.append((c["code"], c["close_1225"]))
print("风控通过:", len(kept), "只; 剔除:", rejected)

client = get_client()
rows = []
for c in kept:
    code = c["code"]
    setcode = "1" if code.startswith("6") else "0"
    try:
        q = client.quotes(code)
        # 结构自适应：可能在 dict 嵌套里
        hq = q
        if isinstance(q, dict):
            for key in ("HQInfo", "hq", "data"):
                if key in q and isinstance(q[key], dict):
                    hq = q[key]
                    break
        def g(*names, default=None):
            for n in names:
                for d in (hq, q if isinstance(q, dict) else {}):
                    if isinstance(d, dict) and n in d:
                        return d[n]
            return default
        now = g("Now", "now", "price")
        pre = g("Close", "pre_close", "PreClose")
        vol = g("Volume", "volume")
        lb = g("LB", "lb", "liangbi")
        hq_date = g("HQDate", "hq_date")
        name = g("Name", "name", "jc", "ZGF9")
        rows.append({"code": code, "name": name, "auction_price": now, "pre_close": pre,
                     "auction_vol": vol, "lb": lb, "hq_date": hq_date,
                     "close_1225": c["close_1225"], "turnover": c["turnover"],
                     "vol_ratio_1225": c["vol_ratio"], "circ_mv_yi": c["circ_mv_yi"],
                     "pct_1225": c["pct_1225"], "ok": True})
        if len(rows) == 1:
            print("字段样本 keys:", sorted(hq.keys())[:30] if isinstance(hq, dict) else type(hq))
    except Exception as e:
        rows.append({"code": code, "ok": False, "err": str(e)[:100]})
    time.sleep(0.2)

df = rows
ok = [r for r in df if r.get("ok")]
print("行情获取:", len(ok), "/", len(df))

# 竞价涨幅
for r in ok:
    try:
        r["gap_pct"] = round((float(r["auction_price"]) - float(r["pre_close"])) / float(r["pre_close"]) * 100, 2)
    except Exception:
        r["gap_pct"] = None

# 评分：竞价涨幅(1~6%最优) + 昨日量比 + 换手适中 + 小流通市值
def score(r):
    s = 0.0
    gap = r["gap_pct"]
    if gap is not None:
        if 2.0 <= gap <= 6.0:
            s += 40
        elif 0.5 <= gap < 2.0:
            s += 25
        elif 6.0 < gap <= 8.0:
            s += 20
        elif -1.0 <= gap < 0.5:
            s += 10
        # 低开(<-1%)或大幅高开(>8%)不加/减分
        else:
            s -= 10
    vr = float(r.get("vol_ratio_1225") or 0)
    s += min(vr * 4, 20)                       # 昨日放量
    t = float(r.get("turnover") or 0)
    if 5 <= t <= 20:
        s += 15
    elif 2 <= t < 5 or 20 < t <= 30:
        s += 8
    mv = float(r.get("circ_mv_yi") or 999)
    s += max(0, 15 - mv / 10)                  # 小市值偏好
    s += min(float(r.get("lb") or 0) * 2, 10)  # 竞价量比
    return round(s, 1)

for r in ok:
    r["score"] = score(r)

ok.sort(key=lambda x: x["score"], reverse=True)
print("\n=== 竞价评分排名 ===")
for r in ok:
    print(f"{r['code']} {str(r.get('name') or ''):8s} 竞价{r['auction_price']} 涨幅{r['gap_pct']}% "
          f"昨日量比{r['vol_ratio_1225']} 换手{r['turnover']}% 流通{r['circ_mv_yi']}亿 得分{r['score']}")

# 保存 + 输出推荐
out_dir = r"G:\qlong-xzh\output"
ts = datetime.now().strftime("%H%M%S")
top3 = ok[:3]
rec_path = rf"{out_dir}\pick_20261228_0927_{ts}.json"
with open(rec_path, "w", encoding="utf-8") as f:
    json.dump({"generated_at": datetime.now().isoformat(), "strategy": "首板竞价接力(4-15元)",
               "candidates_total": len(cands), "risk_passed": len(kept),
               "top3": top3, "all_ranked": ok}, f, ensure_ascii=False, indent=1)
print("\n推荐已保存:", rec_path)
print("\n*** TOP3 ***")
for i, r in enumerate(top3, 1):
    print(f"{i}. {r['code']} {r.get('name') or ''} 竞价{r['auction_price']} 涨幅{r['gap_pct']}% 得分{r['score']}")