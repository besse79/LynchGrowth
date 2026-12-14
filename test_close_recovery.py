"""Transactional close acceptance. Tests only use disposable PostgreSQL schemas."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from forward_close import close
from paper_orchestration import ACCOUNT_ID
from paper_portfolio import PostgresPaperLedger


@unittest.skipUnless(os.getenv("LYNCH_PAPER_TEST_DSN"), "isolated PostgreSQL required")
class CloseRecoveryTests(unittest.TestCase):
    def setUp(self):
        dsn = os.environ["LYNCH_PAPER_TEST_DSN"]
        self.conn = psycopg.connect(dsn, autocommit=True)
        self.addCleanup(self.conn.close)
        if self.conn.info.dbname not in ("six_lg", "paper_test"):
            self.fail("only a dedicated test database is permitted")
        schema = sql.Identifier("lg_recovery_" + uuid4().hex)
        self.conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        self.addCleanup(self.conn.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
        self.conn.execute(sql.SQL("SET search_path TO {}").format(schema))
        ledger = PostgresPaperLedger(self.conn)
        ledger.initialize()
        ledger.ensure_account(ACCOUNT_ID)
        ddl = Path(__file__).with_name("migrations").joinpath("close_state.sql").read_text()
        self.conn.execute(ddl)
        self.conn.execute(ddl)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.target = self.directory / "forward.json"
        self.now = datetime(2026, 12, 8, 14, 30, tzinfo=timezone.utc)
        self.report = self.directory / "latest.json"
        self.report.write_text(json.dumps(dict(
            source_policy="SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD", status="OK",
            as_of=self.now.isoformat(), paper_execution=dict(status="NO_SIGNAL"), ranking=[])))
        # Only the name check is stubbed. All locks, transactions, valuation and
        # persistence go through a real connection on the isolated schema.
        self.db = SimpleNamespace(info=SimpleNamespace(dbname="lynchgrowth_paper"),
                                  autocommit=True, execute=self.conn.execute,
                                  transaction=self.conn.transaction, cursor=self.conn.cursor)

    def counts(self):
        return self.conn.execute("""SELECT (SELECT count(*) FROM lg_paper_valuation),
            (SELECT count(*) FROM lg_paper_close), (SELECT count(*) FROM lg_paper_trade)""").fetchone()

    def test_committed_valuation_restores_missing_file_without_rerun(self):
        with patch("forward_close.os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                close(self.db, self.directory, self.now)
        self.assertEqual(self.counts(), (1, 1, 0))
        self.assertFalse(self.target.exists())
        self.report.unlink()
        with patch("forward_close.execute", side_effect=AssertionError("replay")):
            self.assertEqual(close(self.db, self.directory, self.now), "already closed")
        self.assertEqual(self.counts(), (1, 1, 0))
        state = self.target.read_bytes()
        self.target.write_bytes(b"partial")
        close(self.db, self.directory, self.now)
        self.assertEqual(self.target.read_bytes(), state)

    def test_corrupt_database_state_blocks_restore(self):
        close(self.db, self.directory, self.now)
        self.conn.execute("UPDATE lg_paper_close SET state_sha256=repeat('0',64)")
        self.target.unlink()
        with self.assertRaisesRegex(ValueError, "inconsistent committed close"):
            close(self.db, self.directory, self.now)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.counts(), (1, 1, 0))

    def test_failed_state_insert_rolls_back_valuation_and_releases_lock(self):
        self.conn.execute("ALTER TABLE lg_paper_close ADD CONSTRAINT reject_fixture CHECK (false)")
        with self.assertRaises(psycopg.errors.CheckViolation):
            close(self.db, self.directory, self.now)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.counts(), (0, 0, 0))
        with psycopg.connect(os.environ["LYNCH_PAPER_TEST_DSN"], autocommit=True) as other:
            self.assertTrue(other.execute("SELECT pg_try_advisory_lock(30142026)").fetchone()[0])
            with self.assertRaisesRegex(RuntimeError, "concurrent daily close"):
                close(self.db, self.directory, self.now)

    def test_legacy_state_must_reconcile_to_ledger(self):
        close(self.db, self.directory, self.now)
        self.conn.execute("DELETE FROM lg_paper_close")
        self.assertEqual(close(self.db, self.directory, self.now), "already closed")
        legacy = json.loads(self.target.read_text())
        legacy["valuation"]["equity_eur"] = "999"
        self.target.write_text(json.dumps(legacy))
        with self.assertRaisesRegex(ValueError, "portfolio disagree"):
            close(self.db, self.directory, self.now)
        self.assertEqual(self.counts(), (1, 0, 0))
