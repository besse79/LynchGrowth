import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from contextlib import redirect_stdout
from unittest.mock import patch
import os

from mkd_sec_universe import (
    SEC_TICKERS_URL,
    discover_sec_confirmed_universe,
    fetch_mkd_universe,
    fetch_sec_ticker_records,
)


AS_OF = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
ID_1 = "00000000-0000-0000-0000-000000000001"
ID_2 = "00000000-0000-0000-0000-000000000002"


def identity(iid=ID_1, *, symbol="AAPL", name="Apple Inc.", mic="XNAS",
             currency="USD", asset_type="stock", status="active"):
    return {"instrument_id": iid, "name": name, "asset_type": asset_type,
            "status": status, "provider": "yahoo", "symbol": symbol,
            "mic": mic, "currency": currency,
            "valid_from": "2020-01-01T00:00:00+00:00", "valid_to": None}


class FetchMkdUniverseTests(unittest.TestCase):
    def test_reads_all_pages_and_checks_cutoff_and_identity_only_contract(self):
        docs = [
            {"as_of": AS_OF.isoformat(), "identity_only": True, "paper_eligible": False,
             "items": [identity()], "next_offset": 1},
            {"as_of": AS_OF.isoformat(), "identity_only": True, "paper_eligible": False,
             "items": [identity(ID_2, symbol="MSFT", name="Microsoft Corporation")],
             "next_offset": None},
        ]
        calls = []

        def opener(url, timeout):
            calls.append(url)
            return io.BytesIO(json.dumps(docs[len(calls)-1]).encode())

        result = fetch_mkd_universe(AS_OF, base_url="http://mkd.test", opener=opener,
                                    page_size=1)
        self.assertEqual(len(result["items"]), 2)
        self.assertTrue(result["identity_only"])
        self.assertFalse(result["paper_eligible"])
        self.assertIn("offset=0", calls[0])
        self.assertIn("offset=1", calls[1])

    def test_rejects_mkd_pagination_with_wrong_cutoff_or_duplicates(self):
        doc = {"as_of": "2026-12-10T12:00:00+00:00", "identity_only": True,
               "paper_eligible": False, "items": [identity()], "next_offset": None}
        with self.assertRaisesRegex(ValueError, "cutoff mismatch"):
            fetch_mkd_universe(AS_OF, opener=lambda *_a, **_kw: io.BytesIO(json.dumps(doc).encode()))


