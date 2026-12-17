"""Review coverage is an isolated research path even when every proof agrees."""
import json
from datetime import date
from pathlib import Path
import tempfile
import unittest

from issuer_coverage import build_coverage, read_snapshot, write_snapshot
from test_issuer_proof import AS_OF, record


def one_session(*args, **kwargs):
    return [date(2026, 12, 9)]


def evidence():
    snapshot = record()
    market = snapshot["market"]
    capture_at = "2026-12-10T14:00:00Z"
    available = "2026-12-10T09:00:00Z"
    report = dict(as_of=AS_OF, status="OK", source_policy="SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
                  ranking=[], excluded=[market], universe_discovery=dict(sec_mapping_fetched_at=AS_OF))
    bar = dict(date="2026-12-09", close=60, provider="yahoo", currency="USD", revision=1,
               quality_status="staged_unverified", published_at="2026-12-09T21:00:00Z",
               first_available_at=available, observed_at=available, ingested_at=AS_OF)
    history = dict(instrument_id=market["instrument_id"], as_of=capture_at,
                   paper_eligible=False, point_in_time_verified=False,
                   instrument_identity=dict(market), items=[bar])
    capture = dict(as_of=capture_at, rows={market["instrument_id"]:dict(current=dict(market), history=history)})
    return dict(archive=dict(as_of=AS_OF, rows=[snapshot]), report=report, capture=capture)


