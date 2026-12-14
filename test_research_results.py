"""Public backtest summary cannot forward arbitrary local artifacts."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from chronological import backtest
from test_chronological import sessions
from research_results import read_backtest


class StudyResultsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "backtest.json"
        self.data = {"local": backtest(sessions([310, 150, 140]))}
        for horizon in ("1m", "3m", "6m", "12m", "full"):
            for name in ("integer", "fractional"):
                self.data[horizon + "_" + name] = backtest(
                    sessions([310, 150, 140]), local=False, fractional=name=="fractional")

    def publish(self):
        raw = json.dumps(self.data).encode()
        self.path.write_bytes(raw)
        self.path.with_suffix(".sha256").write_text(hashlib.sha256(raw).hexdigest())
        return read_backtest(self.root)

    def test_strip_trade_rows_and_internal_metadata(self):
        self.data["1m_fractional"]["private"] = "never return"
        result = self.publish()
        self.assertEqual(len(result["windows"]), 10)
        self.assertEqual(result["windows"][1]["trades"], 1)
        self.assertNotIn("never return", json.dumps(result))
        self.assertNotIn("instrument_id", json.dumps(result))
        self.assertFalse(result["certified"])

    def test_incomplete_stale_or_unsafe_files_are_unavailable(self):
        self.assertEqual(read_backtest(self.root)["status"], "UNAVAILABLE")
        self.publish()
        self.path.write_text("{}")
        self.assertEqual(read_backtest(self.root)["status"], "INVALID")
        self.path.unlink()
        self.path.symlink_to(self.path.with_suffix(".sha256"))
        self.assertEqual(read_backtest(self.root)["status"], "INVALID")

    def test_reject_inconsistent_values_and_false_certification(self):
        for key, value in [("certified", True), ("equity_eur", "999"), ("net_return", float("nan")),
                           ("sessions", 0), ("counts", {"crossings": 100})]:
            with self.subTest(key=key):
                row = self.data["full_integer"]
                old = row[key]
                row[key] = value
                self.assertEqual(self.publish()["status"], "INVALID")
                row[key] = old

    def test_fees_and_distribution_reconcile_before_publication(self):
        row = self.data["full_fractional"]
        row["gross_return"] += .001
        self.assertEqual(self.publish()["status"], "INVALID")
        row["gross_return"] -= .001
        self.assertEqual(self.publish()["status"], "EXPLORATORY")
        row["crossing_scores"]["categories"]["fast_grower"]["qualified"] += 1
        self.assertEqual(self.publish()["status"], "INVALID")
