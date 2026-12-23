from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from issuer_backup_window import allowed, run
from supplemental_scores import quarterly_distribution, debt


class Supplements(unittest.TestCase):
    def setUp(self):
        self.annual = dict(accession="filing", filed="2026-03-01",
                           period_start="2025-01-01", period_end="2025-12-31")
        self.rows = [dict(accn="filing", form="10-K", filed="2026-03-01", val=0.1,
                          start="2025-"+start, end="2025-"+end)
                     for start, end in [("01-01", "03-31"), ("04-01", "06-30"),
                                        ("07-01", "09-30"), ("10-01", "12-31")]]
        self.gaap = {"CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": self.rows}}}
        self.doc = {"facts": {"us-gaap": self.gaap}}

    def test_quarterly_one_concept_one_accession(self):
        self.assertEqual(quarterly_distribution(self.doc, self.annual)["annual_usd"], .4)
        for override in (dict(accn="foreign"), dict(start="2025-01-02"),
                         dict(end="2025-04-01"), dict(form="10-Q"), dict(val=-1)):
            original = self.rows[0]
            self.rows[0] = dict(original, **override)
            self.assertIsNone(quarterly_distribution(self.doc, self.annual))
            self.rows[0] = original

    def test_conflict_and_no_total_double_count(self):
        self.rows.append(dict(self.rows[-1], start="2025-01-01", val=.4))
        self.assertIsNone(quarterly_distribution(self.doc, self.annual))
        self.rows.pop()
        self.gaap["CommonStockDividendsPerShareCashPaid"] = {
            "units": {"USD/shares": [dict(row, val=.2) for row in self.rows]}}
        self.assertIsNone(quarterly_distribution(self.doc, self.annual))

    def test_no_debt_transfer_between_reports(self):
        self.assertIsNone(debt(Path("."), "CME", {"cik": 1156375}, self.annual,
                               datetime.now(timezone.utc)))


class Window(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 14, 1, tzinfo=timezone.utc)
        self.stamp = self.now.replace(hour=13)
        self.report = dict(end_exclusive="2026-12-22", success=False, dry_run=False,
                           processed=100, expected=100, failed=["EXSA.DE"],
                           errors=[dict(symbol="EXSA.DE", mic="XETR", currency="EUR",
                                        type="IncompleteYahooCandle", attempt=i) for i in [1, 2, 3]])

    def test_exsa_only(self):
        self.assertTrue(allowed(self.report, self.stamp, self.now))
        for override in (dict(success=True), dict(processed=99), dict(errors=[]),
                         dict(failed=["EXSA.DE", "ABC"]), dict(dry_run=True)):
            self.assertFalse(allowed(dict(self.report, **override), self.stamp, self.now))
        self.assertFalse(allowed(self.report, self.stamp, self.now+timedelta(days=1)))
        self.assertFalse(allowed(self.report, self.stamp, self.now+timedelta(minutes=10)))

    def test_no_second_attempt(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root/"daily-eod.lock").touch()
            (root/"daily-20261222T130100Z.json").write_text(json.dumps(self.report))
            opts = dict(clock=lambda: self.now, execute=lambda *a, **k: None)
            self.assertTrue(run(root, root, **opts))
            inbox = root/"paper-ledgers/reports/lynchgrowth/issuer-inbox"
            (inbox/"build-2026-12-22-x").mkdir(parents=True)
            self.assertFalse(run(root, root, **opts))
