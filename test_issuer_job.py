"""No database access and no network calls in the research worker."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch

from issuer_coverage import build_coverage, read_snapshot, write_snapshot
from issuer_job import Blocked, after_close, publish, read_attempt, stage
from test_issuer_coverage import evidence, one_session


def encode(data):
    return json.dumps(data).encode()


class ScheduledReviewTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inbox = self.root / "issuer-inbox"
        self.inbox.mkdir(mode=0o700)
        self.enabled = self.inbox / "enabled"
        self.enabled.write_text("RESEARCH_ONLY\n")
        self.data = evidence()
        self.archive = self.data["archive"]
        self.capture = self.data["capture"]
        self.report = self.data["report"]
        self.row = self.archive["rows"][0]
        self.prior = build_coverage(**self.data, calendar=one_session)
        self.digest = write_snapshot(self.root, self.prior)
        self.target = self.root / "issuer-coverage.json"
        self.old = self.target.read_bytes()
        self.scan = datetime(2026, 12, 10, 14, 25, tzinfo=timezone.utc)
        self.closed = self.scan + timedelta(seconds=30)
        self.setup_close()

    def setup_close(self):
        scan = self.scan.isoformat()
        self.report.update(as_of=scan, paper_execution={"status": "NO_SIGNAL"})
        self.report["universe_discovery"].update(as_of=scan, mkd_identity_only=True,
                                                 paper_eligible=False, sec_mapping_fetched_at=scan,
                                                 sec_mapping_receipt_verified=True,
                                                 sec_mapping_source="SEC_COMPANY_TICKERS",
                                                 mkd_source="MKD_READ_ONLY_UNIVERSE")
        self.forward = dict(at=self.closed.isoformat(), real_orders=0,
                            valuation={"valuation_date": self.closed.date().isoformat()})
        (self.root / "latest.json").write_bytes(encode(self.report))
        (self.root / "forward.json").write_bytes(encode(self.forward))

    def prepare(self, received=None):
        opts = {}
        for name in ("archive", "capture"):
            raw = encode(self.data[name])
            opts[name] = self.root / (name + ".json")
            opts[name].write_bytes(raw)
            opts[name + "_sha256"] = sha256(raw).hexdigest()
        with patch("issuer_job.datetime") as clock:
            clock.now.return_value = received or self.scan - timedelta(minutes=5)
            stage(self.root, **opts)

    def publish(self, calendar=one_session):
        return publish(self.root, now=self.closed + timedelta(seconds=1), calendar=calendar)

    def test_receipt_and_source_dates_are_preserved(self):
        self.prepare()
        self.assertEqual(self.publish(), "PUBLISHED")
        before = self.root / ("issuer-coverage-" + self.digest + ".json")
        self.assertEqual(before.read_bytes(), self.old)
        summary = read_snapshot(self.root)
        self.assertEqual(summary["scan_at"], self.scan.isoformat())
        self.assertEqual(summary["as_of"], self.closed.isoformat())
        self.assertEqual(summary["observations"], self.prior["observations"])
        self.assertFalse(summary["paper_eligible"])
        self.assertNotIn("ranking", summary)
        self.assertEqual(self.publish(), "PUBLISHED")
        self.assertEqual((self.root / "latest.json").read_bytes(), encode(self.report))
        self.assertEqual((self.root / "forward.json").read_bytes(), encode(self.forward))

    def test_unavailable_late_or_corrupt_input_preserves_prior(self):
        with self.assertRaisesRegex(Blocked, "NO_PACKAGE"):
            self.publish()
        self.prepare(self.scan + timedelta(seconds=1))
        with self.assertRaisesRegex(Blocked, "STALE_PACKAGE"):
            self.publish()
        self.prepare()
        key = json.loads((self.inbox / "ready.json").read_text())["capture"]
        (self.inbox / (key + ".json")).write_bytes(b"{}")
        with self.assertRaisesRegex(Blocked, "INVALID_PACKAGE"):
            self.publish()
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_previous_day_identity_or_accounting_review_is_rejected(self):
        for row, key in ((self.row, "listing_observed_at"),
                         (self.row, "constituent_observed_at"),
                         (self.row["submissions"], "observed_at"),
                         (self.row["profile"], "observed")):
            saved = row[key]
            row[key] = "2026-12-09T22:00:00Z"
            self.prepare()
            with self.assertRaisesRegex(Blocked, "STALE_PROOF"):
                self.publish()
            row[key] = saved
            self.assertEqual(self.target.read_bytes(), self.old)

    def test_failed_or_reused_close_cannot_publish(self):
        self.prepare()
        for change in (dict(at=(self.scan-timedelta(days=1)).isoformat()), dict(real_orders=1)):
            (self.root / "forward.json").write_bytes(encode(dict(self.forward, **change)))
            with self.assertRaisesRegex(Blocked, "UNVERIFIED_CLOSE"):
                self.publish()
            self.assertEqual(self.target.read_bytes(), self.old)

    def test_missing_market_or_changed_report_cannot_publish(self):
        self.prepare()
        def changed(*args, **kwargs):
            (self.root / "latest.json").write_bytes(b"{}")
            return one_session()
        with self.assertRaisesRegex(Blocked, "SOURCE_CHANGED"):
            self.publish(changed)
        self.setup_close()
        self.capture["rows"].clear()
        self.prepare()
        with self.assertRaisesRegex(Blocked, "INCOMPLETE_MARKET"):
            self.publish()
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_subprocess_is_bounded_and_never_receives_the_ledger(self):
        with patch("issuer_job.subprocess.run", side_effect=subprocess.TimeoutExpired("review", 20)) as run:
            after_close(self.root)
            self.assertEqual(run.call_args.kwargs["timeout"], 20)
            self.assertTrue(run.call_args.kwargs["close_fds"])
            self.assertEqual(set(run.call_args.kwargs["env"]), {"LC_ALL", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"})
            self.assertEqual(read_attempt(self.root)["status"], "TIMEOUT")
        self.assertEqual(self.target.read_bytes(), self.old)
        self.enabled.unlink()
        with patch("issuer_job.subprocess.run") as run:
            after_close(self.root)
            run.assert_not_called()
        self.assertEqual(read_attempt(self.root), {"status": "DISABLED"})

    def test_actual_subprocess_reports_missing_package(self):
        self.closed = datetime.now(timezone.utc)
        self.scan = self.closed
        self.setup_close()
        self.assertEqual(read_attempt(self.root)["status"], "WAITING")
        after_close(self.root)
        event = read_attempt(self.root)
        self.assertEqual(event["status"], "NO_PACKAGE")
        self.assertEqual(set(event), {"status", "attempted_at"})
        self.assertEqual(self.target.read_bytes(), self.old)
        (self.root / "issuer-attempt.json").write_bytes(b"{}")
        self.assertEqual(read_attempt(self.root)["status"], "INVALID")

    def test_post_commit_hook_skips_repeats_and_isolates_failure(self):
        from forward_close import _review_after_commit
        with patch("issuer_job.after_close", side_effect=RuntimeError("test")) as job, patch("sys.stderr"):
            _review_after_commit(self.root, "already closed")
            job.assert_not_called()
            _review_after_commit(self.root, {"valuation_date": "2026-12-10"})
            job.assert_called_once_with(self.root)
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_isolated_publication_uses_calendar_without_an_external_service(self):
        from market_calendar import expected_sessions
        now = datetime.now(timezone.utc)
        stamp = now.isoformat()
        sessions = expected_sessions("XNAS", now.date() - timedelta(days=14), now.date(), as_of=now)
        day = sessions[-1].isoformat()
        # Entirely synthetic proof and calendar window, outside any production scan.
        self.archive["as_of"] = self.capture["as_of"] = stamp
        self.row["listing_observed_at"] = self.row["constituent_observed_at"] = stamp
        self.row["submissions"]["observed_at"] = stamp
        self.row["quote"].update(day=day, observed_at=stamp)
        prior = (sessions[0] - timedelta(days=1)).isoformat()
        self.row["profile"].update(from_check=prior, observed=stamp,
                                   latest_acceptance=prior + "T08:00:00Z")
        item = next(iter(self.capture["rows"].values()))
        history = item["history"]
        for identity in (item["current"], history["instrument_identity"], self.row["market"]):
            identity["valid_from"] = prior + "T00:00:00Z"
        history["as_of"] = stamp
        history["items"] = [dict(history["items"][0], date=session.isoformat(),
                                 published_at=stamp, observed_at=stamp,
                                 first_available_at=stamp, ingested_at=stamp) for session in sessions]
        self.prepare(now)
        self.scan = self.closed = datetime.now(timezone.utc)
        self.setup_close()
        after_close(self.root)
        self.assertEqual(read_attempt(self.root)["status"], "PUBLISHED")
        summary = read_snapshot(self.root)
        self.assertEqual(summary["market_day"], day)
        self.assertEqual(summary["peg_count"], 1)
        self.assertFalse(summary["paper_eligible"])

    def test_unverified_or_old_ticker_map_prevents_publication(self):
        self.prepare()
        for change in (dict(sec_mapping_receipt_verified=False),
                       dict(sec_mapping_fetched_at="2026-12-09T15:00:00Z")):
            self.setup_close()
            self.report["universe_discovery"].update(change)
            (self.root / "latest.json").write_bytes(encode(self.report))
            with self.assertRaisesRegex(Blocked, "UNVERIFIED_CLOSE"):
                self.publish()
            self.assertEqual(self.target.read_bytes(), self.old)

    def test_verified_sec_timestamp_survives_cache_hits_until_conflict(self):
        import io
        from mkd_sec_universe import fetch_sec_ticker_records
        from sec_download import resolve_cik
        contact = "Test Research test@example.com"
        raw = encode([dict(cik_str=123, ticker="ABC", title="Example")])
        def offline(*args, **kwargs):
            self.fail("cache hit must never refetch")
        first = fetch_sec_ticker_records(contact, self.root,
                                         opener=lambda *a, **k: io.BytesIO(raw))
        self.assertIsNotNone(first["fetched_at"])
        cached = resolve_cik("ABC", contact, self.root, opener=offline)
        self.assertTrue(cached["mapping_cached"])
        self.assertEqual(cached["mapping_fetched_at"], first["fetched_at"])
        receipt = self.root / "company_tickers.receipt.json"
        event = json.loads(receipt.read_text())
        for change in ({"sha256": "a"*64}, {"received_at": "2099-12-09T15:00:00Z"}):
            receipt.write_bytes(encode(dict(event, **change)))
            hit = fetch_sec_ticker_records(contact, self.root, opener=offline)
            self.assertTrue(hit["cached"])
            self.assertIsNone(hit["fetched_at"])
        receipt.unlink()
        self.assertIsNone(resolve_cik("ABC", contact, self.root, opener=offline)["mapping_fetched_at"])

    def test_runner_waits_for_connection_exit_and_skips_failed_close(self):
        import forward_close
        from contextlib import contextmanager
        import os
        events = []
        @contextmanager
        def connection(*args, **kwargs):
            events.append("open")
            try:
                yield object()
            finally:
                events.append("closed")
        with patch.dict(os.environ, {"LYNCH_PAPER_DSN": "dummy",
                                     "LYNCHGROWTH_REPORT_DIR": str(self.root)}, clear=True), \
                patch("forward_close.psycopg.connect", connection), \
                patch("forward_close.close", side_effect=[{}, ValueError("aborted")]), \
                patch("issuer_job.after_close", side_effect=lambda d: events.append("review")):
            forward_close.main()
            with self.assertRaisesRegex(ValueError, "aborted"):
                forward_close.main()
        self.assertEqual(events, ["open", "closed", "review", "open", "closed"])

    def test_history_conflict_does_not_replace_valid_review(self):
        self.prepare()
        target = self.root / ("issuer-coverage-" + self.digest + ".json")
        target.write_bytes(b"corrupt")
        with self.assertRaisesRegex(Blocked, "PUBLICATION_FAILED"):
            self.publish()
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_busy_runner_prevents_duplicate_publication(self):
        import fcntl
        import os
        handle = os.open(self.inbox, os.O_DIRECTORY | os.O_RDONLY)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            after_close(self.root)
        finally:
            os.close(handle)
        self.assertEqual(read_attempt(self.root), {"status": "WAITING"})
        self.assertEqual(self.target.read_bytes(), self.old)
