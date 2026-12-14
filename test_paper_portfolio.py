import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

from paper_portfolio import (
    PostgresPaperLedger, qualify_evidence, size_long_position, simulate_long_cycle,
)
from lynch_strategy import rank_candidate


def evidence(day="2026-12-01", currency="EUR", market_price=10):
    return {
        "provider": "Yahoo Finance",
        "source": "MKD_OBSERVED",
        "market_price": market_price,
        "expected_sessions_after_market": [],
        "quality_status": "staged_unverified",
        "market_date": day,
        "published_at": f"{day}T21:00:00Z",
        "observed_at": f"{day}T21:01:00Z",
        "fundamentals_filed_at": "2026-11-30",
        "currency": currency,
        "eur_per_unit": 1 if currency == "EUR" else "0.92",
        "warning": "Unverified observation; research simulation only.",
    }


class PaperPortfolioUnitTests(unittest.TestCase):
    def test_only_staged_fresh_and_published_evidence_is_eligible_for_simulation(self):
        qualify_evidence(evidence(), signal_at="2026-12-01T20:00:00Z",
                         execution_at="2026-12-01T21:05:00Z")
        bad = evidence()
        bad["quality_status"] = "legacy_unverified"
        with self.assertRaisesRegex(ValueError, "staged_unverified"):
            qualify_evidence(bad, signal_at="2026-12-01T20:00:00Z",
                             execution_at="2026-12-02T09:00:00Z")
        bad = evidence()
        bad["fundamentals_filed_at"] = "2026-12-01"
        with self.assertRaisesRegex(ValueError, "before the signal date"):
            qualify_evidence(bad, signal_at="2026-12-01T20:00:00Z",
                             execution_at="2026-12-01T21:05:00Z")

    def test_execution_must_be_after_signal_and_market_not_future_or_stale(self):
        with self.assertRaisesRegex(ValueError, "after the signal"):
            qualify_evidence(evidence(), signal_at="2026-12-02T10:00:00Z",
                             execution_at="2026-12-02T10:00:00Z")
        future = evidence("2026-12-03")
        with self.assertRaisesRegex(ValueError, "future or inconsistent"):
            qualify_evidence(future, signal_at="2026-12-02T10:00:00Z",
                             execution_at="2026-12-02T11:00:00Z")
        stale = evidence("2026-12-01")
        stale["expected_sessions_after_market"] = ["2026-12-02"]
        with self.assertRaisesRegex(ValueError, "stale by the instrument calendar"):
            qualify_evidence(stale, signal_at="2026-12-01T20:00:00Z",
                             execution_at="2026-12-02T21:05:00Z")

    def test_long_size_is_integer_and_capped_by_cash_exposure_and_risk(self):
        quantity = size_long_position(cash_eur=500, equity_eur=500, price=20,
                                      eur_per_unit=1, stop_price=18)
        self.assertIs(type(quantity), int)
        self.assertGreater(quantity, 0)
        self.assertLessEqual(quantity * Decimal("20.02"), Decimal("100.00"))
        self.assertEqual(size_long_position(cash_eur=500, equity_eur=500, price=20,
                                            eur_per_unit=1, stop_price=18,
                                            open_positions=5), 0)

    def test_integer_size_covers_round_trip_cost(self):
        # Five shares lose EUR 10 at the reference stop before costs.
        quantity = size_long_position(cash_eur=500, equity_eur=500, price=15,
                                      eur_per_unit=1, stop_price="13.02")
        self.assertEqual(quantity, 4)

    def test_cycle_fills_only_on_first_later_bar_and_exits_next_bar(self):
        result = simulate_long_cycle(
            signal_at="2026-12-01T21:00:00Z",
            bars=[
                {"date": "2026-12-01", "close": 10},
                {"date": "2026-12-02", "close": 9.5},
                {"date": "2026-12-03", "close": 8.5},
                {"date": "2026-12-04", "close": 8.0},
            ],
            stop_price=9,
        )
        self.assertEqual(result["status"], "CLOSED")
        self.assertEqual(result["entry_date"], "2026-12-02")
        self.assertEqual(result["exit_date"], "2026-12-04")
        self.assertEqual(result["exit_reason"], "STOP")