class CoverageTests(unittest.TestCase):
    def test_receipt_cutoff_does_not_promote_a_late_observation(self):
        data = evidence()
        data["archive"]["rows"][0]["profile"]["observed"] = "2026-12-10T14:00:01Z"
        result = build_coverage(**data, calendar=one_session)
        self.assertEqual(result["peg_count"], 0)
        self.assertEqual(result["blockers"], {"FUNDAMENTALS_RECEIVED_LATER": 1})
        self.assertNotIn("ranking", result)
        self.assertFalse(result["paper_eligible"])

    def test_signed_inputs_must_match_complete_exclusions_and_scan(self):
        data = evidence()
        data["report"]["excluded"] *= 2
        with self.assertRaisesRegex(ValueError, "complete original"):
            build_coverage(**data, calendar=one_session)
        data = evidence()
        data["report"]["as_of"] = "2026-12-09T09:00:00Z"
        with self.assertRaisesRegex(ValueError, "future cutoff"):
            build_coverage(**data, calendar=one_session)

    def test_incomplete_sessions_mismatched_names_and_revised_prices(self):
        for target, key, value, reason in [
            ("current", "name", "Another issuer", "IDENTITY_CHANGED"),
            ("current", "valid_from", "2026-12-01T09:00:00Z", "IDENTITY_CHANGED"),
            ("history", "items", [], "SESSION_GAP_OR_STALE_PRICE"),
            ("history", "paper_eligible", True, "OBSERVATION_SCOPE_CHANGED"),
            ("bar", "close", 61, "PRICE_BASIS_OR_PERIOD_CHANGED"),
            ("bar", "ingested_at", "2026-12-11T00:00:00Z", "BAR_PROVENANCE_INVALID"),
        ]:
            with self.subTest(key=key):
                data = evidence()
                item = next(iter(data["capture"]["rows"].values()))
                if target == "bar":
                    item["history"]["items"][0][key] = value
                else:
                    item[target][key] = value
                result = build_coverage(**data, calendar=one_session)
                self.assertEqual(result["blockers"], {reason:1})
                self.assertFalse(result["observations"])

    def test_private_digests_and_issuer_identifiers_do_not_reach_api(self):
        result = build_coverage(**evidence(), calendar=one_session)
        self.assertEqual((result["peg_count"], result["scored_count"]), (1,1))
        result["sources"] = {"private": "do-not-export"}
        with tempfile.TemporaryDirectory() as d:
            location = Path(d)
            self.assertEqual(read_snapshot(d)["status"], "UNAVAILABLE")
            write_snapshot(location, result)
            summary = read_snapshot(d)
            self.assertEqual(summary["observations"][0]["peg"], .8)
            for key in ["do-not-export", "instrument_id", "cik", "accession", "ranking"]:
                self.assertNotIn(key, json.dumps(summary))
            self.assertEqual([p.name for p in location.iterdir()], ["issuer-coverage.json"])
            target = location / "issuer-coverage.json"
            target.write_bytes(target.read_bytes() + b" ")
            self.assertEqual(read_snapshot(d)["status"], "INVALID")

    def test_collection_only_requests_corroborated_unchanged_instruments(self):
        from issuer_coverage import collect
        data = evidence()
        archive, report = data["archive"], data["report"]
        market = archive["rows"][0]["market"]
        current = dict(market)
        def universe(now):
            return dict(as_of=now.isoformat(), items=[current], identity_only=True,
                        paper_eligible=False)
        calls = []
        def fetch(key, **params):
            calls.append((key, params["mic"]))
            return {}
        for name in ("Current Name", market["name"]):
            current["name"] = name
            collect(archive, report, universe_reader=universe, market_reader=fetch,
                    pause=lambda _: None)
        self.assertEqual(calls, [(market["instrument_id"], "XNAS")])
        archive["rows"][0]["listing"]["ETF"] = "Y"
        self.assertFalse(collect(archive, report, universe_reader=universe,
                                 market_reader=fetch, pause=lambda _: None)["rows"])

    def test_snapshot_rejects_late_evidence_and_out_of_order_publications(self):
        result = build_coverage(**evidence(), calendar=one_session)
        with tempfile.TemporaryDirectory() as d:
            digest = write_snapshot(d, result)
            self.assertEqual(write_snapshot(d, result), digest)
            for when in (result["as_of"], "2026-12-10T13:59:59Z"):
                with self.assertRaisesRegex(ValueError, "conflicting"):
                    write_snapshot(d, dict(result, sources={"different":True}, as_of=when))
            result["observations"][0]["facts_observed_at"] = "2026-12-10T15:00:00Z"
            with self.assertRaisesRegex(ValueError, "invalid coverage observation"):
                write_snapshot(d, dict(result, as_of="2026-12-10T14:00:01Z"))
            self.assertEqual(read_snapshot(d)["as_of"], result["as_of"])

    def test_scan_overlap_is_excluded_before_coverage(self):
        data = evidence()
        data["report"]["ranking"].append(dict(
            instrument_id="different", cik=data["archive"]["rows"][0]["submissions"]["cik"]))
        report = build_coverage(**data, calendar=one_session)
        self.assertEqual(report["blockers"], {"ALREADY_PRESENT": 1})
        self.assertFalse(report["observations"])

    def test_missing_data_and_failed_policy_have_distinct_reasons(self):
        data = evidence()
        profile = data["archive"]["rows"][0]["profile"]
        profile["stability"] = None
        row = build_coverage(**data, calendar=one_session)["observations"][0]
        self.assertIn("stable_eps_years", row["missing_metrics"])
        self.assertFalse(row["failed_rules"])
        profile["stability"] = 2
        row = build_coverage(**data, calendar=one_session)["observations"][0]
        self.assertIn("STABLE_YEARS_BELOW_4", row["failed_rules"])
        self.assertFalse(row["missing_metrics"])
        del profile["eps_acc"]
        profile["profile_state"] = "INSUFFICIENT_FOUR_YEAR_HISTORY"
        report = build_coverage(**data, calendar=one_session)
        self.assertEqual(report["blockers"], {"INSUFFICIENT_FOUR_YEAR_HISTORY": 1})

    def test_invalid_export_fields_and_corrupted_files_fail_closed(self):
        result = build_coverage(**evidence(), calendar=one_session)
        with tempfile.TemporaryDirectory() as d:
            result["observations"][0]["category"] = {"private": "do-not-export"}
            with self.assertRaises((ValueError, TypeError)):
                write_snapshot(d, result)
            self.assertEqual(read_snapshot(d)["status"], "UNAVAILABLE")
            target = Path(d) / "issuer-coverage.json"
            target.symlink_to(Path(d) / "private")
            self.assertEqual(read_snapshot(d)["status"], "INVALID")
            with self.assertRaisesRegex(ValueError, "invalid existing"):
                write_snapshot(d, result)


class PrivateMatrix(unittest.TestCase):
    def test_partition_does_not_change_publication(self):
        for late in (True, False):
            data = evidence()
            sample = data["archive"]["rows"][0]
            if late:
                sample["profile"]["observed"] = "2026-12-10T14:00:01Z"
            rows = {}
            public = build_coverage(**data, calendar=one_session, private_rows=rows)
            self.assertEqual(public, build_coverage(**data, calendar=one_session))
            row = rows[sample["market"]["instrument_id"]]
            self.assertFalse(row["paper_eligible"])
            if late:
                self.assertEqual(row["blocker"], "FUNDAMENTALS_RECEIVED_LATER")
            else:
                self.assertEqual(row["peg"], public["observations"][0]["peg"])

    def test_matrix_requires_intact_coverage(self):
        from issuer_matrix import reconstruct
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "issuer-coverage.json").write_bytes(b"bad\n{}")
            with self.assertRaisesRegex(ValueError, "coverage digest"):
                reconstruct(root)
