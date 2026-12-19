import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from issuer_tasks import facts, tasks
from sec_download import SEC_URL


class Tasks(TestCase):
    def test_receipt_digest_and_identity(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            d = root / "build-2026-12-17-sample"
            d.mkdir()
            p = dict(cik=1, observed="2026-12-17T13:00:00Z")
            for cik in ("0000000001", 2):
                raw = json.dumps(dict(cik=cik)).encode()
                p["source_sha256"] = sha256(raw).hexdigest()
                (d / "1.receipt").write_text(json.dumps(dict(
                    url=SEC_URL.format(cik=1), observed_at=p["observed"], sha256=p["source_sha256"])))
                (d / "1.gz").write_bytes(gzip.compress(raw))
                if cik == 2:
                    with self.assertRaises(ValueError):
                        facts(root, p)
                else:
                    self.assertEqual(facts(root, p)["cik"], cik)
                (d / "1.gz").write_bytes(gzip.compress(raw + b" "))
                with self.assertRaises(ValueError):
                    facts(root, p)

    def test_floor_is_not_a_leverage_estimate(self):
        p = dict(profile_state="review", eps_acc="a", source_sha256="hash")
        row = dict(missing_metrics=["debt_to_equity", "stable_eps_years"], category="STALWART")
        info = dict(reason="review", latest=dict(accession="a"), category="STALWART")
        with patch("issuer_tasks.annual_facts", return_value={}), patch("issuer_tasks.facts", return_value={}), patch(
                "issuer_tasks.lynch_profile", return_value=info), patch(
                "issuer_tasks.annual_inputs", return_value={"leverage_blocker": {"minimum_ratio": 1}}):
            r = tasks(None, dict(profile=p, quote=dict(day="2026-12-16")), row)
            self.assertEqual(r["tasks"], ["DISCLOSED_COMPONENT_ABOVE_LIMIT", "VERIFY_CONTIGUOUS_EPS_FILINGS"])
            self.assertFalse(r["paper_eligible"])
            self.assertNotIn("score", r)
            self.assertNotIn("debt_to_equity", r)

    def test_paid_and_declared_do_not_replace_one_another(self):
        from issuer_tasks import annual_facts
        latest = dict(accession="a", currency="USD", provenance_complete=True, eps=1, revenue=42,
                      period_start="2024-01-01", period_end="2024-12-31", filed="2025-01-06")
        row = dict(accn="a", form="10-K", filed=latest["filed"], end=latest["period_end"])
        flow = dict(row, start=latest["period_start"])
        paid = [dict(flow, val=2), dict(flow, val=9, accn="b")]
        gaap = {"StockholdersEquity": {"units": {"USD": [dict(row, val=-15)]}},
                "CommonStockDividendsPerShareCashPaid": {"units": {"USD/shares": paid}},
                "CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": [dict(flow, val=3)]}}}
        args = ({"facts": {"us-gaap": gaap}}, dict(latest=latest, annual_history=[latest]))
        result = annual_facts(*args)
        self.assertEqual((result["paid_usd_per_share"], result["declared_usd_per_share"]), (2, 3))
        self.assertEqual(result["leverage_unusable"], "NONPOSITIVE_EQUITY")
        paid.append(dict(flow, val=4))
        self.assertNotIn("paid_usd_per_share", annual_facts(*args))


class IncompleteEvidence(TestCase):
    def test_ceiling_includes_boundary_without_promoting(self):
        from issuer_tasks import qualification_bound
        row = dict(category="STALWART", peg=1)
        result = qualification_bound(row, {})
        self.assertEqual(result["ceiling"], 70)
        self.assertFalse(result["below_threshold"])
        self.assertFalse(result["paper_eligible"])
        self.assertNotIn("score", result)
        self.assertEqual(qualification_bound(row, dict(stability=6))["ceiling"], 62)
        for peg in (False, 0, float("nan")):
            with self.assertRaises(ValueError):
                qualification_bound(dict(row, peg=peg), {})

    def test_upper_bound_covers_all_three_scoring_formulas(self):
        from issuer_tasks import qualification_bound
        from lynch_strategy import score_category
        for category, growth in (("fast_grower", 30), ("slow_grower", 5), ("stalwart", 10)):
            for peg in (0.25, 0.9, 1):
                for stable in (5, 8, 10):
                    inputs = dict(peg=peg, eps_growth_pct=growth, stable_eps_years=stable,
                                  debt_to_equity=0, consecutive_eps_years=5, dividend_yield_pct=10,
                                  revenue_growth_pct=1)
                    policy = score_category(category, inputs)
                    bound = qualification_bound(dict(category=category.upper(), peg=peg),
                                                dict(stability=stable))
                    self.assertLessEqual(policy["score"], bound["ceiling"])
                    self.assertEqual(bound["threshold"], policy["threshold"])


class ValuationEvidence(TestCase):
    def test_exact_close_and_growth_binding(self):
        from issuer_tasks import audit_valuation
        years = [dict(period_end=str(2020+i)+"-12-31", accession=str(i),
                      eps=v, revenue=100*v) for i,v in enumerate((1, 1.2, 1.44, 1.728))]
        profile = dict(eps=1.728, eps_growth=20, sales_growth=20, stability=6)
        info = dict(annual_history=years, latest=years[-1], category="FAST_GROWER")
        mark = dict(close=17.28, currency="USD", revision=2, date="2024-06-07", observed_at="2024-06-08")
        row = dict(price_date=mark["date"], market_observed_at=mark["observed_at"], revision=2,
                   score=58.3333, peg=0.5, failed_rules=[], missing_metrics=[])
        result = audit_valuation(profile, info, row, mark)
        self.assertAlmostEqual(result["pe"], 10)
        self.assertEqual(round(sum(result["components"].values()), 4), row["score"])
        self.assertFalse(result["paper_eligible"])
        for drift in (dict(revision=1), dict(currency="EUR"), dict(close=17.29)):
            with self.assertRaises(ValueError):
                audit_valuation(profile, info, row, mark | drift)
        with self.assertRaises(ValueError):
            audit_valuation(profile, info, row | {"score": 70}, mark)
