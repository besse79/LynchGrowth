"""Research-only Lynch valuation; no order execution."""
from math import isfinite

def valuation(*, currency, price, eps, growth_pct, dividend_yield_pct=0):
    if currency not in ("EUR", "USD"):
        raise ValueError("unsupported currency")
    values = (price, eps, growth_pct, dividend_yield_pct)
    if any(type(x) not in (int, float) or not isfinite(x) for x in values):
        raise ValueError("finite numeric inputs required")
    if min(price, eps, growth_pct) <= 0 or dividend_yield_pct < 0:
        raise ValueError("positive price, earnings and growth required")
    pe = price / eps
    peg = pe / growth_pct
    pegy = pe / (growth_pct + dividend_yield_pct)
    if not all(isfinite(x) for x in (pe, peg, pegy)):
        raise ValueError("nonfinite valuation")
    return {"currency": currency, "pe": pe, "peg": peg, "pegy": pegy,
            "mode": "RESEARCH_ONLY", "paper_eligible": False}
