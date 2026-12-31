"""小浣熊独立研究复盘的确定性单测，不写系统数据。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import review
import selector


class IndependentReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "RaccoonStocks"
        (self.home / "runs").mkdir(parents=True)
        (self.root / "var/factor_cache/raw").mkdir(parents=True)
        (self.root / "var").mkdir(exist_ok=True)
        self._patch(review, "ROOT", self.root)
        self._patch(review, "HOME", self.home)
        self._patch(review, "RAW", self.root / "var/factor_cache/raw")
        self._patch(selector, "ROOT", self.root)
        self._patch(selector, "HOME", self.home)
        (self.home / "rules").mkdir()
        (self.home / "rules/active.json").write_text(json.dumps({"active_version": "v1.0"}), encoding="utf-8")
        (self.home / "rules/v1.0.json").write_text(json.dumps({
            "version": "v1.0", "morning": {"mainline_min": 70, "max_candidates": 3},
            "tail": {"mainline_min": 70, "max_candidates": 3}}), encoding="utf-8")
        (self.home / "rules/adaptive-v1.json").write_text(json.dumps({
            "version": "adaptive-v1", "lookback_trading_days": 20,
            "minimum_pick_days_per_mode": 5, "minimum_verified_per_mode": 10,
            "minimum_coverage_ratio": 0.8, "weak_t1_close_ge_4_rate_below_pct": 30,
            "when_weak": {"mainline_min": 80, "max_candidates": 1}}), encoding="utf-8")
        cal = {"2026": {f"202612{d:02d}": 1 for d in range(21, 32)}}
        (self.root / "var/trading_calendar.json").write_text(json.dumps(cal), encoding="utf-8")

    def _patch(self, obj, name, value):
        p = patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def _run(self, day, mode, code, price=10):
        path = self.home / "runs" / f"{day}_{mode}.json"
        path.write_text(json.dumps({"date": day, "mode": mode, "status": "candidates",
                                    "picks": [{"code": code, "name": "测试股", "price": price,
                                               "score": 80}], "run_at": f"{day[:4]}-{day[4:6]}-{day[6:]}T14:40:00+08:00",
                                    "rule_version": "v1.0"}), encoding="utf-8")

    def _quote(self, day, code="600001", close=10.1, high=10.2):
        pd.DataFrame([{"ts_code": f"{code}.SH", "trade_date": day,
                       "open": 10, "high": high, "low": 9.9, "close": close}]).to_parquet(
            self.root / "var/factor_cache/raw" / f"{day}.parquet")

    def test_no_pick_is_not_a_failed_stock(self):
        (self.home / "runs/20261230_morning.json").write_text(json.dumps({
            "date": "20261230", "mode": "morning", "status": "no_pick", "picks": []}), encoding="utf-8")
        self.assertEqual(review.entries(), [])
        self.assertIsNone(review.aggregate([])["t1_close_ge_4_rate_pct"])

    def test_strict_next_day_does_not_jump_to_later_cache(self):
        self._run("20261228", "morning", "600001")
        self._quote("20261230")  # 12-29 缺文件，不许把 12-30 当 T+1
        result, _ = review.snapshot("20261230")
        self.assertEqual(result[0]["t1_date"], "20261229")
        self.assertEqual(result[0]["status"], "unverified_missing_day_data")
        self.assertIsNone(result[0]["t1_close_return_pct"])

    def test_proxy_and_separate_mode_denominator(self):
        self._run("20261228", "morning", "600001")
        self._run("20261228", "tail", "600002")
        self._quote("20261229", "600001", close=10.2, high=10.7)
        rows, _ = review.snapshot("20261229")
        by = review.by_mode(rows)
        self.assertEqual(by["morning"]["t1_close_ge_4_count"], 0)
        self.assertEqual(by["morning"]["t1_high_ge_4_count"], 1)
        self.assertEqual(by["tail"]["verified_proxy"], 0)
        self.assertIsNone(by["tail"]["t1_close_ge_4_rate_pct"])

    def test_weak_evidence_tightens_only_one_mode(self):
        for day in range(21, 26):
            d = f"202612{day:02d}"
            self._run(d, "morning", "600001")
            self._run(d, "tail", "600002")
            # 第二条使用不同代码，保证每通道 10 条且尾盘命中强
            (self.home / "runs" / f"{d}_morning.json").write_text(json.dumps({
                "date": d, "mode": "morning", "status": "candidates",
                "picks": [{"code": c, "name": "测试", "price": 10} for c in ("600001", "600003")]}), encoding="utf-8")
            (self.home / "runs" / f"{d}_tail.json").write_text(json.dumps({
                "date": d, "mode": "tail", "status": "candidates",
                "picks": [{"code": c, "name": "测试", "price": 10} for c in ("600002", "600004")]}), encoding="utf-8")
            nxt = f"202612{day+1:02d}"
            pd.DataFrame([{"ts_code": f"{c}.SH", "trade_date": nxt, "open": 10,
                           "high": 10.6, "low": 9.8, "close": 10.1 if c in ("600001", "600003") else 10.6}
                          for c in ("600001", "600002", "600003", "600004")]).to_parquet(
                self.root / "var/factor_cache/raw" / f"{nxt}.parquet")
        weak = review.adaptive_decision("morning", "20261227")
        strong = review.adaptive_decision("tail", "20261227")
        self.assertEqual(weak["action"], "tighten")
        self.assertEqual((weak["mainline_min"], weak["max_candidates"]), (80, 1))
        self.assertEqual(strong["action"], "hold")
        self.assertEqual((strong["mainline_min"], strong["max_candidates"]), (70, 3))

    def test_weekly_requires_friday_t1_before_finalizing(self):
        self._run("20261225", "morning", "600001")
        self._quote("20261225")
        draft = review.weekly("20261227", save=False)
        self.assertIn("20261226", draft["pending_t1_days"])
        with self.assertRaisesRegex(ValueError, "T\\+1"):
            review.weekly("20261227", save=True)

    def test_incomplete_trade_day_prevents_adaptive_tightening(self):
        for day in range(21, 26):
            d = f"202612{day:02d}"
            (self.home / "runs" / f"{d}_morning.json").write_text(json.dumps({
                "date": d, "mode": "morning", "status": "candidates",
                "picks": [{"code": c, "name": "测试", "price": 10} for c in ("600001", "600003")]}), encoding="utf-8")
            nxt = f"202612{day+1:02d}"
            if nxt == "20261224":
                continue
            pd.DataFrame([{"ts_code": f"{c}.SH", "trade_date": nxt, "open": 10,
                           "high": 10.2, "low": 9.8, "close": 10.1}
                          for c in ("600001", "600003")]).to_parquet(
                self.root / "var/factor_cache/raw" / f"{nxt}.parquet")
        decision = review.adaptive_decision("morning", "20261227")
        self.assertEqual(decision["action"], "hold")
        self.assertIn("20261224", decision["missing_observation_days"])

    def test_connector_daily_quote_file_verifies_without_parquet(self):
        self._run("20261228", "morning", "600001")
        quote_dir = self.home / "data/quotes"
        quote_dir.mkdir(parents=True)
        (quote_dir / "20261229.json").write_text(json.dumps({
            "trade_date": "20261229", "source": "tushare.mcp.daily",
            "rows": [{"ts_code": "600001.SH", "trade_date": "20261229",
                      "open": 10, "high": 10.5, "low": 9.9, "close": 10.4}],
        }), encoding="utf-8")
        rows, _ = review.snapshot("20261229")
        self.assertEqual(rows[0]["status"], "verified_proxy")
        self.assertEqual(rows[0]["t1_close_return_pct"], 4.0)

    def test_advice_waits_for_sufficient_sample(self):
        advice = review.improvement_advice([])
        self.assertIn("样本未成熟", advice)


if __name__ == "__main__":
    unittest.main()
