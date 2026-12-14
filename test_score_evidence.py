from datetime import date, timedelta
from unittest import TestCase

from category_inputs import profitability
from chronological import backtest
from lynchgrowth import evaluate, three_year_cagr
from lynch_strategy import score_category
from research import lynch_profile
from score_evidence import ScoreAudit, validated_summary
from test_chronological import sessions


def accounting(ending=1157.625):
    tags = {}
    def add(tag, value, year, unit="USD", instant=False):
        rows = tags.setdefault(tag, {"units": {unit: []}})["units"][unit]
        rows.append(dict(start=None if instant else f"{year}-01-01", end=f"{year}-12-31",
                         form="10-K", filed=f"{year+1}-02-01", accn=f"0000000001-{year-1999:02d}-000001",
                         val=value))
        return rows[-1]
    for year, eps in enumerate((1000, 1050, 1102.5, ending), 2022):
        add("EarningsPerShareDiluted", eps, year, "USD/shares")
        add("Revenues", 100, year)
    add("OperatingIncomeLoss", 30, 2025)
    add("NetIncomeLoss", 20, 2025)
    add("NetCashProvidedByUsedInOperatingActivities", 24, 2025)
    latest = add("StockholdersEquity", 120, 2025, instant=True)
    opening = add("StockholdersEquity", 80, 2024, instant=True)
    opening.update(accn=latest["accn"], filed=latest["filed"])
    doc = {"facts": {"us-gaap": tags}}
    return lynch_profile(doc, "USD", "2026-03-01"), doc


def reference(panel):
    for i, session in enumerate(panel):
        day = date.fromisoformat(session["day"])
        session["benchmark"] = dict(instrument_id="test", symbol="SPY", mic="ARCX", currency="USD",
                                    provider="yahoo", day=str(day), price_basis="unadjusted", split=False,
                                    close=100+10*i, dividend=5 if i==0 else 1, usd_per_eur=1 if i==0 else 2,
                                    fx_day=str(day-timedelta(days=1)), fx_source="EXR.D.USD.EUR.SP00.A",
                                    observed_at=session["cutoff"], fx_observed_at=session["cutoff"])
    return panel


class ScoreEvidenceTests(TestCase):
    def test_exact_cagr_and_peg_units(self):
        for endpoint, pct, category in ((1157.625,5,"SLOW_GROWER"),
                                        (1520.875,15,"STALWART"),(2197,30,"FAST_GROWER")):
            growth = 100 * three_year_cagr(1000, endpoint)
            self.assertEqual(growth, pct)
            self.assertLess(100 * three_year_cagr(1000, endpoint-1e-8), pct)
            self.assertGreater(100 * three_year_cagr(1000, endpoint+1e-8), pct)
            self.assertEqual(accounting(endpoint)[0]["category"], category)
            ratio = evaluate(pct*endpoint, endpoint, growth)
            self.assertEqual((ratio["pe"], ratio["peg"]), (pct,1))

    def test_profitability_uses_matching_accession_and_period(self):
        profile, doc = accounting()
        result = profitability(profile, doc, "USD")
        self.assertEqual(result["ratios"], {"roe": .2, "cash_conversion": 1.2,
                                            "net_margin": .2, "operating_margin": .3})
        self.assertFalse(result["paper_eligible"])
        facts = doc["facts"]["us-gaap"]
        facts["StockholdersEquity"]["units"]["USD"][1]["accn"] = "different"
        facts["OperatingIncomeLoss"]["units"]["USD"][0]["start"] = "2025-10-01"
        cash = facts["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]
        cash.append(dict(cash[0], val=25))
        self.assertEqual(profitability(profile, doc, "USD")["ratios"], {"net_margin": .2})
        self.assertEqual(profitability(profile, doc, "EUR"), {})

    def test_six_categories_have_reconcilable_points(self):
        cases = {
            "slow_grower": dict(eps_growth_pct=5, dividend_yield_pct=8, consecutive_eps_years=5, peg=.5),
            "stalwart": dict(eps_growth_pct=15, debt_to_equity=.2, stable_eps_years=6, peg=.5),
            "fast_grower": dict(eps_growth_pct=30, revenue_growth_pct=5, stable_eps_years=8, peg=.5),
            "cyclical": dict(full_cycle_years=8, normalized_eps=3, debt_to_equity=.2, market_price=10),
            "turnaround": dict(prior_loss_years=3, positive_eps_quarters=8, net_debt_to_ebitda=2, free_cash_flow=5),
            "asset_play": dict(net_tangible_assets_per_share=100, market_price=20, net_debt=-10, shares=5),
        }
        audit = ScoreAudit()
        for category, data in cases.items():
            audit.add(category, score_category(category, data))
        summary = validated_summary(audit.summary(), 6, 6)
        self.assertEqual(summary["maximum"], 100)
        self.assertEqual(summary["bands"]["qualified"], 5)
        self.assertEqual(summary["categories"]["fast_grower"]["mean_shortfall"]["peg"], 30)
        policy = score_category("stalwart", cases["stalwart"])
        policy["components"]["peg"] += 1
        with self.assertRaisesRegex(ValueError, "inconsistent score"):
            audit.add("stalwart", policy)

    def test_no_partial_scores_or_duplicate_exclusions(self):
        audit = ScoreAudit()
        audit.add("stalwart", score_category("stalwart", {}))
        audit.add("fast_grower", score_category("fast_grower", dict(
            eps_growth_pct=42, revenue_growth_pct=-1, stable_eps_years=1, peg=2)))
        result = validated_summary(audit.summary(), 2, 0)
        self.assertEqual(sum(result["failed_rules"].values()), 4)
        self.assertEqual(result["categories"]["fast_grower"]["excluded"], 1)
        self.assertIsNone(result["median"])
        invalid = audit.summary()
        invalid["bands"]["qualified"] = 1
        with self.assertRaisesRegex(ValueError, "bands"):
            validated_summary(invalid, 2, 0)

    def test_gross_equals_same_quantity_without_costs(self):
        panel = reference(list(sessions([310,150,140,180])))
        result = backtest(panel, local=False, fractional=True)
        self.assertAlmostEqual(result["gross_return"] - result["net_return"],
                               (float(result["fees_eur"])+float(result["slippage_eur"]))/500)
        self.assertAlmostEqual(result["benchmark"]["total_return"], (65+1.5)/100 - 1)
        self.assertEqual(result["crossing_scores"]["bands"]["qualified"], 1)
        self.assertIsNone(backtest(panel, local=True, fractional=True)["benchmark"])
        panel[-1].pop("benchmark")
        with self.assertRaisesRegex(ValueError, "incomplete benchmark"):
            backtest(panel, local=False)

    def test_refuse_adjusted_close_and_future_exchange_rate(self):
        for bad in (dict(price_basis="adjusted"), dict(fx_day="2026-12-05"),
                    dict(split=True), dict(instrument_id="conflict")):
            rows = reference(list(sessions([310,150,140])))
            rows[-1]["benchmark"].update(bad)
            with self.assertRaisesRegex(ValueError, "benchmark"):
                backtest(rows, local=False)

    def test_omitted_benchmark_session_cannot_bridge_a_crossing(self):
        rows = reference(list(sessions([310,305,150,140])))
        del rows[1]
        with self.assertRaisesRegex(ValueError, "every US exchange session"):
            backtest(rows, local=False)

    def test_missing_session_cannot_bridge_an_unbenchmarked_signal(self):
        rows = list(sessions([310,305,150,140]))
        del rows[1]
        with self.assertRaisesRegex(ValueError, "exchange session panel"):
            backtest(rows, fractional=True)
