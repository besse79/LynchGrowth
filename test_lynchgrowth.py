import unittest
from lynchgrowth import evaluate

class TestPEG(unittest.TestCase):
    def test_ratio(self):
        r = evaluate(100, 5, 20)
        self.assertEqual(r["peg"], 1)
        self.assertTrue(r["screen_pass"])
        self.assertFalse(r["paper_eligible"])

    def test_negative_growth(self):
        self.assertIsNone(evaluate(100, 5, -2)["peg"])

    def test_invalid(self):
        for v in (float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                evaluate(v, 5, 20)

    def test_expensive(self):
        self.assertFalse(evaluate(100, 5, 10)["screen_pass"])
