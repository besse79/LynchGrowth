"""Conservative annual evidence, kept separate from counts of profitable years."""
from datetime import date
from math import isfinite


def annual_inputs(profile, companyfacts, currency):
    facts = {}
    history = profile.get('annual_history', [])
    latest = profile.get('latest')
    if not latest or not history or latest != history[-1] or not profile.get('provenance_complete'):
        return facts
    # Each non-declining annual comparison needs two positive, contiguous filings.
    # A 4-year series provides only three comparisons.
    pairs = []
    for left, right in reversed(list(zip(history, history[1:]))):
        if not (left.get('provenance_complete') and right.get('provenance_complete')
                and left['currency'] == right['currency'] == currency
                and (date.fromisoformat(right['period_start']) -
                     date.fromisoformat(left['period_end'])).days == 1
                and 330 <= (date.fromisoformat(right['period_end']) -
                            date.fromisoformat(left['period_end'])).days <= 400):
            break
        pairs.append((left['eps'], right['eps']))
    if len(pairs) >= 4:
        stable = 0
        for before, after in pairs:
            if not 0 < before <= after:
                break
            stable += 1
        facts['stable_eps_years'] = stable

    def value(tag):
        values = [r.get('val') for r in companyfacts['facts']['us-gaap'].get(tag, {})
                  .get('units', {}).get(currency, []) if r.get('accn') == latest['accession']
                  and r.get('form') in ('10-K', '10-K/A') and r.get('filed') == latest['filed']
                  and not r.get('start') and r.get('end') == latest['period_end']]
        if values and all(type(v) in (float, int) and isfinite(v) and v >= 0 and
                          v == values[0] for v in values):
            return values[0]

    equity = value('StockholdersEquity')
    if not equity:
        return facts
    options = []
    for tags in [('DebtLongtermAndShorttermCombinedAmount',),
                 ('DebtCurrent', 'LongTermDebtNoncurrent'),
                 ('ShortTermBorrowings', 'LongTermDebt')]:
        amounts = [value(t) for t in tags]
        if None not in amounts:
            options.append((sum(amounts), tags))
    # Validate that the selected total cannot be below a disclosed component.
    # No assumption of zero for unreported short-term debt.
    long_total = value("LongTermDebt")
    current = value("LongTermDebtCurrent")
    noncurrent = value("LongTermDebtNoncurrent")
    short = value("ShortTermBorrowings")
    if current is not None and noncurrent is not None:
        if long_total is not None and current + noncurrent != long_total:
            return facts
        if short is not None:
            options.append((short + current + noncurrent,
                            ("ShortTermBorrowings", "LongTermDebtCurrent", "LongTermDebtNoncurrent")))
    known = [(value(tag), tag) for tag in
             ("LongTermDebt", "LongTermDebtCurrent", "LongTermDebtNoncurrent",
              "ShortTermBorrowings", "DebtCurrent")]
    floor, tag = max(((v, tag) for v, tag in known if v is not None), default=(0, None))
    if options and min(v for v, _ in options) < floor:
        return facts
    if not options and floor > equity * 0.5:
        facts["leverage_blocker"] = {
            "reason": "DISCLOSED_DEBT_COMPONENT_EXCEEDS_HALF_EQUITY",
            "minimum_ratio": floor / equity, "tag": tag, "amount": floor, "equity": equity,
            "currency": currency, "filed": latest["filed"],
            "accession": latest["accession"], "end": latest["period_end"]}
    if options and len({v for v, _ in options}) == 1:
        debt, tags = options[0]
        facts.update(debt_to_equity=debt / equity, debt_evidence={
            'tags': list(tags), 'debt': debt, 'equity': equity, 'currency': currency,
            'filed': latest['filed'], 'accession': latest['accession'], 'end': latest['period_end']})
    return facts


def profitability(profile, companyfacts, currency):
    """Descriptive ratios from the selected annual filing only, never a score input."""
    try:
        return _profitability(profile, companyfacts, currency)
    except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
        return {}


def _profitability(profile, companyfacts, currency):
    latest = profile.get("latest")
    if (currency not in ("EUR", "USD") or not latest or latest.get("currency") != currency
            or latest.get("provenance_complete") is not True or not latest.get("accession")):
        return {}
    first = date.fromisoformat(latest["period_start"])
    end = date.fromisoformat(latest["period_end"])
    if not 330 <= (end - first).days <= 400 or date.fromisoformat(latest["filed"]) < end:
        return {}
    from datetime import timedelta
    facts = companyfacts["facts"]["us-gaap"]
    def value(tag, instant=None):
        rows = facts.get(tag, {}).get("units", {}).get(currency, [])
        matches = [r.get("val") for r in rows if r.get("accn") == latest["accession"]
                   and r.get("filed") == latest["filed"] and r.get("form") in ("10-K", "10-K/A")
                   and r.get("end") == (instant or latest["period_end"])
                   and (not r.get("start") if instant else r.get("start") == latest["period_start"])]
        if matches and all(type(v) in (float, int) and isfinite(v) and v == matches[0]
                           for v in matches):
            return matches[0]
    sales = latest.get("revenue")
    ratios = {}
    def ratio(key, numerator, denominator):
        if (type(numerator) in (int, float) and type(denominator) in (int, float)
                and denominator > 0 and isfinite(denominator) and isfinite(numerator / denominator)):
            ratios[key] = numerator / denominator
    income = value("NetIncomeLoss")
    ratio("net_margin", income, sales)
    ratio("operating_margin", value("OperatingIncomeLoss"), sales)
    ratio("cash_conversion", value("NetCashProvidedByUsedInOperatingActivities"), income)
    start_equity = value("StockholdersEquity", (first-timedelta(days=1)).isoformat())
    end_equity = value("StockholdersEquity", latest["period_end"])
    if start_equity and end_equity and min(start_equity, end_equity) > 0:
        ratio("roe", income, (start_equity + end_equity) / 2)
    if not ratios:
        return {}
    return {"ratios": ratios, "currency": currency, "accession": latest["accession"],
            "filed": latest["filed"], "end": latest["period_end"], "paper_eligible": False}
