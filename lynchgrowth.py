"""Research-only Peter Lynch PEG screening; growth is expressed in percent."""
from decimal import Decimal, localcontext
from math import isfinite, nextafter


def three_year_cagr(first, last):
    """Fraction, not percentage points. Preserve exact category boundaries."""
    if any(type(x) not in (int, float) or not isfinite(x) or x <= 0 for x in (first, last)):
        raise ValueError("positive growth endpoints required")
    with localcontext() as ctx:
        ctx.prec = 50
        left, right = Decimal(str(first)), Decimal(str(last))
        growth = float(ctx.power(right / left, Decimal(1) / 3) - 1)
        if not isfinite(growth):
            raise ValueError("growth overflow")
        # A rounded binary logarithm can turn exactly 5% into 5.000000000000016%.
        # Compare the source values directly, without relaxing any threshold.
        for pct in (0, 5, 15, 30):
            exact = left * (Decimal(100 + pct) / 100) ** 3
            threshold = pct / 100
            if right == exact:
                return threshold
            if right < exact and growth >= threshold:
                return nextafter(threshold, float("-inf"))
            if right > exact and growth <= threshold:
                return nextafter(threshold, float("inf"))
        return growth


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

class ConflictingAnnualEPS(ValueError):
    """Two published EPS amounts disagree for the same fiscal period."""


def evaluate_history(price, currency, as_of, annual_eps):
    """Use only annual EPS published by the evaluation date; no look-ahead."""
    from datetime import date
    if currency not in ("EUR", "USD"):
        raise ValueError("unsupported currency")
    cutoff = date.fromisoformat(as_of)
    if cutoff.isoformat() != as_of or cutoff > date.today():
        raise ValueError('invalid evaluation date')
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not isfinite(price) or price <= 0:
        raise ValueError('positive finite price required')
    known = {}
    for row in annual_eps:
        end = date.fromisoformat(row["period_end"])
        published = date.fromisoformat(row["published"])
        if published < end:
            raise ValueError("publication precedes period end")
        if published > cutoff or end > cutoff:
            continue
        if row["currency"] != currency:
            raise ValueError("EPS currency mismatch")
        eps = row["eps"]
        if isinstance(eps, bool) or not isinstance(eps, (int, float)) or not isfinite(eps):
            raise ValueError("invalid EPS")
        if end in known and known[end] != eps:
            raise ConflictingAnnualEPS("conflicting annual EPS")
        known[end] = eps
    years = sorted(known)
    if len(years) < 4:
        return {"status": "INSUFFICIENT_HISTORY", "paper_eligible": False}
    years = years[-4:]
    if any(not 330 <= (b-a).days <= 400 for a,b in zip(years, years[1:])):
        return {"status": "NONCONTIGUOUS_HISTORY", "paper_eligible": False}
    if any(known[y] <= 0 for y in years):
        return {"status": "NONPOSITIVE_EPS", "paper_eligible": False}
    growth = three_year_cagr(known[years[0]], known[years[-1]]) * 100
    return {**evaluate(price, known[years[-1]], growth), "growth_pct": growth,
            "currency": currency, "as_of": as_of, "period_end": years[-1].isoformat()}
