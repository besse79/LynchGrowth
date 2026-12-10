"""Transform supplied SEC Company Facts into an explicitly uncertified screen."""
from datetime import date, datetime, time, timedelta, timezone
from math import expm1, isfinite, log
import re

from lynchgrowth import evaluate_history
from mkd_observations import observed_history

_LYNCH_REVENUE_TAGS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "Revenues",
)
_LYNCH_DIVIDEND_TAGS = (
    "CommonStockDividendsPerShareDeclared",
    "CommonStockDividendsPerShareCashPaid",
)
_LYNCH_FORMS = {"10-K", "10-K/A"}
_SEC_ACCESSION = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")


def _annual_provenance_facts(companyfacts, tags, unit, cutoff):
    """Select latest annual facts per fiscal period; preserve ambiguity."""
    facts = companyfacts.get("facts", {}).get("us-gaap", {})
    grouped = {}
    for tag in tags:
        entries = facts.get(tag, {}).get("units", {}).get(unit, [])
        if not isinstance(entries, list):
            raise ValueError("invalid SEC fact units")
        for row in entries:
            if not isinstance(row, dict):
                raise ValueError("invalid SEC fact row")
            if row.get("form") not in _LYNCH_FORMS:
                continue
            try:
                start = date.fromisoformat(row["start"])
                end = date.fromisoformat(row["end"])
                filed = date.fromisoformat(row["filed"])
            except (KeyError, TypeError, ValueError):
                continue
            if not 330 <= (end-start).days <= 400 or filed < end or filed > cutoff or end > cutoff:
                continue
            accession = row.get("accn")
            if not isinstance(accession, str) or not _SEC_ACCESSION.fullmatch(accession):
                accession = None
            value = row.get("val")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                value = None
            grouped.setdefault((start, end), []).append((filed, accession, value, tag))
    selected = {}
    for period, rows in grouped.items():
        filed = max(row[0] for row in rows)
        latest = [row for row in rows if row[0] == filed]
        accessions = {row[1] for row in latest}
        values = {row[2] for row in latest}
        if len(accessions) != 1 or None in accessions or len(values) != 1 or None in values:
            selected[period] = {"status": "UNRESOLVED", "filed": filed}
        else:
            selected[period] = {"status": "AVAILABLE", "filed": filed,
                                "accession": next(iter(accessions)), "value": next(iter(values)),
                                "tags": sorted({row[3] for row in latest})}
    return selected


