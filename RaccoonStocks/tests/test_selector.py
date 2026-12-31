"""独立选股器单测：时点、门槛、独立排序与理由。"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

import selector

TZ = ZoneInfo("Asia/Shanghai")
DECISION = {
    "price_range": [4, 15], "gap_pct_range": [0, 6], "change_pct_range": [2, 5],
    "min_volume_ratio": 1.0, "min_distance_to_limit_pct": 0.5,
    "turnover_range": [3, 15], "snapshot_max_age_minutes": 20,
    "max_candidates": 3, "min_score": 0,
}


def morning_row(code, name, price, gap, vr, ar, ub, bg, dist, mcap_yi, **extra):
    row = {
        "code": code, "name": name, "price": price, "gap_pct": gap,
        "volume_ratio": vr, "auction_amount_ratio_pct": ar,
        "unmatched_buy_ratio": ub, "board_avg_gap_pct": bg,
        "distance_to_limit_up_pct": dist, "market_cap_yuan": mcap_yi * 1e8,
        "is_one_word_limit": False, "at_limit_up": False,
    }
    row.update(extra)
    return row


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "RaccoonStocks"
        (self.root / "var/auction_picks").mkdir(parents=True)
        (self.root / "output").mkdir(parents=True)
        (self.root / "var/factor_cache/raw").mkdir(parents=True)
        self._patch(selector, "ROOT", self.root)
        self._patch(selector, "HOME", self.home)

    def _patch(self, obj, name, value):
        p = patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def _morning_snapshot(self, stamp="2026-12-30T09:27:11+08:00"):
        payload = {
            "date": "2026-12-30", "as_of": "20261230", "generated_at": stamp,
            "quote_time": "09:24:26", "data_fallback": {"used": True},
            "universe": [
                morning_row("002829", "星网宇达", 13.85, 3.75, 10.6, 0.11, 0.0, 3.75, 6.06, 27.7),
                morning_row("603065", "宿迁联盛", 11.5, 5.41, 11.35, 0.06, 0.06, 5.41, 4.35, 45.7),
                morning_row("002735", "王子新材", 11.27, 4.74, 5.45, 0.15, 0.0, 4.74, 5.06, 40.4),
                morning_row("600271", "航天信息", 7.8, 1.83, 12.47, 0.12, -0.01, 0.65, 8.08, 141.9),
                morning_row("000001", "一字板", 10.0, 5.0, 8.0, 0.2, 0.1, 5.0, 2.0, 50.0, is_one_word_limit=True),
            ],
        }
        path = self.root / "var/auction_picks/2026-12-30_first_board.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_morning_0927_ranks_three_with_reasons(self):
        self._morning_snapshot()
        now = datetime(2026, 12, 30, 9, 28, tzinfo=TZ)
        picks, gaps, sources = selector.morning("20261230", now, DECISION)
        self.assertEqual(gaps, [])
        self.assertEqual([p["code"] for p in picks], ["002829", "603065", "002735"])
        self.assertTrue(all(p["reasons"] for p in picks))
        self.assertIn("09:24", picks[0]["risk"])
        self.assertEqual(sources["generated_at"], "2026-12-30 09:27:11")

    def test_morning_rejects_stale_snapshot(self):
        self._morning_snapshot()
        now = datetime(2026, 12, 30, 10, 0, tzinfo=TZ)
        picks, gaps, _ = selector.morning("20261230", now, DECISION)
        self.assertEqual(picks, [])
        self.assertTrue(any("超过 20 分钟" in gap for gap in gaps))

    def test_morning_does_not_hard_fill(self):
        self._morning_snapshot()
        decision = dict(DECISION, max_candidates=3)
        decision["min_score"] = 99
        picks, gaps, _ = selector.morning(
            "20261230", datetime(2026, 12, 30, 9, 28, tzinfo=TZ), decision)
        self.assertEqual(picks, [])
        self.assertTrue(any("合格候选为零" in gap for gap in gaps))

    def _tail_fixture(self):
        end = datetime(2026, 12, 29)
        days = []
        day = end
        while len(days) < 25:
            if day.weekday() < 5:
                days.append(day)
            day -= timedelta(days=1)
        days = sorted(days)
        codes = {"002753": [6.0 + i * 0.02 for i in range(25)],
                 "600073": [5.0 + i * 0.01 for i in range(25)],
                 "002035": [4.5 - i * 0.005 for i in range(25)]}
        for day in days:
            rows = []
            for code, closes in codes.items():
                idx = days.index(day)
                rows.append({"ts_code": f"{code}.SZ" if code.startswith("0") else f"{code}.SH",
                             "trade_date": day.strftime("%Y%m%d"), "close": closes[idx],
                             "vol": 1000 + idx * 10})
            pd.DataFrame(rows).to_parquet(self.root / "var/factor_cache/raw" / f"{day:%Y%m%d}.parquet")
        text = """# 尾盘选股 · 2026-12-30（14:30）