class FetchSecTickerRecordsTests(unittest.TestCase):
    def test_fetch_uses_approved_contact_and_caches_validated_mapping(self):
        seen = []
        payload = json.dumps({"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}).encode()

        def opener(request, timeout):
            seen.append((request, timeout))
            return io.BytesIO(payload)

        with tempfile.TemporaryDirectory() as cache:
            fetched = fetch_sec_ticker_records("Hermes Digital Consulting test@example.com",
                                                cache, opener=opener)
            cached = fetch_sec_ticker_records("Hermes Digital Consulting test@example.com",
                                               cache, opener=lambda *_a, **_kw: self.fail("should be cached"))
        self.assertEqual(seen[0][0].full_url, SEC_TICKERS_URL)
        self.assertEqual(seen[0][0].get_header("User-agent"),
                         "Hermes Digital Consulting test@example.com")
        self.assertEqual(fetched["records"][0]["cik"], 320193)
        self.assertFalse(fetched["cached"])
        self.assertTrue(cached["cached"])


class DiscoverUniverseTests(unittest.TestCase):
    def setUp(self):
        self.sec = [
            {"ticker": "AAPL", "cik": 320193, "title": "Apple Inc."},
            {"ticker": "MSFT", "cik": 789019, "title": "Microsoft Corp."},
        ]

    def test_only_exact_ticker_and_normalized_issuer_name_are_auto_confirmed(self):
        mkd = [identity(),
               identity(ID_2, symbol="MSFT", name="Microsoft Corp."),
               identity("00000000-0000-0000-0000-000000000003", symbol="FAKE",
                        name="Microsoft Corp."),
               identity("00000000-0000-0000-0000-000000000004", symbol="MSFT",
                        name="Wrong Issuer")]
        result = discover_sec_confirmed_universe(mkd, self.sec, as_of=AS_OF)
        self.assertEqual([row["symbol"] for row in result["eligible"]], ["AAPL", "MSFT"])
        self.assertTrue(all(row["identity_confirmed"] for row in result["eligible"]))
        self.assertTrue(all(row["identity_confirmation_source"] ==
                            "EXACT_SEC_TICKER_AND_ISSUER_NAME" for row in result["eligible"]))
        reasons = [row["reason"] for row in result["excluded"]]
        self.assertIn("SEC_TICKER_NOT_FOUND", reasons)
        self.assertIn("SEC_ISSUER_NAME_MISMATCH", reasons)
        mismatch = next(row for row in result["excluded"]
                        if row["reason"] == "SEC_ISSUER_NAME_MISMATCH")
        self.assertEqual(mismatch["name"], "Wrong Issuer")
        self.assertEqual(mismatch["sec_ticker_matches"], [
            {"ticker": "MSFT", "cik": 789019, "title": "Microsoft Corp."},
        ])
        missing = next(row for row in result["excluded"]
                       if row["reason"] == "SEC_TICKER_NOT_FOUND")
        self.assertEqual(missing["symbol"], "FAKE")
        self.assertEqual(missing["sec_ticker_matches"], [])
        self.assertFalse(result["paper_eligible"])

    def test_rejects_nonstocks_bad_currency_and_ambiguous_sec_tickers(self):
        sec = self.sec + [{"ticker": "AAPL", "cik": 999, "title": "Other Issuer"}]
        mkd = [identity(), identity(ID_2, symbol="ETF", asset_type="etf"),
               identity("00000000-0000-0000-0000-000000000003", symbol="GBP",
                        currency="GBP")]
        result = discover_sec_confirmed_universe(mkd, sec, as_of=AS_OF)
        self.assertEqual(result["eligible"], [])
        reasons = {row["reason"] for row in result["excluded"]}
        self.assertIn("SEC_TICKER_AMBIGUOUS", reasons)
        self.assertIn("UNSUPPORTED_ASSET_TYPE", reasons)
        self.assertIn("UNSUPPORTED_CURRENCY", reasons)

    def test_same_cik_with_conflicting_sec_ticker_names_is_still_ambiguous(self):
        sec = [{"ticker": "AAPL", "cik": 320193, "title": "Apple Inc."},
               {"ticker": "AAPL", "cik": 320193, "title": "A Different Issuer"}]
        result = discover_sec_confirmed_universe([identity()], sec, as_of=AS_OF)
        self.assertEqual(result["eligible"], [])
        self.assertEqual(result["excluded"][0]["reason"], "SEC_TICKER_AMBIGUOUS")

    def test_operator_confirmed_override_must_still_match_current_mkd_identity(self):
        current = identity(ID_2, symbol="AAPL", name="A different legal listing name")
        override = {"ticker": "AAPL", "instrument_id": ID_2, "symbol": "AAPL",
                    "mic": "XNAS", "currency": "USD", "valid_from": current["valid_from"],
                    "valid_to": None, "identity_confirmed": True}
        result = discover_sec_confirmed_universe([current], self.sec, as_of=AS_OF,
                                                 configured_overrides=[override])
        self.assertEqual(len(result["eligible"]), 1)
        self.assertEqual(result["eligible"][0]["identity_confirmation_source"],
                         "OPERATOR_CONFIRMED_CONFIG")
        stale = dict(override, mic="XNAS2")
        rejected = discover_sec_confirmed_universe([current], self.sec, as_of=AS_OF,
                                                   configured_overrides=[stale])
        self.assertEqual(rejected["eligible"], [])
        self.assertIn("CONFIGURED_IDENTITY_OVERRIDE_MISMATCH",
                      [row["reason"] for row in rejected["excluded"]])


class AutomaticDailyEntryPointTests(unittest.TestCase):
    def test_default_daily_job_discovers_universe_without_manual_manifest(self):
        from daily_pipeline import main
        import daily_pipeline
        import paper_orchestration

        output = io.StringIO()
        discovered = {"source": "MKD_ACTIVE_IDENTITIES_JOINED_TO_SEC_COMPANY_TICKERS",
                      "as_of": AS_OF.isoformat(), "total_mkd_identities": 2,
                      "confirmed_universe_count": 1, "excluded_count": 1,
                      "eligible": [{"ticker": "AAPL"}],
                      "excluded": [{"symbol": "UNKNOWN", "reason": "SEC_TICKER_NOT_FOUND"}],
                      "paper_eligible": False}
        scan = {"status": "OK", "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
                "instruments_analyzed": 1, "ranked_count": 1, "excluded_count": 0,
                "ranking": [{"ticker": "AAPL"}], "excluded": [], "paper": {}}
        with patch.dict(os.environ, {"SEC_USER_AGENT": "Hermes Digital Consulting test@example.com",
                                    "LYNCHGROWTH_UNIVERSE": "", "LYNCH_PAPER_DSN": ""}, clear=False), \
             patch.object(daily_pipeline, "fetch_mkd_universe",
                          return_value={"items": [{}, {}], "source": "MKD_READ_ONLY_UNIVERSE",
                                        "identity_only": True}), \
             patch.object(daily_pipeline, "fetch_sec_ticker_records",
                          return_value={"records": [], "source": "SEC_COMPANY_TICKERS",
                                        "fetched_at": AS_OF.isoformat(), "cached": True}), \
             patch.object(daily_pipeline, "discover_sec_confirmed_universe",
                          return_value=discovered) as discover, \
             patch.object(daily_pipeline, "run_daily_scan", return_value=scan) as run_scan, \
             patch.object(paper_orchestration, "run_paper_orchestration",
                          return_value={"status": "NO_SIGNAL", "real_orders": 0}), \
             redirect_stdout(output):
            self.assertEqual(main(["--output", "-"]), 0)
        discover.assert_called_once()
        run_scan.assert_called_once()
        result = json.loads(output.getvalue())
        self.assertEqual(result["instruments_analyzed"], 2)
        self.assertEqual(result["research_rows_scanned"], 1)
        self.assertEqual(result["excluded_count"], 1)
        self.assertEqual(result["universe_discovery"]["source"],
                         "MKD_ACTIVE_IDENTITIES_JOINED_TO_SEC_COMPANY_TICKERS")
        self.assertEqual(result["excluded"][0]["reason"], "SEC_TICKER_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
