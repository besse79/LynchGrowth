"""Descriptive latest-filing coverage from a digest-bound SEC archive.

Independent of four-year EPS availability. Never supplies scoring inputs.
"""
from collections import Counter
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import gzip
import io
import json
import re

from category_inputs import annual_inputs, profitability
from chronological import _instant
from research import _annual_provenance_facts, _LYNCH_REVENUE_TAGS, _SEC_ACCESSION
from research_results import _read

CASH = "NetCashProvidedByUsedInOperatingActivities"
CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"
INCOME = "NetIncomeLoss"
OPERATING = "OperatingIncomeLoss"
FLOWS = (CASH, CAPEX, INCOME, OPERATING) + _LYNCH_REVENUE_TAGS


def filing(chunk, decision):
    """Use one unamended annual report accepted strictly before the UTC session."""
    cik = chunk["cik"]
    receipt = chunk["facts"]
    observed = _instant(receipt["observed_at"])
    if (type(cik) is not int or not 1 <= cik < 10**10 or str(cik) != receipt["cik"]
            or receipt["url"] != f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
            or observed > datetime.now(timezone.utc)
            or not all(re.fullmatch("[0-9a-f]{64}", s) for s in (receipt["sha256"], chunk["submissions"]))):
        raise ValueError("invalid SEC identity or receipt")
    records = []
    for accession, info in chunk["timeline"].items():
        if info["form"] not in ("10-K", "10-K/A"):
            continue
        accepted = _instant(info["accepted"])
        filed = date.fromisoformat(info["day"])
        if max(filed, accepted.date()) < decision and accepted <= observed:
            records.append((accepted, accession, filed, info["form"]))
    result = dict(cik=cik, ratios={}, facts_observed_at=observed.isoformat(),
                  late_receipt=observed.date() >= decision, paper_eligible=False)
    if not records:
        return dict(result, reason="NO_PRIOR_REPORT")
    records.sort()
    accepted, acc, filed, form = records[-1]
    if (not _SEC_ACCESSION.fullmatch(acc) or form != "10-K"
            or len(records) > 1 and records[-2][0] == accepted):
        return dict(result, reason="AMENDED_OR_AMBIGUOUS")
    tags, periods = {}, set()
    for tax, tag, unit, start, end, when, ref, values, flags in chunk["rows"]:
        if ref != acc or tax != "us-gaap" or unit != "USD":
            continue
        if _instant(when) != accepted or not values:
            return dict(result, reason="UNRESOLVED_SOURCE")
        if start and tag in FLOWS:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
            if 330 <= (last - first).days <= 400 and last <= filed:
                periods.add((first, last))
        rows = tags.setdefault(tag, {"units": {"USD": []}})["units"]["USD"]
        rows.extend(dict(val=v, start=start, end=end, filed=str(filed), form=form, accn=acc)
                    for v in ([None] if flags else values))
    if not periods:
        return dict(result, reason="MISSING_PERIOD")
    end = max(p[1] for p in periods)
    current = [p for p in periods if p[1] == end]
    if len(current) != 1 or (filed-end).days >= 330:
        return dict(result, reason="AMBIGUOUS_OR_STALE_PERIOD")
    period, = current
    doc = {"facts": {"us-gaap": tags}}
    def amount(*concepts):
        return _annual_provenance_facts(doc, concepts, "USD", filed).get(period, {}).get("value")
    latest = dict(period_start=str(period[0]), period_end=str(end), filed=str(filed),
                  currency="USD", provenance_complete=True, accession=acc,
                  revenue=amount(*_LYNCH_REVENUE_TAGS))
    profile = dict(latest=latest, annual_history=[latest], provenance_complete=True)
    ratios = profitability(profile, doc, "USD").get("ratios", {})
    # Conflicting or corrected comparative facts do not invalidate unrelated
    # periods. Poison the affected concept and suppress competing debt totals.
    debt_tags = ("DebtLongtermAndShorttermCombinedAmount", "DebtCurrent", "LongTermDebt",
                 "LongTermDebtCurrent", "LongTermDebtNoncurrent", "ShortTermBorrowings")
    conflict = any(r["val"] is None for tag in debt_tags
                   for r in tags.get(tag, {}).get("units", {}).get("USD", [])
                   if not r["start"] and r["end"] == str(end))
    debt = {} if conflict else annual_inputs(profile, doc, "USD")
    if "debt_to_equity" in debt:
        ratios["debt_to_equity"] = debt["debt_to_equity"]
    cash, capex = amount(CASH), amount(CAPEX)
    if cash is not None and capex is not None and capex >= 0:
        result["operating_cash_less_capex_usd"] = cash - capex
        if (latest["revenue"] or 0) > 0:
            ratios["cash_less_capex_margin"] = (cash - capex) / latest["revenue"]
    return dict(result, reason="REVIEWED", accession=acc, accepted_at=accepted.isoformat(),
                end=str(end), debt_floor_excluded="leverage_blocker" in debt, ratios=ratios)


def audit(index, digest, decision):
    if decision > datetime.now(timezone.utc).date():
        raise ValueError("future decision")
    raw = _read(index, 4_000_000)
    if sha256(raw).hexdigest() != digest:
        raise ValueError("invalid archive index")
    rows = []
    folder = index.parent / "private"
    if folder.is_symlink():
        raise ValueError("unsafe archive folder")
    for cik, (stem, expected) in json.loads(raw)["chunks"].items():
        if not re.fullmatch("[0-9a-f]{64}", stem):
            raise ValueError("invalid archive path")
        data = _read(folder / (stem + ".gz"), 4_000_000)
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
            payload = handle.read(16_000_001)
        if len(payload) > 16_000_000 or sha256(payload).hexdigest() != expected:
            raise ValueError("invalid issuer digest")
        row = filing(json.loads(payload), decision)
        if str(row["cik"]) != cik:
            raise ValueError("issuer mismatch")
        rows.append(row)
    if not rows:
        raise ValueError("empty archive")
    return dict(decision=str(decision), index_sha256=digest, issuers=len(rows),
                reasons=Counter(r["reason"] for r in rows),
                coverage=Counter(key for r in rows for key in r["ratios"]),
                late_receipts=sum(r["late_receipt"] for r in rows),
                cash_less_capex=sum("operating_cash_less_capex_usd" in r for r in rows),
                debt_floor_excluded=sum(r.get("debt_floor_excluded", False) for r in rows),
                rows=rows, information_set="PUBLICATION_SENSITIVITY", certified=False,
                paper_eligible=False)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--decision", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.index, args.sha256, args.decision), allow_nan=False, sort_keys=True))
