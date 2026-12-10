"""Synthetic-only SEC Company Facts tests; fixture values are not runtime data."""
import copy
import unittest

from research import lynch_profile


def synthetic_facts():
    eps, revenue = [], []
    for i, year in enumerate(range(2020, 2024)):
        start, end = f"{year}-01-01", f"{year}-12-31"
        filed, accession = f"{year + 1}-02-15", f"0000001234-{year + 1 - 2000:02d}-{i + 1:06d}"
        eps.append({"start": start, "end": end, "filed": filed, "form": "10-K",
                    "fp": "FY", "accn": accession, "val": 1.0 + 0.15 * i})
        revenue.append({"start": start, "end": end, "filed": filed, "form": "10-K",
                        "fp": "FY", "accn": accession, "val": 100 + 10 * i})
    return {"cik": 1234567, "entityName": "SYNTHETIC TEST ENTITY", "facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": eps}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": revenue}},
    }}}


class LynchFundamentalProfileTests(unittest.TestCase):
    def test_category_uses_provenanced_eps_and_revenue(self):
        result = lynch_profile(synthetic_facts(), "USD", "2026-01-01")
        self.assertEqual(result["status"], "AVAILABLE")
        self.assertEqual(result["category"], "SLOW_GROWER")
        self.assertEqual(result["growth_consistency_score"], 100)
        self.assertEqual(result["consecutive_positive_eps_years"], 4)
        self.assertEqual(len(result["annual_history"]), 4)
        self.assertEqual(result["latest"]["accession"], "0000001234-24-000004")
        self.assertTrue(result["provenance_complete"])
        self.assertFalse(result["paper_eligible"])
        self.assertFalse(result["signal_generated"])

    def test_mismatched_filing_is_not_combined_or_replaced_by_old_period(self):
        facts = copy.deepcopy(synthetic_facts())
        facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"][-1]["accn"] = "OTHER-FILING"
        result = lynch_profile(facts, "USD", "2026-01-01")
        self.assertEqual(result["status"], "UNRESOLVED")
        self.assertIsNone(result["category"])
        self.assertIsNone(result["latest"])
        self.assertFalse(result["paper_eligible"])
        self.assertFalse(result["signal_generated"])

    def test_cutoff_excludes_later_fiscal_filing(self):
        result = lynch_profile(synthetic_facts(), "USD", "2024-02-01")
        self.assertEqual(result["status"], "UNRESOLVED")
        self.assertEqual(result["latest"]["period_end"], "2022-12-31")
        self.assertEqual(result["reason"], "INSUFFICIENT_FOUR_YEAR_HISTORY")

    def test_dividend_metric_requires_same_period_filing_and_unit(self):
        facts = synthetic_facts()
        eps = facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"][-1]
        facts["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {
            "units": {"USD/shares": [{**eps, "val": 0.25}]}}
        result = lynch_profile(facts, "USD", "2026-01-01")
        self.assertEqual(result["annual_dividend_per_share"], 0.25)

        dividend_fact = facts["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"]["units"]["USD/shares"][0]
        dividend_fact["accn"] = "0000001234-24-999999"
        result = lynch_profile(facts, "USD", "2026-01-01")
        self.assertIsNone(result["annual_dividend_per_share"])

        dividend_fact["accn"] = eps["accn"]
        facts["facts"]["us-gaap"]["CommonStockDividendsPerShareCashPaid"] = {
            "units": {"USD/shares": [{**eps, "val": 0.30}]}}
        result = lynch_profile(facts, "USD", "2026-01-01")
        self.assertIsNone(result["annual_dividend_per_share"])


if __name__ == "__main__":
    unittest.main()
