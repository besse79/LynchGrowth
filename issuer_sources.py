"""Fresh issuer evidence for descriptive coverage only."""
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import gzip
from hashlib import sha256
import io
import json
import re
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from category_inputs import annual_inputs
from issuer_job import _utc
from lynchgrowth import ConflictingAnnualEPS, evaluate_history
from research import lynch_profile, sec_annual_eps
from research_results import _read

UTC = timezone.utc
NASDAQ = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqtraded.txt"
CONSTITUENTS = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"


def listings(raw, delimiter, required):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=delimiter)
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("directory schema")
    symbols = {}
    for row in reader:
        key = row["Symbol"]
        if not key or key.startswith("File Creation Time"):
            continue
        if key in symbols:
            symbols[key] = {}  # ambiguous listings are never resolved by order
        else:
            symbols[key] = {k: row[k] for k in required}
    if not symbols:
        raise ValueError("empty directory")
    return symbols


def read_evidence(root, stem, now):
    if root.is_symlink() or stem.parent.is_symlink():
        raise ValueError("unexpected evidence directory")
    meta = json.loads(_read(stem, 2_000_000))
    receipt = _utc(meta["observed_at"])
    if (receipt.date() != now.date() or receipt > now or meta["paper_eligible"] is not False
            or meta["complete"] is not False):
        raise ValueError("stale archive or changed permissions")
    compressed = _read(stem.with_suffix(".json.gz"), 8_000_000)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        raw = stream.read(24_000_001)
    if len(raw) > 24_000_000 or sha256(raw).hexdigest() != meta["sha256"]:
        raise ValueError("archive digest mismatch")
    return meta, json.loads(raw)


def submission(root, market, now):
    cik = market["sec_ticker_matches"][0]["cik"]
    if type(cik) is not int or not 1 <= cik < 10**10:
        raise ValueError("invalid CIK")
    meta, doc = read_evidence(root, root / "issuer-alerts" / f"{cik}.json", now)
    expected = {k: market[k] for k in ("symbol", "mic", "instrument_id")}
    if (meta["provider"] != "SEC" or meta["cik"] != cik or int(doc["cik"]) != cik
            or meta["url"] != f"https://data.sec.gov/submissions/CIK{cik:010d}.json"
            or meta["issuer"] != doc["name"] or expected not in meta["reference_members"]
            or not re.fullmatch("[0-9a-f]{64}", meta["reference_sha256"])):
        raise ValueError("submission identity conflict")
    proof = {k: meta[k] for k in ("cik", "url", "observed_at", "sha256", "reference_sha256")}
    proof.update(name=doc["name"], tickers=doc["tickers"], exchanges=doc["exchanges"])
    return proof, doc["filings"]["recent"]


def quote(root, market, now, days):
    iid = str(UUID(market["instrument_id"]))
    meta, doc = read_evidence(root, root / (iid + ".json"), now)
    if any(meta[k] != market[k] for k in ("instrument_id", "symbol", "currency", "mic", "provider")):
        raise ValueError("quote identity conflict")
    url = urlsplit(meta["url"])
    params = parse_qs(url.query)
    if (meta["provider"] != "yahoo" or meta["quality"] != "staged_unverified"
            or meta["adjustment"] != "no additional adjustment"
            or url.scheme != "https" or url.netloc != "query1.finance.yahoo.com"
            or url.path != "/v8/finance/chart/" + market["symbol"]
            or params.get("interval") != ["1d"] or params.get("events") != ["div,splits,capitalGains"]
            or int(params["period2"][0]) - int(params["period1"][0]) < 550*86400
            or doc["chart"].get("error") is not None):
        raise ValueError("unverified split request")
    chart, = doc["chart"]["result"]
    m = chart["meta"]
    if (m["symbol"] != market["symbol"] or m["currency"] != "USD" or m["instrumentType"] != "EQUITY"
            or m["exchangeTimezoneName"] != "America/New_York"
            or m["exchangeName"] != {"XNYS": "NYQ", "XNAS": "NMS"}[market["mic"]]):
        raise ValueError("quote listing conflict")
    zone = ZoneInfo(m["exchangeTimezoneName"])
    stamps = chart["timestamp"]
    dates = [datetime.fromtimestamp(t, zone).date() for t in stamps]
    if (not days or dates != sorted(set(dates)) or dates[-len(days):] != days
            or stamps[-1] > _utc(meta["observed_at"]).timestamp()
            or not int(params["period1"][0]) <= stamps[0] <= stamps[-1] < int(params["period2"][0])):
        raise ValueError("stale or incomplete quote window")
    prices, = chart["indicators"]["quote"]
    if any(len(prices[k]) != len(stamps) for k in ("open", "high", "low", "close", "volume")):
        raise ValueError("quote shape mismatch")
    o, h, low, c, volume = (Decimal(str(prices[k][-1])) for k in ("open", "high", "low", "close", "volume"))
    if not 0 < low <= min(o, c) <= max(o, c) <= h or not h.is_finite() or not volume >= 0:
        raise ValueError("invalid quote")
    events = chart.get("events", {})
    splits = events.get("splits", {})
    recorded = [v for v in meta["events"] if v["kind"] == "splits"]
    if (not isinstance(splits, dict) or len(recorded) != len(splits)
            or any(splits.get(str(v["provider_key"])) != v["values"] for v in recorded)):
        raise ValueError("contradictory split evidence")
    clear = (not splits and not events.get("capitalGains")
             and not (set(events) - {"dividends", "splits", "capitalGains"}))
    return dict(instrument_id=iid, symbol=m["symbol"], currency="USD", mic=market["mic"],
                close=prices["close"][-1], day=days[-1].isoformat(), quality=meta["quality"],
                observed_at=meta["observed_at"], split_review_clear=clear,
                source_sha256=meta["sha256"], event_coverage_verified=False,
                window_start=dates[0].isoformat(), split_count=len(splits))


