import os
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from paper_portfolio import (
    PostgresPaperLedger, qualify_evidence, size_long_position, simulate_long_cycle,
)


def evidence(day="2026-12-01", currency="EUR", market_price=10):
    return {
        "provider": "Yahoo Finance",
        "source": "MKD_OBSERVED",
        "market_price": market_price,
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
                         execution_at="2026-12-02T09:00:00Z")
        bad = evidence()
        bad["quality_status"] = "legacy_unverified"
        with self.assertRaisesRegex(ValueError, "staged_unverified"):
            qualify_evidence(bad, signal_at="2026-12-01T20:00:00Z",
                             execution_at="2026-12-02T09:00:00Z")
        bad = evidence()
        bad["fundamentals_filed_at"] = "2026-12-02"
        with self.assertRaisesRegex(ValueError, "not published"):
            qualify_evidence(bad, signal_at="2026-12-01T20:00:00Z",
                             execution_at="2026-12-02T09:00:00Z")

    def test_execution_must_be_after_signal_and_market_not_future_or_stale(self):
        with self.assertRaisesRegex(ValueError, "after the signal"):
            qualify_evidence(evidence(), signal_at="2026-12-02T10:00:00Z",
                             execution_at="2026-12-02T10:00:00Z")
        future = evidence("2026-12-03")
        with self.assertRaisesRegex(ValueError, "future or inconsistent"):
            qualify_evidence(future, signal_at="2026-12-02T10:00:00Z",
                             execution_at="2026-12-02T11:00:00Z")

    def test_long_size_is_integer_and_capped_by_cash_exposure_and_risk(self):
        quantity = size_long_position(cash_eur=500, equity_eur=500, price=20,
                                      eur_per_unit=1, stop_price=18)
        self.assertIs(type(quantity), int)
        self.assertGreater(quantity, 0)
        self.assertLessEqual(quantity * Decimal("20.02"), Decimal("100.00"))
        self.assertEqual(size_long_position(cash_eur=500, equity_eur=500, price=20,
                                            eur_per_unit=1, stop_price=18,
                                            open_positions=5), 0)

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
    def test_account_fill_mark_and_sell_are_persistent_and_idempotent(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        connection = psycopg.connect(os.environ["BUFFETT_PAPER_TEST_DSN"])
        self.addCleanup(connection.close)
        ledger = PostgresPaperLedger(connection)
        ledger.initialize()
        account = "test-" + str(uuid4())
        instrument = uuid4()
        self.assertEqual(ledger.ensure_account(account)["cash_eur"], "500.00")
        self.assertEqual(ledger.ensure_account(account)["cash_eur"], "500.00")

        buy = ledger.apply_fill(
            account_id=account, instrument_id=instrument, side="BUY", quantity=5,
            price="10", currency="EUR", idempotency_key=account + ":BUY",
            signal_at="2026-12-01T20:00:00Z", executed_at="2026-12-02T09:00:00Z",
            stop_price="9", evidence=evidence(),
        )
        self.assertEqual(buy["status"], "RECORDED")
        duplicate = ledger.apply_fill(
            account_id=account, instrument_id=instrument, side="BUY", quantity=5,
            price="10", currency="EUR", idempotency_key=account + ":BUY",
            signal_at="2026-12-01T20:00:00Z", executed_at="2026-12-02T09:00:00Z",
            stop_price="9", evidence=evidence(),
        )
        self.assertEqual(duplicate["status"], "DUPLICATE")
        first_mark = ledger.mark_to_market(
            account_id=account, valuation_date="2026-12-02",
            equity_eur="499.94", evidence={"source": "MKD", "quality": "staged_unverified"},
        )
        second_mark = ledger.mark_to_market(
            account_id=account, valuation_date="2026-12-02",
            equity_eur="499.94", evidence={"source": "MKD", "quality": "staged_unverified"},
        )
        self.assertEqual(first_mark, second_mark)
        self.assertEqual(ledger.apply_fill(
            account_id=account, instrument_id=instrument, side="SELL", quantity=5,
            price="11", currency="EUR", idempotency_key=account + ":SELL",
            signal_at="2026-12-02T20:00:00Z", executed_at="2026-12-03T09:00:00Z",
            stop_price=None, evidence=evidence("2026-12-02", market_price=11),
        )["status"], "RECORDED")
        with connection.cursor() as cur:
            cur.execute("SELECT cash FROM bv_paper_account WHERE account_id=%s", (account,))
            cash = Decimal(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM bv_paper_trade WHERE account_id=%s", (account,))
            trades = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM bv_paper_position WHERE account_id=%s", (account,))
            positions = cur.fetchone()[0]
        self.assertEqual(trades, 2)
        self.assertEqual(positions, 0)
        self.assertGreater(cash, Decimal("500"))


if __name__ == "__main__":
    unittest.main()
