"""Transform supplied SEC Company Facts into an explicitly uncertified screen."""
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite

from lynchgrowth import evaluate_history
from mkd_observations import observed_history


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
        currency, as_of = payload["currency"], payload["as_of"]
        companyfacts = payload["companyfacts"]
        cutoff = date.fromisoformat(as_of)
        if cutoff.isoformat() != as_of or cutoff > datetime.now(timezone.utc).date():
            raise ValueError("invalid evaluation date")
        instrument_id = payload.get("mkd_instrument_id")
        if instrument_id:
            now = datetime.now(timezone.utc)
            observed_at = min(now, datetime.combine(cutoff, time.max, timezone.utc))
            doc = observed_history(
                instrument_id, currency=currency, start=cutoff-timedelta(days=10),
                end=cutoff-timedelta(days=1), as_of=observed_at,
            )
            if not doc["items"]:
                raise ValueError("No MKD observation in the ten days before the cutoff")
            row = doc["items"][-1]
            price = float(row["close"])
            valuation_date = row["date"]
            price_evidence = {"price_source": "MKD_OBSERVED", "price_date": valuation_date,
                              "price_quality": row["quality_status"],
                              "price_provider": row.get("provider"),
                              "price_published_at": row.get("published_at"),
                              "price_first_available_at": row.get("first_available_at"),
                              "price_observed_at": row["observed_at"],
                              "mkd_instrument_id": doc["instrument_id"]}
        else:
            price = payload["price"]
            valuation_date = as_of
            price_evidence = {"price_source": "USER_SUPPLIED"}
        # SEC Company Facts exposes filing dates, not intraday times. Exclude
        # filings made on the valuation date to avoid after-close look-ahead.
        fundamentals_as_of = (date.fromisoformat(valuation_date) - timedelta(days=1)).isoformat()
        rows = sec_annual_eps(companyfacts, currency, fundamentals_as_of)
        result = evaluate_history(price, currency, valuation_date, rows)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("invalid or missing request field") from exc
    # A transparent, deliberately narrow PEG score; no investment recommendation.
    peg = result.get("peg")
    score = None if peg is None else round(100 * (1 - min(peg, 2) / 2))
    return {**result, **price_evidence, "requested_as_of": as_of,
            "fundamentals_as_of": fundamentals_as_of,
            "score": score, "score_method": "PEG: 100 at 0, 50 at 1, 0 at 2 or above",
            "source": "SEC Company Facts (user supplied)", "entity_name": companyfacts.get("entityName"),
            "cik": companyfacts.get("cik"), "annual_eps": rows,
            "certified": False, "paper_eligible": False,
            "disclaimer": "Research only; unverified data, not investment advice."}
