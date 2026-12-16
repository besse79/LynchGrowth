from datetime import date
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from annual_diagnostics import filing, audit, CASH, CAPEX, INCOME
from chronological import backtest
from test_chronological import sessions

ACC = "0000000001-26-000001"
STAMP = "2026-02-01T22:00:00Z"
DAY = date(2026, 2, 2)


def example():
    return dict(cik=1, facts=dict(cik="1", sha256="a"*64, observed_at="2026-02-04T00:00:00Z",
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"),
                submissions="b"*64, timeline={ACC: dict(form="10-K", day="2026-02-01", accepted=STAMP)},
                rows=[["us-gaap", tag, "USD", "2025-01-01", "2025-12-31", STAMP, ACC, [v], []]
                      for tag, v in [(CASH, 25), (CAPEX, 5), (INCOME, 10), ("Revenues", 100)]])


class AnnualAuditTests(TestCase):
    def test_isolated_ratios_no_eps_no_eligibility(self):
        r = filing(example(), DAY)
        self.assertEqual(r["operating_cash_less_capex_usd"], 20)
        self.assertEqual(r["ratios"], dict(cash_conversion=2.5, cash_less_capex_margin=.2, net_margin=.1))
        self.assertTrue(r["late_receipt"])
        self.assertFalse(r["paper_eligible"])

    def test_quarantine_does_not_replace_capex_by_zero(self):
        for i, value in [(2, "EUR"), (6, "other"), (7, [-1]), (7, [1, 2]), (8, ["VALUE_CHANGED"])]:
            data = example()
            data["rows"][1][i] = value
            r = filing(data, DAY)
            self.assertNotIn("operating_cash_less_capex_usd", r)
            self.assertEqual(r["ratios"]["cash_conversion"], 2.5)

    def test_late_filing_and_amendment(self):
        data = example()
        self.assertEqual(filing(data, date(2026, 2, 1))["reason"], "NO_PRIOR_REPORT")
        data["timeline"][ACC]["form"] = "10-K/A"
        self.assertEqual(filing(data, DAY)["reason"], "AMENDED_OR_AMBIGUOUS")

    def test_digest_and_identity(self):
        with TemporaryDirectory() as root:
            index = Path(root) / "index.json"
            folder = index.parent / "private"
            folder.mkdir()
            path = folder / ("d"*64 + ".gz")
            data = json.dumps(example()).encode()
            path.write_bytes(gzip.compress(data))
            index.write_text(json.dumps({"chunks": {"1": ["d"*64, sha256(data).hexdigest()]}}))
            digest = sha256(index.read_bytes()).hexdigest()
            self.assertEqual(audit(index, digest, DAY)["cash_less_capex"], 1)
            path.write_bytes(gzip.compress(b"{}"))
            with self.assertRaises(ValueError):
                audit(index, digest, DAY)
            with self.assertRaises(ValueError):
                audit(index, "f"*64, DAY)


class CrossingOutcomes(TestCase):
    def test_one_outcome_per_crossing(self):
        for reason in ("right_censored", "maintained", "unavailable", "identity_changed",
                       "filing_changed", "rebound"):
            rows = list(sessions([310, 285, 290]))
            last = rows[-1]["rows"][0]
            if reason == "right_censored":
                rows.pop()
            elif reason == "unavailable":
                rows[-1]["rows"].clear()
            elif reason == "identity_changed":
                last["symbol"] = "NEW"
            elif reason == "filing_changed":
                last["accession"] = "amended"
            elif reason == "rebound":
                last["close"] = 310
            report = backtest(rows)["next_session"]
            self.assertEqual(report["outcomes"][reason], 1)
            self.assertEqual(sum(report["outcomes"].values()), 1)
            self.assertEqual(report["maintained_scores"]["scored"], int(reason == "maintained"))
