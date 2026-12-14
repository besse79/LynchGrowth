from category_inputs import annual_inputs
from unittest import TestCase

class CategoryTests(TestCase):
    def inputs(self, eps, gap=False):
        hist=[dict(eps=v,currency='USD',period_start=f'{y}-01-01',period_end=f'{y}-12-31',
                   provenance_complete=True,accession='file',filed='2026-03-01')
              for y,v in enumerate(eps,2021)]
        if gap:hist[2]['period_start']='2023-02-01'
        return annual_inputs(dict(latest=hist[-1],annual_history=hist,provenance_complete=True),
                             {'facts':{'us-gaap':{}}},'USD')

    def test_intervals_not_positive_count(self):
        self.assertEqual(self.inputs([1,2,1,2,3]),{'stable_eps_years':2})
        self.assertEqual(self.inputs([1,2,3,4,5]),{'stable_eps_years':4})
        self.assertEqual(self.inputs([1,2,3,4,5],True),{})

    def test_debt_components_same_filing_and_lower_bound(self):
        latest = dict(accession="file", filed="2026-03-01", period_end="2025-12-31")
        profile = dict(latest=latest, annual_history=[latest], provenance_complete=True)
        def values(**amounts):
            tags = {tag: {"units": {"USD": [
                dict(val=value, accn="file", end="2025-12-31", filed="2026-03-01", form="10-K")]}}
                    for tag, value in amounts.items()}
            return annual_inputs(profile, {"facts": {"us-gaap": tags}}, "USD")
        known = dict(StockholdersEquity=100, LongTermDebtCurrent=5, LongTermDebtNoncurrent=60)
        partial = values(**known)
        self.assertNotIn("debt_to_equity", partial)
        self.assertEqual(partial["leverage_blocker"]["minimum_ratio"], .60)
        self.assertEqual(values(**known, ShortTermBorrowings=10)["debt_to_equity"], .75)
        self.assertNotIn("debt_to_equity", values(**known, ShortTermBorrowings=10, LongTermDebt=50))
        self.assertNotIn("debt_to_equity", values(**known, DebtLongtermAndShorttermCombinedAmount=50))
