import unittest
from datetime import datetime, timezone
from pathlib import Path
import json
import tempfile

from daily_pipeline import run_daily_scan, _identity_bound_date
from test_fundamental_profile import complete_slow_grower_facts, synthetic_facts


INSTRUMENT_ID = "00000000-0000-0000-0000-000000000123"


def market_doc(omit_latest=False, omit_field=None, first_day=None,
              identity_valid_from="2020-01-01", close=42.5):
    # Frozen NYSE-session fixture for Nov 24–Dec 7, 2026 (Thanksgiving excluded).
    days = ["2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30",
            "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]
    if omit_latest:
        days.pop()
    if first_day:
        days = [day for day in days if day >= first_day]
    items = []
    for day in days:
        item = {"date": day, "close": close, "currency": "USD",
                "quality_status": "staged_unverified", "provider": "yahoo",
                "revision": 1, "published_at": f"{day}T21:30:00Z",
                "first_available_at": f"{day}T22:00:00Z",
                "observed_at": f"{day}T22:00:00Z", "ingested_at": f"{day}T22:01:00Z"}
        if omit_field:
            item.pop(omit_field, None)
        items.append(item)
    return {"instrument_id": INSTRUMENT_ID, "paper_eligible": False,
            "point_in_time_verified": False,
            "instrument_identity": {"instrument_id": INSTRUMENT_ID, "provider": "yahoo",
                "symbol": "SYNTH", "mic": "XNAS", "currency": "USD",
                "valid_from": identity_valid_from, "valid_to": None},
            "items": items}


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

    def test_timezone_aware_mkd_identity_timestamps_keep_date_validity_gate(self):
        timestamp = "2026-11-27T22:39:03.469167+01:00"
        universe = [dict(self.universe[0], valid_from=timestamp)]
        result = run_daily_scan(
            universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: market_doc(
                identity_valid_from=timestamp, first_day="2026-11-27"),
        )
        self.assertEqual(_identity_bound_date(timestamp).isoformat(), "2026-11-27")
        self.assertEqual(result["instruments_analyzed"], 1)
        self.assertEqual(result["ranked_count"], 1)
        self.assertEqual(result["excluded_count"], 0)
        self.assertFalse(result["ranking"][0]["paper_eligible"])

    def test_identity_timestamp_requires_explicit_timezone(self):
        with self.assertRaisesRegex(ValueError, "must have a timezone"):
            _identity_bound_date("2026-11-27T22:39:03")

    def sec(self, cik, *, user_agent, cache_dir):
        self.calls.append(("sec", cik))
        return synthetic_facts(), Path("/fixture/test-only.json")

    def test_changed_cik_blocks_before_reading_market(self):
        report = run_daily_scan(
            [dict(self.universe[0], sec_cik=777)], as_of=self.as_of,
            sec_user_agent="QA Research qa@example.com", cache_dir="/tmp/unused",
            resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: self.fail("unexpected market call"))
        self.assertEqual(report["excluded"][0]["reason"], "SEC_CIK_CHANGED_AFTER_UNIVERSE_DISCOVERY")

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
        self.assertEqual(row["category"], "STALWART")
        self.assertEqual(row["category_rejection_reason"], "CATEGORY_FACTS_MISSING")
        self.assertEqual(row["metrics"]["consecutive_positive_eps_years"], 4)
        self.assertEqual(set(row["category_policy"]["missing_metrics"]),
                         {"debt_to_equity", "stable_eps_years"})
        self.assertFalse(row["paper_eligible"])
        self.assertEqual(result["paper"]["mode"], "RESEARCH_ONLY")
        self.assertFalse(result["paper"]["paper_enabled"])
        self.assertFalse(result["paper"]["account_creation"])
        self.assertEqual(result["paper"]["status"], "BLOCKED")
        self.assertFalse(result["paper"]["live_execution_authorized"])
        self.assertIn("NO_CONFIRMED_ENTRY_SIGNAL", result["paper"]["blockers"])
        self.assertIn("LYNCH_PAPER_DSN_NOT_CONFIGURED", result["paper"]["blockers"])
        self.assertIn("jamais certifiées", result["persistent_warning"])
        self.assertEqual(self.calls, [("resolve", "SYNTH"), ("sec", 1234567)])

    def test_complete_accession_bound_profile_scores_only_from_observed_quote(self):
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve,
            sec_fetcher=lambda *a, **k: (complete_slow_grower_facts(), Path("/fixture/test-only.json")),
            market_reader=lambda *a, **k: market_doc(close=2.0),
        )
        row = result["ranking"][0]
        self.assertEqual(row["category"], "SLOW_GROWER")
        self.assertEqual(row["market"]["close"], 2.0)
        self.assertEqual(row["metrics"]["annual_dividend_per_share"], 0.20)
        self.assertLessEqual(row["profile"]["latest"]["filed"], row["fundamentals_cutoff"])
        self.assertEqual(row["category_policy"]["status"], "RESEARCH_RANKED")
        self.assertGreaterEqual(row["category_policy"]["score"], 70)
        self.assertTrue(row["category_policy"]["simulation_candidate"])
        self.assertFalse(row["paper_eligible"])
        self.assertFalse(result["paper"]["paper_enabled"])

        higher_quote = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve,
            sec_fetcher=lambda *a, **k: (complete_slow_grower_facts(), Path("/fixture/test-only.json")),
            market_reader=lambda *a, **k: market_doc(close=4.0),
        )["ranking"][0]
        self.assertEqual(higher_quote["market"]["close"], 4.0)
        self.assertFalse(higher_quote["category_policy"]["simulation_candidate"])

    def test_positive_eps_history_does_not_fill_stable_eps_strategy_input(self):
        facts = synthetic_facts()
        eps = facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
        revenue = facts["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]
        for index in range(4):
            eps[index]["val"] = 1.25 ** index
            revenue[index]["val"] = 100 * (1.22 ** index)
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve,
            sec_fetcher=lambda *a, **k: (facts, Path("/fixture/test-only.json")),
            market_reader=lambda *a, **k: market_doc(close=2.0),
        )
        row = result["ranking"][0]
        self.assertEqual(row["category"], "FAST_GROWER")
        self.assertEqual(row["metrics"]["consecutive_positive_eps_years"], 4)
        self.assertEqual(row["category_policy"]["reason"], "CATEGORY_FACTS_MISSING")
        self.assertIn("stable_eps_years", row["category_policy"]["missing_metrics"])
        self.assertNotIn("stable_eps_years", row["metrics"])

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

    def test_auto_universe_revalidates_exact_sec_issuer_name_before_companyfacts(self):
        item = dict(self.universe[0],
                    identity_confirmation_source="EXACT_SEC_TICKER_AND_ISSUER_NAME",
                    sec_issuer_name="SYNTHETIC TEST ENTITY")
        result = run_daily_scan(
            [item], as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused",
            resolver=lambda *_a, **_kw: {"ticker": "SYNTH", "cik": 1234567,
                                         "title": "DIFFERENT ISSUER"},
            sec_fetcher=lambda *_a, **_kw: self.fail(
                "Company Facts must not be fetched after the issuer mapping changes"),
            market_reader=lambda *_a, **_kw: self.fail(
                "MKD bars must not be requested after the issuer mapping changes"),
        )
        self.assertEqual(result["ranked_count"], 0)
        self.assertEqual(result["excluded"][0]["reason"],
                         "SEC_ISSUER_MAPPING_CHANGED_AFTER_UNIVERSE_DISCOVERY")

    def test_unresolved_fundamental_profile_is_reported_without_attribute_error(self):
        def unresolved_profile(*_args, **_kwargs):
            return {"score": 55, "peg": 0.9,
                    "lynch_profile": {"status": "UNRESOLVED", "latest": None,
                                      "reason": "LATEST_EPS_REVENUE_NOT_FROM_SAME_PROVENANCED_FILING"}}

        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: market_doc(), screen_function=unresolved_profile,
        )
        self.assertEqual(result["ranked_count"], 0)
        self.assertEqual(result["excluded"][0]["reason"],
                         "LYNCH_PROFILE_UNRESOLVED:"
                         "LATEST_EPS_REVENUE_NOT_FROM_SAME_PROVENANCED_FILING")

    def test_expected_exchange_session_rejects_stale_quote(self):
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: market_doc(omit_latest=True),
        )
        self.assertEqual(result["excluded"][0]["reason"],
                         "MKD_EXPECTED_SESSIONS_MISSING:2026-12-07")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_incomplete_mkd_source_contract_is_excluded_before_sec_facts(self):
        doc = market_doc(omit_field="revision")
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["excluded"][0]["reason"],
                         "MKD_BAR_PROVENANCE_INCOMPLETE:revision")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_operator_and_mkd_identity_validity_must_match(self):
        doc = market_doc(identity_valid_from="2026-11-25")
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["excluded"][0]["reason"], "MKD_IDENTITY_VALIDITY_MISMATCH")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_history_before_confirmed_listing_date_is_rejected(self):
        entry = dict(self.universe[0], valid_from="2026-11-30")
        doc = market_doc(identity_valid_from="2026-11-30")
        result = run_daily_scan(
            [entry], as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["excluded"][0]["reason"], "MKD_BAR_OUTSIDE_IDENTITY_VALIDITY")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_missing_identity_start_date_fails_closed(self):
        doc = market_doc()
        doc["instrument_identity"].pop("valid_from")
        result = run_daily_scan(
            self.universe, as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["excluded"][0]["reason"], "MKD_IDENTITY_VALID_FROM_REQUIRED")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_listing_date_is_inclusive_for_calendar_coverage(self):
        entry = dict(self.universe[0], valid_from="2026-11-30")
        doc = market_doc(first_day="2026-11-30", identity_valid_from="2026-11-30")
        result = run_daily_scan(
            [entry], as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["ranked_count"], 1)

    def test_history_beginning_after_listing_is_incomplete(self):
        entry = dict(self.universe[0], valid_from="2026-11-30")
        doc = market_doc(first_day="2026-12-01", identity_valid_from="2026-11-30")
        result = run_daily_scan(
            [entry], as_of=self.as_of, sec_user_agent="QA Research qa@example.com",
            cache_dir="/tmp/unused", resolver=self.resolve, sec_fetcher=self.sec,
            market_reader=lambda *a, **k: doc,
        )
        self.assertEqual(result["excluded"][0]["reason"],
                         "MKD_EXPECTED_SESSIONS_MISSING:2026-11-30")
        self.assertEqual(self.calls, [("resolve", "SYNTH")])

    def test_identity_interval_start_is_inclusive_end_is_exclusive(self):
        from market_calendar import identity_contains
        from datetime import date
        self.assertFalse(identity_contains(date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 8)))
        self.assertTrue(identity_contains(date(2026, 11, 30), date(2026, 11, 30), date(2026, 12, 8)))
        self.assertFalse(identity_contains(date(2026, 12, 8), date(2026, 11, 30), date(2026, 12, 8)))
        with self.assertRaisesRegex(ValueError, "MKD_IDENTITY_VALIDITY_DATE_REQUIRED"):
            identity_contains(date(2026, 12, 1), None, None)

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

    def test_daily_job_persists_paper_orchestration_summary_without_signal(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from daily_pipeline import main

        with tempfile.TemporaryDirectory() as directory:
            output = StringIO()
            with patch.dict("os.environ", {"LYNCHGROWTH_REPORT_DIR": directory}, clear=True):
                with redirect_stdout(output):
                    self.assertEqual(main(["--output-dir", directory]), 0)
            latest = json.loads((Path(directory) / "latest.json").read_text())
            emitted = json.loads(output.getvalue())
            self.assertEqual(latest, emitted)
            self.assertEqual(latest["paper_execution"]["status"], "BLOCKED")
            self.assertEqual(latest["paper_execution"]["reason"], "SCAN_NOT_OK")
            self.assertEqual(latest["paper_execution"]["ledger_writes"], 0)
            self.assertEqual(latest["paper_execution"]["real_orders"], 0)


if __name__ == "__main__":
    unittest.main()
