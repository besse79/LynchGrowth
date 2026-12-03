"""Transform supplied SEC Company Facts into an explicitly uncertified screen."""
from datetime import date
from math import isfinite

from lynchgrowth import evaluate_history


def sec_annual_eps(companyfacts, currency, as_of):
    """Select diluted annual EPS from 10-K filings known at the cutoff.

    Restatements replace earlier values only once their filing is known. A fiscal
    year must cover roughly twelve months; quarterly and instant facts are ignored.
    """
    if currency not in ("USD", "EUR"):
        raise ValueError("unsupported currency")
    cutoff = date.fromisoformat(as_of)
    if cutoff.isoformat() != as_of or cutoff > date.today():
        raise ValueError("invalid evaluation date")
    try:
        facts = companyfacts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"].get(currency + "/shares", [])
    except (KeyError, TypeError, AttributeError):
        raise ValueError("SEC diluted EPS facts are missing") from None
    if not isinstance(facts, list):
        raise ValueError("invalid SEC EPS facts")
    selected = {}
    for fact in facts:
        if not isinstance(fact, dict) or fact.get("form") not in ("10-K", "10-K/A") or fact.get("fp") != "FY":
            continue
        try:
            start = date.fromisoformat(fact["start"])
            end = date.fromisoformat(fact["end"])
            filed = date.fromisoformat(fact["filed"])
            value = fact["val"]
        except (KeyError, TypeError, ValueError):
            continue
        if not 330 <= (end - start).days <= 400 or filed < end or filed > cutoff or end > cutoff:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            continue
        previous = selected.get(end)
        if previous is None or filed > previous[0]:
            selected[end] = (filed, value)
        elif filed == previous[0] and value != previous[1]:
            raise ValueError("conflicting SEC EPS facts on same filing date")
    return [{"period_end": end.isoformat(), "published": filed.isoformat(),
             "currency": currency, "eps": value}
            for end, (filed, value) in sorted(selected.items())]


def screen(payload):
    if not isinstance(payload, dict):
        raise ValueError("request must be an object")
    try:
        currency, as_of, price = payload["currency"], payload["as_of"], payload["price"]
        companyfacts = payload["companyfacts"]
        rows = sec_annual_eps(companyfacts, currency, as_of)
        result = evaluate_history(price, currency, as_of, rows)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("invalid or missing request field") from exc
    # A transparent, deliberately narrow PEG score; no investment recommendation.
    peg = result.get("peg")
    score = None if peg is None else round(100 * (1 - min(peg, 2) / 2))
    return {**result, "score": score, "score_method": "PEG: 100 at 0, 50 at 1, 0 at 2 or above",
            "source": "SEC Company Facts (user supplied)", "entity_name": companyfacts.get("entityName"),
            "cik": companyfacts.get("cik"), "annual_eps": rows,
            "certified": False, "paper_eligible": False,
            "disclaimer": "Research only; unverified data, not investment advice."}