> 生成 2026-12-30T14:32:12+08:00｜来源 eastmoney_mx｜价格区间 [4.0, 15.0]
> ⚠ 数据降级：均线字段缺失

| 代码 | 名称 | 现价 | 涨幅 | 量比 | 换手 | 流通市值 | 板块 | 均线多头 | 命中 |
|---|---|---|---|---|---|---|---|---|---|
| 002035 | 华帝股份 | 4.07 | +3.30% | 5.43 | 6.51% | 31.83亿 | — | — | 5/7（收盘位置需人工复核） |
| 600073 | 光明肉业 | 5.42 | +2.85% | 2.89 | 4.75% | — | — | — | 5/7（收盘位置需人工复核） |
| 002753 | 永东股份 | 6.66 | +2.30% | 2.74 | 4.55% | 19.70亿 | — | — | 5/7（收盘位置需人工复核） |
"""
        (self.root / "output/尾盘选股_20261230.md").write_text(text, encoding="utf-8")

    def test_tail_uses_prior_day_cache_and_returns_three(self):
        self._tail_fixture()
        picks, gaps, sources = selector.tail(
            "20261230", datetime(2026, 12, 30, 14, 33, tzinfo=TZ), DECISION)
        self.assertEqual(gaps, [])
        self.assertEqual(len(picks), 3)
        self.assertEqual(picks[0]["code"], "002753")
        self.assertIsNone(next(p for p in picks if p["code"] == "600073")["float_mv_yi"])
        self.assertTrue(all(p["prior"]["last_trade_date"] < "20261230" for p in picks))
        self.assertTrue(all("尾盘涨幅" in "；".join(p["reasons"]) for p in picks))
        self.assertTrue(sources["degraded"])

    def test_run_blocks_before_0927_and_allows_0927(self):
        self._morning_snapshot()
        rule = {"version": "v1.1", "morning": DECISION, "tail": DECISION}
        with patch.object(selector, "current_rule", return_value=rule), \
                patch("review.adaptive_decision", return_value=dict(DECISION, policy_version="adaptive-v1.1",
                                                                    action="hold", reason="样本不足",
                                                                    metrics={"verified_proxy": 0, "selected": 0,
                                                                             "t1_close_ge_4_count": 0})):
            early = selector.run("morning", "20261230",
                                 now=datetime(2026, 12, 30, 9, 26, tzinfo=TZ), save=False)
            self.assertEqual(early["status"], "no_pick")
            self.assertTrue(any("09:27" in gap for gap in early["gaps"]))
            on_time = selector.run("morning", "20261230",
                                   now=datetime(2026, 12, 30, 9, 28, tzinfo=TZ), save=False)
            self.assertEqual(on_time["status"], "candidates")
            self.assertEqual(len(on_time["picks"]), 3)

    def test_report_contains_reasons(self):
        result = {
            "status": "candidates", "run_at": "2026-12-30T09:28:00+08:00", "sources": {},
            "rule_version": "v1.1", "gaps": [],
            "adaptive_decision": {"policy_version": "adaptive-v1.1", "action": "hold", "reason": "样本不足",
                                  "metrics": {"verified_proxy": 0, "selected": 0, "t1_close_ge_4_count": 0}},
            "picks": [{"code": "002829", "name": "星网宇达", "price": 13.85, "score": 59.4,
                       "reasons": ["竞价高开 +3.75%", "量比 10.60"], "risk": "需复核"}],
        }
        report = selector.render_report("morning", "20261230", result)
        self.assertIn("选股理由", report)
        self.assertIn("竞价高开 +3.75%", report)


if __name__ == "__main__":
    unittest.main()