def lynch_profile(companyfacts, currency, as_of):
    """Classify long-term growth from same-filing EPS/revenue facts only.

    The result is a research description. It does not emit a buy/sell signal,
    and cannot make an instrument PAPER eligible.
    """
    if not isinstance(companyfacts, dict) or not isinstance(companyfacts.get("facts"), dict):
        raise ValueError("invalid SEC Company Facts document")
    if currency not in ("USD", "EUR"):
        raise ValueError("unsupported currency")
    cutoff = date.fromisoformat(as_of)
    if cutoff.isoformat() != as_of or cutoff > datetime.now(timezone.utc).date():
        raise ValueError("invalid evaluation date")
    eps = _annual_provenance_facts(
        companyfacts, ("EarningsPerShareDiluted",), currency + "/shares", cutoff)
    revenue = _annual_provenance_facts(companyfacts, _LYNCH_REVENUE_TAGS, currency, cutoff)
    dividends = _annual_provenance_facts(
        companyfacts, _LYNCH_DIVIDEND_TAGS, currency + "/shares", cutoff)
    periods = sorted(set(eps) | set(revenue))
    matched = []
    for period in periods:
        e, r = eps.get(period), revenue.get(period)
        if (not e or not r or e["status"] != "AVAILABLE" or r["status"] != "AVAILABLE"
                or e["filed"] != r["filed"] or e["accession"] != r["accession"]):
            continue
        if r["value"] <= 0:
            continue
        matched.append({"period_start": period[0].isoformat(), "period_end": period[1].isoformat(),
                        "filed": e["filed"].isoformat(), "accession": e["accession"],
                        "eps": e["value"], "revenue": r["value"], "currency": currency,
                        "provenance_complete": True})
    newest_end = max((period[1] for period in periods), default=None)
    latest = matched[-1] if matched and matched[-1]["period_end"] == (newest_end.isoformat() if newest_end else None) else None
    latest_dividend = None
    if latest is not None:
        period_key = (date.fromisoformat(latest["period_start"]),
                      date.fromisoformat(latest["period_end"]))
        dividend = dividends.get(period_key)
        if (dividend and dividend.get("status") == "AVAILABLE"
                and dividend.get("filed") == date.fromisoformat(latest["filed"])
                and dividend.get("accession") == latest["accession"]):
            latest_dividend = dividend["value"]
    base = {"status": "UNRESOLVED", "category": None, "as_of": as_of,
            "source": "SEC_COMPANYFACTS", "periods": matched[-4:],
            "annual_history": matched, "latest": latest,
            "annual_dividend_per_share": latest_dividend,
            "provenance_complete": False, "paper_eligible": False,
            "signal_generated": False}
    if latest is None:
        return {**base, "reason": "LATEST_EPS_REVENUE_NOT_FROM_SAME_PROVENANCED_FILING"}
    if len(matched) < 4:
        return {**base, "latest": latest, "reason": "INSUFFICIENT_FOUR_YEAR_HISTORY"}
    rows = matched[-4:]
    if any((date.fromisoformat(b["period_start"]) - date.fromisoformat(a["period_end"])).days != 1
           or not 330 <= (date.fromisoformat(b["period_end"]) - date.fromisoformat(a["period_end"])).days <= 400
           for a, b in zip(rows, rows[1:])):
        return {**base, "latest": latest, "reason": "NONCONTIGUOUS_FISCAL_HISTORY"}
    eps_values = [row["eps"] for row in rows]
    revenue_values = [row["revenue"] for row in rows]
    # This observable fact-derived count is distinct from the strategy's
    # stable_eps_years metric. Positive EPS alone does not establish stability.
    consecutive_positive_eps_years = 0
    for index in range(len(matched) - 1, -1, -1):
        current = matched[index]
        if current["eps"] <= 0:
            break
        if index < len(matched) - 1:
            following = matched[index + 1]
            if (date.fromisoformat(following["period_start"])
                    - date.fromisoformat(current["period_end"])).days != 1:
                break
        consecutive_positive_eps_years += 1
    sign_changes = sum((a <= 0) != (b <= 0) for a, b in zip(eps_values, eps_values[1:]))
    def cagr(values):
        if values[0] <= 0 or values[-1] <= 0:
            return None
        try:
            value = expm1((log(values[-1]) - log(values[0])) / 3)
        except (OverflowError, ValueError):
            return None
        return value if isfinite(value) else None

    eps_growth = cagr(eps_values)
    revenue_growth = cagr(revenue_values)
    if sign_changes > 1:
        category = "CYCLICAL"
    elif eps_values[0] <= 0 < eps_values[-1] and sign_changes == 1:
        category = "TURNAROUND"
    elif all(value > 0 for value in eps_values) and eps_growth is not None and revenue_growth is not None:
        conservative_growth = min(eps_growth, revenue_growth)
        category = ("DECLINING" if conservative_growth < 0 else
                    "SLOW_GROWER" if conservative_growth < 0.10 else
                    "STALWART" if conservative_growth < 0.20 else "FAST_GROWER")
    else:
        category = "UNCLASSIFIED"
    consistency = sum(a < b and c < d for a, b, c, d in
                      zip(eps_values, eps_values[1:], revenue_values, revenue_values[1:]))
    return {**base, "status": "AVAILABLE", "category": category,
            "eps_cagr": eps_growth, "revenue_cagr": revenue_growth,
            "consecutive_positive_eps_years": consecutive_positive_eps_years,
            "growth_consistency_score": round(100 * consistency / 3),
            "score_method": "100 times the fraction of three annual intervals where both EPS and revenue increased; descriptive only",
            "periods": rows, "latest": latest, "provenance_complete": True,
            "reason": "RESEARCH_CLASSIFICATION_ONLY_NO_SIGNAL" if category != "UNCLASSIFIED"
            else "GROWTH_CATEGORY_NOT_RESOLVED"}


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


def screen(payload, *, market_reader=observed_history, clock=None):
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
            now = clock() if clock is not None else datetime.now(timezone.utc)
            observed_at = min(now, datetime.combine(cutoff, time.max, timezone.utc))
            doc = market_reader(
                instrument_id, currency=currency, start=cutoff-timedelta(days=10),
                end=cutoff-timedelta(days=1), as_of=observed_at,
            )
            if not doc["items"]:
                raise ValueError("No MKD observation in the ten days before the cutoff")
            row = doc["items"][-1]
            price = float(row["close"])
            valuation_date = row["date"]
            price_evidence = {"price_source": "MKD_OBSERVED", "price_date": valuation_date,
                              "price_observed_at": row["observed_at"],
                              "mkd_instrument_id": doc["instrument_id"]}
        else:
            price = payload["price"]
            valuation_date = as_of
            price_evidence = {"price_source": "USER_SUPPLIED"}
        price_day = date.fromisoformat(valuation_date)
        # Company Facts has filing dates but no publication times. Excluding
        # the full price session is conservative and prevents same-day lookahead.
        fundamentals_cutoff = price_day - timedelta(days=1)
        rows = sec_annual_eps(companyfacts, currency, fundamentals_cutoff.isoformat())
        result = evaluate_history(price, currency, valuation_date, rows)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("invalid or missing request field") from exc
    # A transparent, deliberately narrow PEG score; no investment recommendation.
    peg = result.get("peg")
    score = None if peg is None else round(100 * (1 - min(peg, 2) / 2))
    profile = lynch_profile(companyfacts, currency, fundamentals_cutoff.isoformat())
    return {**result, **price_evidence, "requested_as_of": as_of,
            "fundamentals_as_of": fundamentals_cutoff.isoformat(),
            "score": score, "score_method": "PEG: 100 at 0, 50 at 1, 0 at 2 or above",
            "source": "SEC Company Facts (user supplied)", "entity_name": companyfacts.get("entityName"),
            "cik": companyfacts.get("cik"), "annual_eps": rows,
            "lynch_profile": profile,
            "certified": False, "paper_eligible": False,
            "disclaimer": "Research only; unverified data, not investment advice."}
