import unittest
from lynchgrowth import evaluate_history

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.rows = [{"period_end": f"{y}-12-31", "published": f"{y+1}-02-01",
                      "currency": "USD", "eps": 2 * 1.2**(y-2021)}
                     for y in range(2021, 2025)]

    def test_growth(self):
        r = evaluate_history(50, "USD", "2025-03-01", self.rows)
        self.assertAlmostEqual(r["growth_pct"], 20)
        self.assertFalse(r["paper_eligible"])

    def test_future(self):
        self.assertEqual(evaluate_history(50, "USD", "2025-01-01", self.rows)["status"], "INSUFFICIENT_HISTORY")

    def test_currency(self):
        with self.assertRaises(ValueError):
            evaluate_history(50, "GBP", "2025-03-01", self.rows)

    def test_conflict(self):
        with self.assertRaises(ValueError):
            evaluate_history(50, "USD", "2025-03-01", self.rows + [{**self.rows[0], "eps": 99}])