@unittest.skipUnless(os.getenv("LYNCH_PAPER_TEST_DSN"), "isolated PostgreSQL DSN not configured")
class LynchPostgresPaperPortfolioTests(unittest.TestCase):
    def test_read_status_is_read_only_and_returns_only_persisted_values(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        connection = psycopg.connect(os.environ["LYNCH_PAPER_TEST_DSN"])
        self.addCleanup(connection.close)
        ledger = PostgresPaperLedger(connection)
        ledger.initialize()
        account = "status-" + str(uuid4())
        ledger.ensure_account(account)
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM lg_paper_trade WHERE account_id=%s", (account,))
            trades_before = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM lg_paper_valuation WHERE account_id=%s", (account,))
            valuations_before = cur.fetchone()[0]
        connection.commit()

        result = ledger.read_status(account)

        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM lg_paper_trade WHERE account_id=%s", (account,))
            self.assertEqual(cur.fetchone()[0], trades_before)
            cur.execute("SELECT count(*) FROM lg_paper_valuation WHERE account_id=%s", (account,))
            self.assertEqual(cur.fetchone()[0], valuations_before)
            cur.execute("SELECT cash FROM lg_paper_account WHERE account_id=%s", (account,))
            self.assertEqual(str(cur.fetchone()[0]), "500.00000000")
        self.assertEqual(result["status"], "AVAILABLE")
        self.assertEqual(result["cash_eur"], "500.00000000")
        self.assertEqual(result["positions"], [])
        self.assertFalse(result["paper_enabled"])
        self.assertFalse(result["paper_eligible"])

    def test_frozen_strategy_fixture_drives_isolated_buy_mark_sell_cycle(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        connection = psycopg.connect(os.environ["LYNCH_PAPER_TEST_DSN"])
        self.addCleanup(connection.close)
        ledger = PostgresPaperLedger(connection)
        ledger.initialize()
        account = "test-" + str(uuid4())
        instrument = uuid4()
        self.assertEqual(ledger.ensure_account(account)["cash_eur"], "500.00000000")
        self.assertEqual(ledger.ensure_account(account)["cash_eur"], "500.00000000")

        # Frozen, synthetic fixture shaped like strategy inputs. It exists only
        # in this isolated test and is never read by the daily scanner/runtime.
        signal_at = "2026-12-01T20:00:00Z"
        ranked = rank_candidate({
            "category": "fast_grower", "as_of": "2026-12-01",
            "metrics": {"eps_growth_pct": 25, "revenue_growth_pct": 20,
                        "stable_eps_years": 8, "peg": 0.1},
            "evidence": {"quality_status": "staged_unverified",
                         "market_source": "MKD_OBSERVED", "market_date": "2026-12-01",
                         "market_published_at": "2026-12-01T21:00:00Z",
                         "market_observed_at": "2026-12-01T21:01:00Z",
                         "expected_sessions_after_market": [],
                         "fundamentals_filed_at": "2026-11-30", "currency": "EUR"},
        })
        self.assertEqual(ranked["status"], "RESEARCH_RANKED")
        self.assertTrue(ranked["simulation_candidate"])
        strategy = {key: ranked[key] for key in
                    ("status", "simulation_candidate", "category", "score")}
        cycle = simulate_long_cycle(
            signal_at=signal_at,
            bars=[{"date": "2026-12-01", "close": 10},
                  {"date": "2026-12-02", "close": 10},
                  {"date": "2026-12-03", "close": 8.5},
                  {"date": "2026-12-04", "close": 8}],
            stop_price=9,
        )
        self.assertEqual((cycle["status"], cycle["entry_date"], cycle["exit_date"]),
                         ("CLOSED", "2026-12-02", "2026-12-04"))
        self.assertEqual(cycle["exit_reason"], "STOP")
        buy_evidence = evidence("2026-12-02", market_price=10)
        with self.assertRaisesRegex(ValueError, "Lynch category simulation signal"):
            ledger.apply_fill(
                account_id=account, instrument_id=instrument, side="BUY", quantity=Decimal("5.123456"),
                price="10", currency="EUR", idempotency_key=account + ":NO-SIGNAL",
                signal_at=signal_at, executed_at="2026-12-02T21:05:00Z",
                stop_price="9", evidence=buy_evidence,
            )
        buy = ledger.apply_fill(
            account_id=account, instrument_id=instrument, side="BUY", quantity=Decimal("5.123456"),
            price="10", currency="EUR", idempotency_key=account + ":BUY",
            signal_at=signal_at, executed_at="2026-12-02T21:05:00Z",
            stop_price="9", evidence=buy_evidence, strategy_evidence=strategy,
        )
        self.assertEqual(buy["status"], "RECORDED")
        duplicate = ledger.apply_fill(
            account_id=account, instrument_id=instrument, side="BUY", quantity=Decimal("5.123456"),
            price="10", currency="EUR", idempotency_key=account + ":BUY",
            signal_at=signal_at, executed_at="2026-12-02T21:05:00Z",
            stop_price="9", evidence=buy_evidence, strategy_evidence=strategy,
        )
        self.assertEqual(duplicate["status"], "DUPLICATE")
        mark = {
            "instrument_id": str(instrument), "currency": "EUR", "price": "8.5",
            "evidence": evidence("2026-12-03", market_price=8.5),
        }
        first_mark = ledger.mark_to_market(
            account_id=account, valuation_date="2026-12-03",
            valuation_at="2026-12-03T21:05:00Z", marks=[mark],
        )
        second_mark = ledger.mark_to_market(
            account_id=account, valuation_date="2026-12-03",
            valuation_at="2026-12-03T21:05:00Z", marks=[mark],
        )
        self.assertEqual(first_mark, second_mark)
        sell_args = dict(
            account_id=account, instrument_id=instrument, side="SELL", quantity=Decimal("5.123456"),
            price="8", currency="EUR", idempotency_key=account + ":SELL",
            signal_at="2026-12-03T20:00:00Z", executed_at="2026-12-04T21:05:00Z",
            stop_price=None, evidence=evidence("2026-12-04", market_price=8),
            exit_reason=cycle["exit_reason"],
        )
        with self.assertRaisesRegex(ValueError, "currency or time"):
            wrong = dict(evidence("2026-12-04", "USD", 8), fx_source="ECB",
                         fx_date="2026-12-04", fx_observed_at="2026-12-04T20:00:00Z")
            ledger.apply_fill(**dict(sell_args, evidence=wrong, currency="USD"))
        part = dict(sell_args, quantity=Decimal("0.123456"), idempotency_key=account+":PART")
        self.assertEqual(ledger.apply_fill(**part)["status"], "RECORDED")
        self.assertEqual(ledger.apply_fill(**part)["status"], "DUPLICATE")
        self.assertEqual(Decimal(ledger.read_status(account)["positions"][0]["quantity"]), 5)
        sell_args["quantity"] = Decimal("5")
        self.assertEqual(ledger.apply_fill(**sell_args)["status"], "RECORDED")
        self.assertEqual(ledger.apply_fill(**sell_args)["status"], "DUPLICATE")
        with connection.cursor() as cur:
            cur.execute("SELECT cash FROM lg_paper_account WHERE account_id=%s", (account,))
            cash = Decimal(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM lg_paper_trade WHERE account_id=%s", (account,))
            trades = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM lg_paper_position WHERE account_id=%s", (account,))
            positions = cur.fetchone()[0]
        self.assertEqual(trades, 3)
        self.assertEqual(positions, 0)
        self.assertLess(cash, Decimal("500"))

    def test_concurrent_duplicate_buy_has_one_persistent_fill(self):
        import psycopg
        dsn = os.environ["LYNCH_PAPER_TEST_DSN"]
        account = "race-" + str(uuid4())
        instrument = uuid4()
        with psycopg.connect(dsn) as setup:
            ledger = PostgresPaperLedger(setup)
            ledger.initialize()
            ledger.ensure_account(account)

        def call_fill():
            with psycopg.connect(dsn) as conn:
                return PostgresPaperLedger(conn).apply_fill(
                    account_id=account, instrument_id=instrument, side="BUY", quantity=Decimal("5.123456"),
                    price="10", currency="EUR", idempotency_key=account + ":BUY",
                    signal_at="2026-12-01T20:00:00Z", executed_at="2026-12-01T21:05:00Z",
                    stop_price="9", evidence=evidence(), strategy_evidence={
                        "status": "RESEARCH_RANKED", "simulation_candidate": True,
                        "category": "fast_grower", "score": 85,
                    },
                )["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _i: call_fill(), range(2)))
        self.assertCountEqual(outcomes, ["RECORDED", "DUPLICATE"])
        with psycopg.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM lg_paper_trade WHERE account_id=%s", (account,))
                self.assertEqual(cur.fetchone()[0], 1)
                cur.execute("SELECT cash FROM lg_paper_account WHERE account_id=%s", (account,))
                self.assertLess(Decimal(cur.fetchone()[0]), Decimal("500"))


if __name__ == "__main__":
    unittest.main()
