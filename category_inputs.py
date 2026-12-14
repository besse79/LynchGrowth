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
