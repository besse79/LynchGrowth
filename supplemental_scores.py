"""Append-only research observations from closed LynchGrowth matrices. No order path."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from math import isclose, isfinite

from issuer_job import _read, _utc
from issuer_tasks import facts
from category_inputs import annual_inputs
from lynch_strategy import score_category
from research import lynch_profile


def quarterly_distribution(document, annual):
    """Only four non-overlapping fiscal quarters in the exact annual filing."""
    totals = {}
    for kind in ("Declared", "CashPaid"):
        concept = "CommonStockDividendsPerShare" + kind
        rows = document["facts"]["us-gaap"].get(concept, {}).get("units", {}).get("USD/shares", [])
        quarters = {}
        for r in rows:
            if (r.get("accn") != annual["accession"] or r.get("filed") != annual["filed"]
                    or r.get("form") not in {"10-K", "10-K/A"}):
                continue
            start, end = date.fromisoformat(r["start"]), date.fromisoformat(r["end"])
            if str(start) < annual["period_start"] or str(end) > annual["period_end"]:
                continue
            value = r["val"]
            if (type(value) not in (int, float) or not isfinite(value) or value < 0
                    or not 75 <= (end-start).days <= 104):
                return None
            if (start, end) in quarters and quarters[start, end] != value:
                return None
            quarters[start, end] = value
        if not quarters:
            continue
        days = sorted(quarters)
        if (len(days) != 4 or str(days[0][0]) != annual["period_start"]
                or str(days[-1][1]) != annual["period_end"]
                or any(right[0] - left[1] != timedelta(days=1)
                       for left, right in zip(days, days[1:]))):
            return None
        totals[kind] = sum(Decimal(str(v)) for v in quarters.values())
    if len(set(totals.values())) != 1:
        return None
    return dict(concepts=sorted(totals), annual_usd=float(next(iter(totals.values()))))


# Manually checked notes, exact document pins. USD carrying values only.
NOTES = {
    # Note 7. Total outstanding at June 30, corroborated by LongTermDebt.
    "JKHY": (779152, "0000779152-26-000067", "jkhy-20260630.htm",
             "90d134b1579bd29fdc3c19f32bdd6facd596b31cf7a0e4d98d83f716bb2e05d7",
             40_000_000, "LongTermDebt", 40_000_000),
    # Note 5. All outstanding notes less unamortized discount and issuance costs.
    "CDNS": (813672, "0000813672-26-000016", "cdns-20251231.htm",
             "40d236db85a3f7f9739e248aebba6153050a9082f6652defee70d404b537ac37",
             2_500_000_000 - 19_850_000, None, None),
    # Five notes, long-term debt table. Require explicit nil short borrowings.
    "CME": (1156375, "0001156375-26-000009", "cme-20251231.htm",
            "0436d1539057fe571e69ce37dea095126498f7bf25cdbce4a0ad3d227c179294",
            498_900_000 + 742_100_000 + 744_600_000 + 744_600_000 + 692_100_000,
            "ShortTermBorrowings", 0),
}


def _source(folder, name, url, now):
    raw = _read(folder / name, 20_000_000)
    receipt = json.loads(_read(folder / (name + ".receipt"), 2048))
    if (receipt["url"] != url or receipt["sha"] != hashlib.sha256(raw).hexdigest()
            or _utc(receipt["seen"]) > now):
        raise ValueError("unverified supplementary filing")
    return raw, receipt


def debt(folder, symbol, doc, annual, now):
    cik, acc, file, digest, amount, tag, required = NOTES[symbol]
    if (int(doc["cik"]) != cik or annual["accession"] != acc or annual.get("equity_usd", 0) <= 0):
        return None
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{file}"
    _, receipt = _source(folder, symbol+".html", url, now)
    if receipt["sha"] != digest or _utc(receipt["seen"]).date() < date.fromisoformat(annual["filed"]):
        raise ValueError("unreviewed note")
    if tag:
        rows = doc["facts"]["us-gaap"][tag]["units"]["USD"]
        values = [r["val"] for r in rows if r.get("accn") == acc and r.get("end") == annual["period_end"]
                  and r.get("filed") == annual["filed"] and not r.get("start") and r.get("form") == "10-K"]
        if not values or any(type(v) not in (int, float) or v != required for v in values):
            raise ValueError("inconsistent debt note")
    return dict(usd=amount, receipt=receipt, equity_usd=annual["equity_usd"])


def stability(folder, doc, price_day, now):
    cik = int(doc["cik"])
    prefix = f"CIK{cik:010d}"
    url = "https://data.sec.gov/submissions/"
    raw, receipt = _source(folder, "META.json", url + prefix + ".json", now)
    filings = json.loads(raw)
    if int(filings["cik"]) != cik:
        raise ValueError("issuer changed")
    sheets = [filings["filings"]["recent"]]
    receipts = [receipt]
    for part in filings["filings"]["files"]:
        name = part["name"]
        if not re.fullmatch(prefix + r"-submissions-[0-9]{3}\.json", name):
            raise ValueError("unmatched history")
        body, receipt = _source(folder, name, url+name, now)
        sheets.append(json.loads(body))
        receipts.append(receipt)
    accepted = {}
    for sheet, receipt in zip(sheets, receipts, strict=True):
        for acc, form, filed, timestamp in zip(*(sheet[k] for k in (
                "accessionNumber", "form", "filingDate", "acceptanceDateTime")), strict=True):
            if form in ("10-K", "10-K/A"):
                if acc in accepted or _utc(timestamp) > _utc(receipt["seen"]):
                    raise ValueError("invalid annual filing")
                accepted[acc] = (filed, _utc(timestamp).date().isoformat())
    info = lynch_profile(doc, "USD", str(date.fromisoformat(price_day)-timedelta(days=1)))
    tail = []
    for period in reversed(info["annual_history"]):
        acc = period["accession"]
        if acc not in accepted or accepted[acc][0] != period["filed"] or accepted[acc][1] >= price_day:
            break
        tail.append(period)
    if len(tail) < 5:
        return None
    extra = annual_inputs(dict(info, annual_history=tail[::-1]), doc, "USD")
    if "stable_eps_years" in extra:
        return dict(years=extra["stable_eps_years"], periods=len(tail), receipts=receipts)


def enrich(row, doc, folder, now):
    """Return a separate observation. Never backdate a new filing to the old close."""
    if row["paper_eligible"] is not False or row["score"] is not None:
        raise ValueError("expected an incomplete research row")
    review = row["review"]
    annual = review["annual_facts"]
    valuation = review["valuation"]
    metrics = dict(valuation["metrics"])
    if (not isclose(valuation["close_usd"]/annual["diluted_eps_usd"], valuation["pe"])
            or not isclose(valuation["pe"]/metrics["eps_growth_pct"], row["peg"])
            or annual["filed"] >= row["price_date"]):
        raise ValueError("stale valuation")
    symbol = row["symbol"]
    evidence = {}
    for key in row["missing_metrics"]:
        if metrics.get(key) is not None:
            raise ValueError("metric already present")
        if key == "dividend_yield_pct":
            r = quarterly_distribution(doc, annual)
            if r:
                metrics[key] = 100*r["annual_usd"]/valuation["close_usd"]
                evidence[key] = r
        elif key == "debt_to_equity" and symbol in NOTES:
            r = debt(folder, symbol, doc, annual, now)
            if r:
                metrics[key] = r["usd"]/r["equity_usd"]
                evidence[key] = r
        elif key == "stable_eps_years" and symbol == "META":
            r = stability(folder, doc, row["price_date"], now)
            if r:
                metrics[key] = r["years"]
                evidence[key] = r
    if evidence:
        scored = score_category(row["category"].lower(), metrics)
        return dict(symbol=symbol, filing=annual["accession"], price_date=row["price_date"],
                    inputs=evidence, metrics=metrics, score=scored["score"],
                    threshold=scored["threshold"], failed_rules=scored.get("failed_rules", []),
                    missing=scored.get("missing_metrics", []), paper_eligible=False)


def generate(matrix_path, inbox, folder, now):
    raw = _read(matrix_path, 8_000_000)
    digest = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)
    if (matrix_path.stem != digest or data["paper_eligible"] is not False or _utc(data["as_of"]) > now):
        raise ValueError("unverified private matrix")
    lookup = {}
    for file in inbox.glob("*/*.receipt"):
        if file.stem.isdigit() and not file.parent.is_symlink():
            record = json.loads(_read(file, 2048))
            lookup[record["sha256"]] = int(file.stem)
    output = {}
    for key, row in data["rows"].items():
        if not row.get("missing_metrics"):
            continue
        digest_key = row["review"]["digest"]
        doc = facts(inbox, dict(cik=lookup[digest_key], observed=row["facts_observed_at"],
                                source_sha256=digest_key))
        result = enrich(row, doc, folder, now)
        if result:
            output[key] = result
    return dict(matrix=digest, observations=output, paper_eligible=False, execution_authorized=False,
                scope="retrospective_research_only", original_close=data["as_of"])


if __name__ == "__main__":
    import sys
    matrix, inbox, folder = map(Path, sys.argv[1:])
    print(json.dumps(generate(matrix, inbox, folder, datetime.now(timezone.utc)), sort_keys=True,
                     allow_nan=False))
