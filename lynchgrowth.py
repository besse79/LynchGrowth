"""Research-only Peter Lynch PEG screening; growth is expressed in percent."""
from math import isfinite

def evaluate(price: float, eps: float, growth_pct: float) -> dict:
    values = (price, eps, growth_pct)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) for v in values):
        raise ValueError("finite numeric inputs required")
    if min(values) <= 0:
        return {"status": "NOT_ELIGIBLE", "peg": None, "paper_eligible": False}
    pe = price / eps
    peg = pe / growth_pct
    if not isfinite(pe) or not isfinite(peg):
        raise ValueError("ratio overflow")
    return {"status": "RESEARCH_ONLY", "pe": pe, "peg": peg,
            "screen_pass": peg <= 1, "paper_eligible": False}
