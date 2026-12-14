import os
import unittest
from uuid import uuid4

from paper_orchestration import (
    ACCOUNT_ID,
    idempotency_key,
    run_paper_orchestration,
)
from paper_portfolio import PostgresPaperLedger


def confirmed_fixture_signal(*, signal_id="isolated-fixture-1"):
    instrument_id = "00000000-0000-0000-0000-000000000123"
    return {
        "status": "CONFIRMED",
        "side": "BUY",
        "source": "LYNCH_STRATEGY",
        "rule_id": "fixture-category-entry",
        "signal_id": signal_id,
        "signal_at": "2026-12-01T20:00:00Z",
        "execution_at": "2026-12-01T21:05:00Z",
        "instrument_id": instrument_id,
        "currency": "EUR",
        "stop_price": "9.00",
        "evidence": {
            "provider": "Yahoo Finance",
            "source": "MKD_OBSERVED",
            "market_date": "2026-12-01",
            "published_at": "2026-12-01T21:00:00Z",
            "observed_at": "2026-12-01T21:01:00Z",
            "fundamentals_filed_at": "2026-11-30",
            "market_price": "10.00",
            "expected_sessions_after_market": [],
            "quality_status": "staged_unverified",
            "currency": "EUR",
            "eur_per_unit": "1",
            "instrument_id": instrument_id,
            "warning": "Synthetic test fixture; isolated PostgreSQL only.",
        },
        "strategy_evidence": {
            "status": "RESEARCH_RANKED",
            "category": "fast_grower",
            "score": 80,
            "simulation_candidate": True,
        },
    }


class PaperOrchestrationUnitTests(unittest.TestCase):
    def test_category_rank_is_not_promoted_to_entry_signal(self):
        report = {"status": "OK", "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
                  "ranking": [{"status": "RESEARCH_RANKED", "score": 99,
                               "category_policy": {"simulation_candidate": True}}]}
        result = run_paper_orchestration(
            report, dsn="unused", enabled=True,
            connect=lambda *_: self.fail("no DB access without explicit signal"),
        )
        self.assertEqual(result["status"], "NO_SIGNAL")
        self.assertEqual(result["ledger_writes"], 0)
        self.assertEqual(result["real_orders"], 0)

    def test_unconfirmed_signal_is_rejected_before_database_access(self):
        signal = confirmed_fixture_signal()
        signal["status"] = "RESEARCH_RANKED"
        result = run_paper_orchestration(
            {"status": "OK", "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
             "ranking": [{"status": "RESEARCH_RANKED",
                          "instrument_id": signal["instrument_id"],
                          "category_policy": signal["strategy_evidence"],
                          "paper_signal": signal}]}, dsn="unused", enabled=True,
            connect=lambda *_: self.fail("invalid signal must be rejected before DB access"),
        )
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("CONFIRMED", result["reason"])
        self.assertEqual(result["ledger_writes"], 0)

    def test_paper_automation_is_off_unless_explicitly_enabled(self):
        result = run_paper_orchestration(
            {"status": "OK", "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
             "ranking": [{"paper_signal": confirmed_fixture_signal()}]},
            dsn="unused", enabled=False,
            connect=lambda *_: self.fail("disabled PAPER must not open the database"),
        )
        self.assertEqual(result["status"], "DISABLED")
        self.assertEqual(result["reason"], "PAPER_AUTOMATION_NOT_ENABLED")
        self.assertEqual(result["ledger_writes"], 0)

    def test_idempotency_key_is_stable_and_signal_specific(self):
        self.assertEqual(idempotency_key("signal-1"), idempotency_key("signal-1"))
        self.assertNotEqual(idempotency_key("signal-1"), idempotency_key("signal-2"))


@unittest.skipUnless(os.getenv("LYNCH_PAPER_TEST_DSN"), "isolated PostgreSQL DSN not configured")
class PaperOrchestrationPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql

        cls.psycopg = psycopg
        cls.sql = sql
        cls.dsn = os.environ["LYNCH_PAPER_TEST_DSN"]
        cls.schema = "lg_orch_test_" + uuid4().hex
        with psycopg.connect(cls.dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))

        with cls.connect_test(cls.dsn) as connection:
            ledger = PostgresPaperLedger(connection)
            ledger.initialize()
            ledger.ensure_account(ACCOUNT_ID)

    @classmethod
    def tearDownClass(cls):
        with cls.psycopg.connect(cls.dsn) as connection:
            connection.execute(
                cls.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    cls.sql.Identifier(cls.schema)
                )
            )

    @classmethod
    def connect_test(cls, dsn):
        connection = cls.psycopg.connect(dsn)
        connection.execute(
            cls.sql.SQL("SET search_path TO {}").format(cls.sql.Identifier(cls.schema))
        )
        connection.commit()
        return connection

    def test_dry_run_and_idempotent_fill_touch_only_disposable_schema(self):
        def counts():
            with self.connect_test(self.dsn) as connection:
                with connection.cursor() as cur:
                    cur.execute("SELECT count(*) FROM lg_paper_account")
                    accounts = cur.fetchone()[0]
                    cur.execute("SELECT count(*) FROM lg_paper_position")
                    positions = cur.fetchone()[0]
                    cur.execute("SELECT count(*) FROM lg_paper_trade")
                    trades = cur.fetchone()[0]
                    cur.execute("SELECT cash,created_at FROM lg_paper_account WHERE account_id=%s",
                                (ACCOUNT_ID,))
                    cash, created_at = cur.fetchone()
                    cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema=%s",
                                (self.schema,))
                    tables = cur.fetchone()[0]
            return accounts, positions, trades, str(cash), created_at, tables

        before = counts()
        self.assertEqual(before[0:4], (1, 0, 0, "500.00000000"))
        no_signal = run_paper_orchestration(
            {"status": "OK", "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
             "ranking": [{"status": "RESEARCH_RANKED", "score": 99}]},
            dsn=self.dsn, enabled=True, dry_run=True, connect=self.connect_test,
        )
        self.assertEqual(no_signal["status"], "NO_SIGNAL")
        self.assertEqual(counts(), before)

        signal = confirmed_fixture_signal()
        report = {"status": "OK", "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
                  "ranking": [{"status": "RESEARCH_RANKED",
                               "instrument_id": signal["instrument_id"],
                               "category_policy": signal["strategy_evidence"],
                               "paper_signal": signal}]}
        dry = run_paper_orchestration(
            report, dsn=self.dsn, enabled=True, dry_run=True, connect=self.connect_test,
        )
        self.assertEqual(dry["status"], "DRY_RUN")
        self.assertGreater(dry["quantity"], 0)
        self.assertEqual(dry["ledger_writes"], 0)
        self.assertEqual(counts(), before)

        first = run_paper_orchestration(
            report, dsn=self.dsn, enabled=True, connect=self.connect_test,
        )
        self.assertEqual(first["status"], "EXECUTED")
        self.assertEqual(first["ledger_writes"], 1)
        after_first = counts()
        self.assertEqual(after_first[0:3], (1, 1, 1))
        self.assertLess(float(after_first[3]), 500)
        self.assertEqual(after_first[4], before[4])
        self.assertEqual(after_first[5], before[5])

        second = run_paper_orchestration(
            report, dsn=self.dsn, enabled=True, connect=self.connect_test,
        )
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertEqual(second["ledger_writes"], 0)
        self.assertEqual(counts(), after_first)
        self.assertEqual(first["real_orders"], 0)


if __name__ == "__main__":
    unittest.main()
