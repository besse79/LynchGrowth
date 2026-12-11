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


def complete_slow_grower_facts():
    facts = synthetic_facts()
    eps = facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
    revenue = facts["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]
    for index, row in enumerate(eps):
        row["val"] = 1.04 ** index
        revenue[index]["val"] = 100 * 1.04 ** index
    latest = eps[-1]
    facts["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {
        "units": {"USD/shares": [{**latest, "val": 0.20}]}}
    return facts


class LynchFundamentalProfileTests(unittest.TestCase):
    def test_category_uses_provenanced_eps_and_revenue(self):
        result = lynch_profile(synthetic_facts(), "USD", "2026-01-01")
        self.assertEqual(result["status"], "AVAILABLE")
        self.assertEqual(result["category"], "STALWART")
        self.assertEqual(result["growth_consistency_score"], 100)
        self.assertEqual(result["consecutive_positive_eps_years"], 4)
        self.assertEqual(len(result["annual_history"]), 4)
        self.assertEqual(result["latest"]["accession"], "0000001234-24-000004")
        self.assertTrue(result["provenance_complete"])
        self.assertFalse(result["paper_eligible"])
        self.assertFalse(result["signal_generated"])

    def test_category_follows_eps_growth_when_revenue_growth_is_lower(self):
        facts = synthetic_facts()
        eps = facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
        revenue = facts["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]
        for index in range(4):
            eps[index]["val"] = 1.25 ** index
            revenue[index]["val"] = 100 * (1.04 ** index)

        result = lynch_profile(facts, "USD", "2026-01-01")

        self.assertEqual(result["category"], "FAST_GROWER")
        self.assertAlmostEqual(result["eps_cagr"], 0.25)
        self.assertAlmostEqual(result["revenue_cagr"], 0.04)

    def test_mismatched_filing_is_not_combined_or_replaced_by_old_period(self):
        facts = copy.deepcopy(synthetic_facts())
        facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"][-1]["accn"] = "OTHER-FILING"
        result = lynch_profile(facts, "USD", "2026-01-01")
        self.assertEqual(result["status"], "UNRESOLVED")
        self.assertIsNone(result["category"])
        self.assertIsNone(result["latest"])
        self.assertFalse(result["paper_eligible"])
        self.assertFalse(result["signal_generated"])

    def test_incomplete_latest_issuer_profile_is_explicitly_unresolved(self):
        facts = copy.deepcopy(synthetic_facts())
        facts["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"].pop()
        result = lynch_profile(facts, "USD", "2026-01-01")
        self.assertEqual(result["status"], "UNRESOLVED")
        self.assertEqual(result["reason"], "LATEST_EPS_REVENUE_NOT_FROM_SAME_PROVENANCED_FILING")
        self.assertIsNone(result["category"])
        self.assertNotIn("eps_cagr", result)

    def test_profile_cutoff_uses_prior_filing_until_restatement_is_filed(self):
        facts = synthetic_facts()
        latest_eps = facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"][-1]
        latest_revenue = facts["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"][-1]
        facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"].append({
            **latest_eps, "filed": "2025-03-01", "accn": "0000001234-25-999999", "val": 5.0})
        facts["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"].append({
            **latest_revenue, "filed": "2025-03-01", "accn": "0000001234-25-999999", "val": 500.0})

        before_restatement = lynch_profile(facts, "USD", "2025-02-28")
        after_restatement = lynch_profile(facts, "USD", "2025-03-01")
        self.assertEqual(before_restatement["latest"]["accession"], latest_eps["accn"])
        self.assertEqual(after_restatement["latest"]["accession"], "0000001234-25-999999")
        self.assertNotEqual(before_restatement["eps_cagr"], after_restatement["eps_cagr"])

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
