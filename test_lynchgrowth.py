import unittest
from lynchgrowth import valuation

class ValuationTests(unittest.TestCase):
    def test_ratios(self):
        r = valuation(currency="EUR", price=30, eps=2, growth_pct=25, dividend_yield_pct=2)
        self.assertEqual(r["pe"], 15)
        self.assertAlmostEqual(r["peg"], .6)
        self.assertAlmostEqual(r["pegy"], 15/27)
        self.assertFalse(r["paper_eligible"])
    def test_currency(self):
        with self.assertRaises(ValueError):
            valuation(currency="GBP", price=30, eps=2, growth_pct=25)
    def test_negative_earnings(self):
        with self.assertRaises(ValueError):
            valuation(currency="USD", price=30, eps=-2, growth_pct=25)
    def test_nonfinite(self):
        with self.assertRaises(ValueError):
            valuation(currency="USD", price=float("nan"), eps=2, growth_pct=25)
