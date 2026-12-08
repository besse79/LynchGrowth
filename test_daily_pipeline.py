import unittest
from datetime import datetime, timezone
from pathlib import Path
import json
import tempfile

from daily_pipeline import run_daily_scan
from test_fundamental_profile import synthetic_facts


INSTRUMENT_ID = "00000000-0000-0000-0000-000000000123"


def market_doc(day="2026-12-07", expected_sessions=None):
    return {"instrument_id": INSTRUMENT_ID, "paper_eligible": False,
            "point_in_time_verified": False, "items": [{
                "date": day, "close": 42.5, "currency": "USD",
                "quality_status": "staged_unverified", "provider": "yahoo",
                "revision": 1, "source_version": "test-only-contract-v1",
                "published_at": f"{day}T21:30:00Z", "observed_at": f"{day}T22:00:00Z",
                "expected_sessions_after_market": expected_sessions or [],
            }]}


class DailyPipelineTests(unittest.TestCase):
    def setUp(self):
        self.universe = [{"ticker": "SYNTH", "instrument_id": INSTRUMENT_ID,
                          "currency": "USD", "identity_confirmed": True}]
        self.universe[0].update({"symbol": "SYNTH", "mic": "XNAS", "valid_from": "2020-01-01"})
        self.as_of = datetime(2026, 12, 8, 8, tzinfo=timezone.utc)
        self.calls = []

    def resolve(self, ticker, *, user_agent, cache_dir):
        self.calls.append(("resolve", ticker))
        return {"ticker": ticker, "cik": 1234567,
                "title": "SYNTHETIC TEST ENTITY", "mapping_source": "SEC_COMPANY_TICKERS"}

    def sec(self, cik, *, user_agent, cache_dir):
        self.calls.append(("sec", cik))
        return synthetic_facts(), Path("/fixture/test-only.json")

    def test_scans_and_ranks_sec_mkd_but_keeps_research_only(self):
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: market_doc(),
        )
        self.assertEqual(result["ranked_count"], 1)
        row = result["ranking"][0]
        self.assertEqual(row["status"], "RESEARCH_RANKED")
        self.assertEqual(row["score_basis"], "PEG: 100 at 0, 50 at 1, 0 at 2 or above")
        self.assertEqual(row["fundamentals_cutoff"], "2026-12-06")
        self.assertEqual(row["market"]["source"], "MKD_OBSERVED")
        self.assertEqual(row["category"], "SLOW_GROWER")
        self.assertEqual(row["category_rejection_reason"], "CATEGORY_FACTS_MISSING")
        self.assertFalse(row["paper_eligible"])
        self.assertEqual(result["paper"]["mode"], "RESEARCH_ONLY")
        self.assertFalse(result["paper"]["paper_enabled"])
        self.assertFalse(result["paper"]["account_creation"])
        self.assertIn("non certifiées", result["persistent_warning"])
        self.assertEqual(self.calls, [("resolve", "SYNTH"), ("sec", 1234567)])

    def test_contact_and_identity_fail_closed_before_network(self):
        result = run_daily_scan(
            [dict(self.universe[0], identity_confirmed=False)], as_of=self.as_of,
            sec_user_agent="QA Research qa@example.com", cache_dir="/tmp/unused",
            resolver=lambda *a, **k: self.fail("SEC ticker lookup must not run"),
            sec_fetcher=self.sec, market_reader=lambda *a, **k: self.fail("MKD must not run"),
        )
        self.assertEqual(result["excluded"][0]["reason"],
                         "SEC_MKD_IDENTITY_CONFIRMATION_REQUIRED")
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="", cache_dir="/tmp/unused",
            resolver=lambda *a, **k: self.fail("SEC lookup must not run without contact"),
            sec_fetcher=self.sec, market_reader=lambda *a, **k: self.fail("MKD must not run"),
        )
        self.assertEqual(result["excluded"][0]["reason"], "SEC_CONTACT_NOT_CONFIGURED")
        self.assertEqual(self.calls, [])

    def test_expected_exchange_session_rejects_stale_quote(self):
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: market_doc(expected_sessions=["2026-12-08"]),
        )
        self.assertEqual(result["excluded"][0]["reason"],
                         "MKD_OBSERVATION_STALE_BY_CALENDAR")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_incomplete_mkd_source_contract_is_excluded_before_sec_facts(self):
        doc = market_doc()
        del doc["items"][0]["source_version"]
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["excluded"][0]["reason"],
                         "MKD_PROVENANCE_INCOMPLETE:source_version")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_persisted_report_keeps_history_and_latest_copy(self):
        from daily_pipeline import persist_report
        report = {"as_of": self.as_of.isoformat(), "status": "BLOCKED",
                  "persistent_warning": "research only"}
        with tempfile.TemporaryDirectory() as directory:
            history = persist_report(report, directory)
            self.assertTrue(history.is_file())
            self.assertEqual(json.loads((Path(directory) / "latest.json").read_text()), report)
            another = persist_report(report, directory)
            self.assertNotEqual(history, another)
            self.assertEqual(len(list(Path(directory).glob("daily-*.json"))), 2)


if __name__ == "__main__":
    unittest.main()
