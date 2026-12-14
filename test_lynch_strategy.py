import unittest
from lynch_strategy import rank_candidate


def evidence():
    return {
        "market_source": "MKD_OBSERVED",
        "market_date": "2026-12-04",
        "market_published_at": "2026-12-04T21:00:00Z",
        "market_observed_at": "2026-12-04T21:01:00Z",
        "expected_sessions_after_market": [],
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
        self.assertFalse(result["simulation_candidate"])
        self.assertEqual(result["evidence"]["quality_status"], "staged_unverified")

    def test_high_scoring_fast_grower_can_be_a_simulation_candidate_only(self):
        row = self.candidate(metrics={
            "eps_growth_pct": 30, "revenue_growth_pct": 20,
            "stable_eps_years": 8, "peg": 0.2,
        })
        result = rank_candidate(row)
        self.assertTrue(result["simulation_candidate"])
        self.assertFalse(result["paper_eligible"])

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
        self.assertEqual(rank_candidate(row)["reason"], "FUNDAMENTALS_NOT_KNOWN_BEFORE_SESSION")

    def test_same_day_filing_is_excluded_without_intraday_publication_time(self):
        row = self.candidate()
        row["evidence"]["fundamentals_filed_at"] = row["as_of"]
        self.assertEqual(rank_candidate(row)["reason"], "FUNDAMENTALS_NOT_KNOWN_BEFORE_SESSION")

    def test_market_data_stale_by_calendar_sessions_is_excluded(self):
        row = self.candidate()
        row["evidence"]["market_date"] = "2026-12-02"
        row["evidence"]["expected_sessions_after_market"] = ["2026-12-03", "2026-12-04"]
        self.assertEqual(rank_candidate(row)["reason"], "MARKET_DATA_STALE_BY_CALENDAR")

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


class ScoreAuditTests(unittest.TestCase):
    def test_rounding_cannot_promote_a_signal(self):
        from lynch_strategy import score_category
        metrics = dict(peg=0.5000001, stable_eps_years=8, revenue_growth_pct=2, eps_growth_pct=30)
        policy = score_category("fast_grower", metrics)
        self.assertEqual(policy["score"], 70)
        self.assertFalse(policy["simulation_candidate"])
        policy = score_category("fast_grower", dict(metrics, peg=0.5))
        self.assertTrue(policy["simulation_candidate"])
        self.assertEqual(policy["components"], dict(peg=30, growth=20, stability=20))

    def test_invalid_fundamentals_cannot_award_points(self):
        from lynch_strategy import score_category
        for category, metrics in [
            ("stalwart", dict(peg=.2, stable_eps_years=8, eps_growth_pct=10, debt_to_equity=-.5)),
            ("cyclical", dict(full_cycle_years=10, market_price=-2, normalized_eps=5, debt_to_equity=0)),
            ("asset_play", dict(net_tangible_assets_per_share=10, market_price=2, net_debt=0, shares=-1)),
            ("slow_grower", dict(eps_growth_pct=3, peg=.3, dividend_yield_pct=8, consecutive_eps_years=-1)),
            ("turnaround", dict(prior_loss_years=2, positive_eps_quarters=5.1, net_debt_to_ebitda=1, free_cash_flow=5)),
        ]:
            with self.subTest(category=category):
                result = score_category(category, metrics)
                self.assertIsNone(result["score"])
                self.assertTrue(result["failed_rules"])
                self.assertFalse(result["simulation_candidate"])

    def test_peg_weight_and_growth_gate_are_distinct(self):
        from lynch_strategy import score_category
        result = score_category("fast_grower", dict(peg=1, eps_growth_pct=30, stable_eps_years=9, revenue_growth_pct=2))
        self.assertEqual(result["score"], 40)
        self.assertFalse(result["simulation_candidate"])
        missing = score_category("stalwart", dict(peg=1, eps_growth_pct=10, stable_eps_years=7))
        self.assertEqual(missing["missing_metrics"], ["debt_to_equity"])
        self.assertIsNone(missing["score"])
        self.assertFalse(missing["components"])

    def test_reject_future_session_and_same_session_filing(self):
        row = LynchCategoryRankingTests().candidate()
        row["evidence"]["fundamentals_filed_at"] = row["evidence"]["market_date"]
        self.assertEqual(rank_candidate(row)["reason"], "FUNDAMENTALS_NOT_KNOWN_BEFORE_SESSION")
        row["evidence"]["market_date"] = "2026-12-07"
        self.assertEqual(rank_candidate(row)["reason"], "MARKET_SESSION_IN_FUTURE")
