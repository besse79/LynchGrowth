import unittest
from lynch_strategy import rank_candidate


def evidence():
    return {
        "market_source": "MKD_OBSERVED",
        "market_date": "2026-12-04",
        "market_published_at": "2026-12-04T21:00:00Z",
        "market_observed_at": "2026-12-04T21:01:00Z",
        "fundamentals_filed_at": "2026-11-30",
        "quality_status": "staged_unverified",
        "currency": "USD",
        "provider": "Yahoo Finance",
    }


class LynchCategoryRankingTests(unittest.TestCase):
    def candidate(self, category="fast_grower", metrics=None):
        return {
            "category": category,
            "as_of": "2026-12-05",
            "metrics": metrics or {
                "eps_growth_pct": 20,
                "revenue_growth_pct": 18,
                "stable_eps_years": 5,
                "peg": 0.8,
            },
            "evidence": evidence(),
        }

    def test_fast_grower_is_ranked_but_never_authorized_for_paper(self):
        result = rank_candidate(self.candidate())
        self.assertEqual(result["status"], "RESEARCH_RANKED")
        self.assertEqual(result["category"], "fast_grower")
        self.assertGreater(result["score"], 0)
        self.assertFalse(result["paper_eligible"])
        self.assertEqual(result["evidence"]["quality_status"], "staged_unverified")

    def test_unknown_category_is_not_guessed(self):
        result = rank_candidate(self.candidate("unknown"))
        self.assertEqual(result["status"], "EXCLUDED")
        self.assertEqual(result["reason"], "CATEGORY_UNPROVEN")

    def test_category_without_required_revenue_fact_is_excluded(self):
        result = rank_candidate(self.candidate(metrics={
            "eps_growth_pct": 20, "stable_eps_years": 5, "peg": 0.8,
        }))
        self.assertEqual(result["reason"], "CATEGORY_FACTS_MISSING")
        self.assertIn("revenue_growth_pct", result["missing_metrics"])

    def test_future_filing_is_excluded(self):
        row = self.candidate()
        row["evidence"]["fundamentals_filed_at"] = "2026-12-06"
        self.assertEqual(rank_candidate(row)["reason"], "FUNDAMENTALS_AFTER_AS_OF")

    def test_asset_play_uses_net_cash_without_guessing_category(self):
        row = self.candidate("asset_play", {
            "net_tangible_assets_per_share": 20,
            "market_price": 10,
            "net_debt": -1,
            "shares": 100,
        })
        result = rank_candidate(row)
        self.assertEqual(result["status"], "RESEARCH_RANKED")
        self.assertEqual(result["category"], "asset_play")


if __name__ == "__main__":
    unittest.main()
