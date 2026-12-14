"""Cross-check a rejected issuer alias for research without promoting identity.

A ticker or fuzzy name is never enough. Require the exact MKD identity,
SEC ticker map, dated SEC submissions, independent listing and a constituent
row linking the descriptive name to the same CIK. Membership is not asserted.
"""
from collections import Counter
from datetime import datetime
import re
from uuid import UUID

from mkd_sec_universe import normalized_issuer_name


def _instant(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("timezone required")
    return dt


def _base(value):
    # Remove legal designators only at token boundaries. Never remove share
    # class or business terms, match substrings, or use edit distance.
    cleaned = re.sub(r"\s*[/\\]\s*(?:DE|MD|NY|CA|MA|MO|RI)\s*[/\\]?$", "", value.strip(), flags=re.I)
    cleaned = re.sub(r"\s+\(The\)$", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^The\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(
        r"[,\s]+(?:(?:company|co)\.?[,\s]+)?(?:incorporated|inc|corporation|corp|limited|ltd|plc|company|co)\.?$",
        "", cleaned, flags=re.I)
    return normalized_issuer_name(cleaned)


def _check(row, as_of):
    m, sub, listing, ref = (row[k] for k in ("market", "submissions", "listing", "constituent"))
    if (m["reason"] != "SEC_ISSUER_NAME_MISMATCH" or m["status"] != "active"
            or m["asset_type"] != "stock" or m["currency"] != "USD"
            or m["provider"] != "yahoo" or not UUID(m["instrument_id"]).int
            or len(m["sec_ticker_matches"]) != 1):
        return "IDENTITY_UNSUPPORTED"
    start = _instant(m["valid_from"])
    if (start > as_of or (m["valid_to"] and _instant(m["valid_to"]) <= as_of)
            or any(not start <= _instant(t) <= as_of for t in
                   (sub["observed_at"], row["listing_observed_at"], row["constituent_observed_at"]))):
        return "EVIDENCE_OUTSIDE_IDENTITY"
    sec = m["sec_ticker_matches"][0]
    cik = sec["cik"]
    if (type(cik) is not int or not 1 <= cik < 10**10
            or sub["cik"] != cik or int(ref["CIK"]) != cik
            or sub["url"] != f"https://data.sec.gov/submissions/CIK{cik:010d}.json"
            or not all(re.fullmatch("[a-f0-9]{64}", v) for v in
                       (sub["sha256"], row["listing_sha256"], row["constituent_sha256"]))):
        return "ISSUER_EVIDENCE_CONFLICT"
    ticker = m["symbol"]
    if (not ticker == sec["ticker"] == listing["Symbol"] == ref["Symbol"]
            or listing["ETF"] != "N" or listing["Test Issue"] != "N"
            or listing["Nasdaq Traded"] != "Y"):
        return "LISTING_CONFLICT"
    venues = {"XNAS": ("Q", "Nasdaq"), "XNYS": ("N", "NYSE")}
    if m["mic"] not in venues:
        return "UNSUPPORTED_CALENDAR"
    code, exchange = venues[m["mic"]]
    if (listing["Listing Exchange"] != code or sub["tickers"].count(ticker) != 1
            or len(sub["tickers"]) != len(sub["exchanges"])
            or sub["exchanges"][sub["tickers"].index(ticker)] != exchange):
        return "EXCHANGE_CONFLICT"
    common = re.fullmatch(r"(.+?)\s+(?:-\s+)?(?:Class [A-Z]\s+)?Common Stock",
                          listing["Security Name"].strip(), re.I)
    if not common:
        return "COMMON_STOCK_UNPROVEN"
    base = _base(m["name"])
    if (not base or normalized_issuer_name(m["name"]) != normalized_issuer_name(ref["Security"])
            or normalized_issuer_name(sec["title"]) != normalized_issuer_name(sub["name"])
            or _base(common[1]) != base or _base(sub["name"]) != base):
        return "NAME_NOT_PROVEN"
    return "ALIAS_CORROBORATED_FOR_RESEARCH"


def review_aliases(rows, *, as_of):
    """Return descriptive corroboration only, with duplicate listings excluded."""
    cutoff = _instant(as_of)
    counts = Counter()
    seen = Counter()
    results = []
    for row in rows:
        try:
            reason = _check(row, cutoff)
            cik, iid = row["submissions"]["cik"], row["market"]["instrument_id"]
            counts[int(cik)] += 1
            seen[str(UUID(iid))] += 1
            result = dict(reason=reason, cik=int(cik), instrument_id=str(UUID(iid)))
            if reason == "ALIAS_CORROBORATED_FOR_RESEARCH":
                result.update(symbol=row["market"]["symbol"], mic=row["market"]["mic"],
                              sec_sha256=row["submissions"]["sha256"],
                              listing_sha256=row["listing_sha256"],
                              constituent_sha256=row["constituent_sha256"])
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            result = dict(reason="EVIDENCE_INVALID")
        results.append(result)
    for result in results:
        if result.get("cik") and (counts[result["cik"]] != 1 or seen[result["instrument_id"]] != 1):
            result["reason"] = "DUPLICATE_ISSUER_OR_LISTING"
        result.update(paper_eligible=False, identity_confirmed=False, membership_verified=False)
    return results


def alias_study(rows, *, as_of, explain_scores=False):
    """Report separate sensitivity results, with no ranking or fill contract.

    Profile data is optional. It may have been collected after the study session,
    but SEC acceptance must precede the price day and all receipts are retained.
    """
    from lynchgrowth import evaluate
    from lynch_strategy import score_category

    results = review_aliases(rows, as_of=as_of)
    for result, row in zip(results, rows, strict=True):
        if result["reason"] != "ALIAS_CORROBORATED_FOR_RESEARCH":
            continue
        try:
            q, f = row["quote"], row["profile"]
            day = datetime.fromisoformat(q["day"]).date()
            if (q["instrument_id"] != result["instrument_id"] or q["symbol"] != result["symbol"]
                    or q["mic"] != result["mic"] or q["currency"] != "USD"
                    or q["quality"] != "staged_unverified" or q["split_review_clear"] is not True
                    or not _instant(row["market"]["valid_from"]).date() <= day <= _instant(as_of).date()
                    or _instant(q["observed_at"]).date() < day):
                result["blocker"] = "QUOTE_OR_SPLIT_UNRESOLVED"
                continue
            if (f["cik"] != result["cik"] or not f.get("eps_acc") or f["from_check"] > q["day"]
                    or _instant(f["latest_acceptance"]).date() >= day
                    or _instant(f["latest_acceptance"]) > _instant(f["observed"])):
                result["blocker"] = "FUNDAMENTALS_UNRESOLVED"
                continue
            valuation = evaluate(q["close"], f["eps"], f["eps_growth"])
            if valuation["peg"] is None:
                result["blocker"] = "PEG_UNAVAILABLE"
                continue
            metrics = dict(peg=valuation["peg"], eps_growth_pct=f["eps_growth"],
                           revenue_growth_pct=f.get("sales_growth"),
                           debt_to_equity=f.get("leverage"), stable_eps_years=f.get("stability"),
                           consecutive_eps_years=f.get("consecutive_eps_years"))
            if f.get("annual_dividend") is not None:
                metrics["dividend_yield_pct"] = 100 * f["annual_dividend"] / q["close"]
            policy = score_category(f["category"].lower(), metrics)
            if explain_scores:
                result.update(missing_metrics=policy.get("missing_metrics", []),
                              failed_rules=policy.get("failed_rules", []))
            result.update(peg=valuation["peg"], pe=valuation["pe"], category=f["category"],
                          score=policy["score"], accession=f["eps_acc"], price_day=q["day"],
                          quote_observed_at=q["observed_at"], facts_observed_at=f["observed"],
                          accepted_at=f["latest_acceptance"], sensitivity_only=True)
        except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
            result["blocker"] = "PROFILE_OR_QUOTE_MISSING"
    return dict(status="RETROSPECTIVE_RESEARCH_ONLY", identity_as_of=as_of, paper_eligible=False,
                membership_verified=False, rows=results, reasons=dict(Counter(r["reason"] for r in results)),
                peg_count=sum("peg" in r for r in results),
                scored_count=sum(r.get("score") is not None for r in results))


if __name__ == "__main__":
    import argparse
    from hashlib import sha256
    import json
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    raw = args.data.read_bytes()
    if sha256(raw).hexdigest() != args.sha256:
        parser.error("alias evidence digest mismatch")
    study = json.loads(raw)
    print(json.dumps(dict(alias_study(study["rows"], as_of=study["as_of"]),
                          source_sha256=args.sha256), allow_nan=False, sort_keys=True))
