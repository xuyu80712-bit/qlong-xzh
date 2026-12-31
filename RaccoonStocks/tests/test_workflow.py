"""10:00 卖出、每日总结与本地策略调整的确定性测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import daily_summary
import self_check
import sell_1000
import selector

TZ = ZoneInfo("Asia/Shanghai")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "RaccoonStocks"
        for folder in ("runs", "sales", "rules", "daily", "selfcheck", "performance"):
            (self.home / folder).mkdir(parents=True)
        (self.root / "var/auction_picks").mkdir(parents=True)
        (self.root / "var/limitup_archive").mkdir(parents=True)
        (self.root / "output").mkdir(parents=True)
        (self.root / "var/trading_calendar.json").write_text(json.dumps(
            {"2026": {d: 1 for d in ("20261229", "20261230", "20261231", "20270104")}}), encoding="utf-8")
        (self.root / "var/settings.json").write_text(json.dumps(
            {"tushare_token": "x", "mx_apikey": "y"}), encoding="utf-8")
        for module in (sell_1000, daily_summary, self_check):
            self._patch(module, "ROOT", self.root)
            self._patch(module, "HOME", self.home)
        self._patch(selector, "ROOT", self.root)
        self._patch(selector, "HOME", self.home)
        (self.home / "rules/active.json").write_text(json.dumps({"active_version": "v1.1"}), encoding="utf-8")
        (self.home / "rules/v1.1.json").write_text(json.dumps({
            "version": "v1.1", "morning": {"min_score": 0, "max_candidates": 3},
            "tail": {"min_score": 0, "max_candidates": 3}}), encoding="utf-8")
        (self.home / "rules/strategy-config.json").write_text(json.dumps({
            "local_adaptation": {"min_verified": 10, "min_pick_days": 5, "min_coverage": 0.8,
                                 "weak_win_rate_pct": 40, "strong_win_rate_pct": 60,
                                 "strong_avg_return_pct": 1.0, "score_step": 5,
                                 "max_candidates_step": 1, "score_ceiling": 85,
                                 "max_candidates_ceiling": 3, "max_candidates_floor": 1},
            "system_advice": {"min_verified": 20, "min_pick_days": 10, "min_weeks": 2, "min_coverage": 0.8},
        }), encoding="utf-8")
        self._runs()

    def _patch(self, obj, name, value):
        p = patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def _runs(self):
        (self.home / "runs/20261230_morning.json").write_text(json.dumps({
            "date": "20261230", "mode": "morning", "status": "candidates",
            "picks": [{"code": "600001", "name": "甲", "price": 10.0},
                      {"code": "600002", "name": "乙", "price": 20.0}],
        }), encoding="utf-8")
        (self.home / "runs/20261230_tail.json").write_text(json.dumps({
            "date": "20261230", "mode": "tail", "status": "candidates",
            "picks": [{"code": "000001", "name": "丙", "price": 5.0}],
        }), encoding="utf-8")

    def test_next_day_1000_jobs_include_previous_morning_and_tail(self):
        jobs = sell_1000.pick_jobs("20261231")
        self.assertEqual([(j["pick_date"], j["mode"], j["code"]) for j in jobs],
                         [("20261230", "morning", "600001"), ("20261230", "morning", "600002"),
                          ("20261230", "tail", "000001")])
        self.assertTrue(all(j["sell_date"] == "20261231" for j in jobs))

    def test_live_sell_uses_mx_quote_and_computes_win(self):
        quotes = {"600001": 10.5, "600002": 19.0, "000001": 5.2}
        with patch("mx_quote.fetch_quote", side_effect=lambda code, root, expected_day=None: {
                "code": code, "price": quotes[code], "as_of": expected_day, "source": "eastmoney_mx"}):
            result = sell_1000.run("20261231", now=datetime(2026, 12, 31, 10, 0, tzinfo=TZ),
                                   mode="live", save=False)
        self.assertEqual(result["status"], "verified")
        self.assertEqual([j["return_pct"] for j in result["jobs"]], [5.0, -5.0, 4.0])
        self.assertEqual([j["win"] for j in result["jobs"]], [True, False, True])

    def test_live_sell_outside_window_does_not_write(self):
        result = sell_1000.run("20261231", now=datetime(2026, 12, 31, 9, 0, tzinfo=TZ),
                               mode="live", save=True)
        self.assertEqual(result["status"], "outside_window")
        self.assertFalse((self.home / "sales/20261231_1000.json").exists())

    def _verified_records(self, n=10, wins=3, start_day=20261221):
        records = []
        base = datetime.strptime(str(start_day), "%Y%m%d")
        for i in range(n):
            pick_day = (base.replace(day=1) if False else base)
            records.append({"pick_date": f"202612{21 + i % 5:02d}", "mode": "morning",
                            "status": "verified_1000", "return_pct": 1.0 if i < wins else -1.0})
        return records

    def test_local_strategy_tightens_after_enough_weak_samples(self):
        records = self._verified_records()
        config = daily_summary.load(self.home / "rules/strategy-config.json")
        with patch.object(selector, "current_rule", return_value={
                "morning": {"min_score": 0, "max_candidates": 3},
                "tail": {"min_score": 0, "max_candidates": 3}}):
            decision = daily_summary.strategy_tuner("20261231", records, config, save=True)
        self.assertEqual(decision["action"], "tighten")
        self.assertEqual((decision["new_min_score"], decision["new_max_candidates"]), (5, 2))
        override = json.loads((self.home / "rules/local_override.json").read_text(encoding="utf-8"))
        self.assertEqual(override["effective_from"], "20270104")
        self.assertEqual(override["min_score"], 5)

    def test_local_override_only_effective_from_next_day(self):
        (self.home / "rules/local_override.json").write_text(json.dumps({
            "effective_from": "20270104", "min_score": 5, "max_candidates": 2}), encoding="utf-8")
        self.assertEqual(selector.current_rule("20261231")["morning"]["min_score"], 0)
        self.assertEqual(selector.current_rule("20270104")["morning"]["min_score"], 5)
        self.assertEqual(selector.current_rule("20270104")["morning"]["max_candidates"], 2)

    def test_system_advice_waits_for_maturity(self):
        records = self._verified_records(10)
        config = daily_summary.load(self.home / "rules/strategy-config.json")
        advice = daily_summary.system_advice("20261231", records, config, save=False)
        self.assertFalse(advice["mature"])
        self.assertIn("未成熟", advice["text"])

    def test_self_check_flags_existing_today_run(self):
        result = self_check.check("20261231", now=datetime(2026, 12, 31, 9, 0, tzinfo=TZ), save=False)
        self.assertEqual(result["status"], "ready")
        (self.home / "runs/20261231_morning.json").write_text("{}", encoding="utf-8")
        blocked = self_check.check("20261231", now=datetime(2026, 12, 31, 9, 0, tzinfo=TZ), save=False)
        self.assertEqual(blocked["status"], "blocked")
        self.assertTrue(any(x["name"] == "当日早盘档案未占用" and not x["ok"] for x in blocked["checks"]))


if __name__ == "__main__":
    unittest.main()
