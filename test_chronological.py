"""Frozen examples for the pure in-memory engine. No ledger/network access."""
from chronological import backtest
from unittest import TestCase


def sessions(prices, *, symbol="TEST", accession="fixture"):
    for day, close in zip(range(1, 5), prices):
        d = f"2026-12-{day:02d}"
        yield dict(day=d, close_at=d+"T21:00:00Z", cutoff=d+"T23:00:00Z", rows=[dict(
            day=d, instrument_id=symbol, symbol=symbol, mic="XNYS", cik=1, currency="USD",
            eps=10, eps_growth_pct=30, close=close, category="FAST_GROWER",
            metrics=dict(revenue_growth_pct=3, stable_eps_years=8), accession=accession,
            accepted_at="2026-11-30T00:00:00Z", facts_observed_at="2026-11-30T10:00:00Z",
            observed_at=d+"T22:00:00Z", membership_verified=True,
            membership_observed_at="2026-11-30T12:00:00Z", actions_reconciled=True,
            fx=dict(provider="ecb", day=d, observed_at=d+"T15:00:00Z", eur_per_usd=.90))])


class ChronologyTests(TestCase):
    def test_fractional_crossing_still_needs_next_session(self):
        rows = list(sessions([310, 150, 140, 180]))
        integer = backtest(rows)
        self.assertEqual(integer["trades"], [])
        study = backtest(rows, fractional=True)
        self.assertEqual(study["trades"][0]["session"], "2026-12-03")
        self.assertEqual(study["counts"]["confirmed_peg"], 1)
        self.assertGreater(float(study["fees_eur"]), 0)
        self.assertGreater(float(study["slippage_eur"]), 0)
        self.assertLess(float(study["trades"][0]["amount_eur"]), 100)
        self.assertFalse(study["paper_eligible"])

    def test_changed_filing_missing_session_and_low_score(self):
        for prices in ([310, 300, 290], [310, 150, 151]):
            rows = list(sessions(prices))
            self.assertEqual(backtest(rows, fractional=True)["trades"], [])
            rows[1]["rows"][0]["accession"] = "restated"
            self.assertEqual(backtest(rows, fractional=True)["trades"], [])
            rows[1]["rows"].clear()
            self.assertEqual(backtest(rows, fractional=True)["trades"], [])

    def test_lookahead_and_fx(self):
        rows = list(sessions([310, 150, 140]))
        rows[2]["rows"][0]["fx"]["observed_at"] = "2026-12-04T12:00:00Z"
        with self.assertRaisesRegex(ValueError, "timely ECB"):
            backtest(rows, fractional=True)
        rows[1]["rows"][0]["observed_at"] = "2026-12-04T12:00:00Z"
        self.assertEqual(backtest(rows, fractional=True)["trades"], [])
        rows[1]["rows"][0]["accepted_at"] = "2026-12-04T12:00:00Z"
        with self.assertRaisesRegex(ValueError, "SEC filing"):
            backtest(rows, local=False)

    def test_corporate_actions_and_ambiguous_entries(self):
        rows = list(sessions([310, 150, 140]))
        rows[2]["rows"][0]["actions_reconciled"] = False
        with self.assertRaisesRegex(ValueError, "corporate actions"):
            backtest(rows, fractional=True)
        for day in rows:
            day["rows"].append(dict(day["rows"][0], instrument_id="B", symbol="B", cik=2))
        result = backtest(rows, fractional=True)
        self.assertEqual(result["counts"]["ambiguous_entries"], 2)
        self.assertEqual(result["trades"], [])

    def test_unavailable_membership_never_reports_flat_performance(self):
        rows = list(sessions([310, 150, 140]))
        for day in rows:
            day["rows"][0]["membership_verified"] = False
        result = backtest(rows)
        self.assertEqual(result["status"], "NO_OBSERVATIONS")
        self.assertIsNone(result["net_return"])
        rows[1]["rows"][0]["day"] = "2026-12-01"
        with self.assertRaisesRegex(ValueError, "quote date"):
            backtest(rows)

    def test_stop_sells_only_at_next_close(self):
        rows = list(sessions([310, 150, 140, 121]))
        rows.append(dict(day="2026-12-07", close_at="2026-12-07T21:00:00Z",
                         cutoff="2026-12-07T23:00:00Z", rows=[dict(rows[-1]["rows"][0],
                         day="2026-12-07", observed_at="2026-12-07T22:00:00Z", close=120)]))
        result = backtest(rows, fractional=True)
        self.assertEqual([x["side"] for x in result["trades"]], ["BUY","SELL"])
        self.assertLess(result["net_return"], 0)
        self.assertEqual(result["positions"], 0)
        self.assertEqual(result["win_rate"], 0)

    def test_digest_bound_panel(self):
        import hashlib
        import json
        import tempfile
        from chronological import run_file
        payload = b"".join(json.dumps(s).encode() + b"\n" for s in sessions([310, 150, 140]))
        with tempfile.NamedTemporaryFile() as f:
            f.write(payload)
            f.flush()
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                run_file(f.name, "0"*64)
            result = run_file(f.name, hashlib.sha256(payload).hexdigest())
            self.assertEqual(result["sessions"], 3)