def profile(document, recent, q, cik, observed_at, digest, submission_at):
    """Match the actual SEC acceptance of every filing used by the profile."""
    # Company Facts can encode the same CIK as decimal text or the ten-digit SEC key.
    # Never coerce floats, booleans, other padding or a different issuer.
    reported = document.get("cik")
    if (type(cik) is not int or not 1 <= cik < 10**10
            or not ((type(reported) is int and reported == cik)
                    or (type(reported) is str and reported in (str(cik), f"{cik:010d}")))):
        raise ValueError("SEC company facts identity conflict")
    day = date.fromisoformat(q["day"])
    cutoff = (day - timedelta(days=1)).isoformat()
    result = dict(cik=cik, observed=observed_at, source_sha256=digest)
    description = lynch_profile(document, "USD", cutoff)
    result["profile_state"] = description["reason"]
    if description["status"] != "AVAILABLE" or description["category"] not in (
            "SLOW_GROWER", "STALWART", "FAST_GROWER"):
        return result
    try:
        eps = sec_annual_eps(document, "USD", cutoff)
    except ValueError:
        return dict(result, profile_state="UNRESOLVED_EPS")
    if ([(r["period_end"], r["accession"], r["eps"]) for r in eps[-4:]] !=
            [(r["period_end"], r["accession"], r["eps"]) for r in description["periods"]]):
        return dict(result, profile_state="PEG_PROFILE_FILING_MISMATCH")
    available = {}
    for acc, form, filed, timestamp in zip(*(recent[k] for k in (
            "accessionNumber", "form", "filingDate", "acceptanceDateTime")), strict=True):
        if form in ("10-K", "10-K/A"):
            if acc in available:
                raise ValueError("duplicate SEC accession")
            available[acc] = (filed, _utc(timestamp))
    verified = []
    for row in reversed(description["annual_history"]):
        match = available.get(row["accession"])
        if (not match or match[0] != row["filed"] or match[1].date() >= day
                or not match[1] <= _utc(submission_at) <= _utc(observed_at)):
            break
        verified.append(match[1])
    if len(verified) < 4:
        return dict(result, profile_state="SEC_ACCEPTANCE_UNPROVEN")
    # Earlier filings may no longer be present in SEC recent submissions.
    # Only use a consecutive tail whose actual acceptance was corroborated.
    history = description["annual_history"][-len(verified):]
    extra = annual_inputs(dict(description, annual_history=history), document, "USD")
    try:
        valuation = evaluate_history(q["close"], "USD", q["day"], eps)
    except ConflictingAnnualEPS:
        return dict(result, profile_state="CONFLICTING_ANNUAL_EPS")
    if valuation.get("peg") is None:
        return result
    latest = description["latest"]
    result.update(eps=latest["eps"], eps_acc=latest["accession"], eps_growth=valuation["growth_pct"],
                  sales_growth=100*description["revenue_cagr"], category=description["category"],
                  annual_dividend=description["annual_dividend_per_share"],
                  leverage=extra.get("debt_to_equity"), stability=extra.get("stable_eps_years"),
                  consecutive_eps_years=min(len(verified), description["consecutive_positive_eps_years"]),
                  latest_acceptance=max(verified).isoformat(),
                  from_check=(max(verified).date()+timedelta(days=1)).isoformat())
    return result
