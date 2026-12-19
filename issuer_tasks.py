"""Private triage from pinned same-day SEC facts. Never feed scores or orders."""
from datetime import timedelta
import gzip
import json
from math import isfinite
from category_inputs import annual_inputs
from issuer_job import _digest, _read, _utc
from research import lynch_profile
from sec_download import SEC_URL


def facts(inbox, profile):
    cik = profile["cik"]
    if type(cik) is not int or not 0 < cik < 10**10:
        raise ValueError("invalid CIK")
    day = _utc(profile["observed"]).date().isoformat()
    for folder in sorted(inbox.glob("build-" + day + "-*")) + [inbox / ("complement-" + day)]:
        path = folder / str(cik)
        if folder.is_symlink() or not path.with_suffix(".receipt").exists():
            continue
        receipt = json.loads(_read(path.with_suffix(".receipt"), 2048))
        if receipt != dict(url=SEC_URL.format(cik=cik), observed_at=profile["observed"],
                           sha256=profile["source_sha256"]):
            continue
        source = path.with_suffix(".gz")
        if source.is_symlink():
            raise ValueError("linked SEC file")
        with gzip.open(source, "rb") as stream:
            raw = stream.read(32000001)
        if len(raw) > 32000000 or _digest(raw) != profile["source_sha256"]:
            raise ValueError("invalid SEC file")
        doc = json.loads(raw)
        if str(doc.get("cik")) not in (str(cik), f"{cik:010d}"):
            raise ValueError("unmatched issuer")
        return doc
    raise ValueError("missing receipt")


def tasks(inbox, evidence, row, mark=None):
    missing = row.get("missing_metrics") or []
    if mark is None and not missing and row.get("blocker") != "RESEARCH_CLASSIFICATION_ONLY_NO_SIGNAL":
        return None
    p = evidence["profile"]
    doc = facts(inbox, p)
    cutoff = _utc(evidence["quote"]["day"] + "T00:00:00Z").date() - timedelta(days=1)
    info = lynch_profile(doc, "USD", cutoff.isoformat())
    if (info["reason"] != p["profile_state"] or
            ((missing or mark is not None) and (info["latest"]["accession"] != p["eps_acc"]
                          or info["category"] != row["category"]))):
        raise ValueError("profile drift")
    result = dict(category=info["category"], digest=p["source_sha256"],
                  tasks=[], paper_eligible=False)
    result["annual_facts"] = annual_facts(doc, info)
    if mark is not None:
        result["valuation"] = audit_valuation(p, info, row, mark)
    if missing and "peg" in row:
        result["qualification_bound"] = qualification_bound(row, p)
    if "debt_to_equity" in missing:
        bound = annual_inputs(info, doc, "USD").get("leverage_blocker")
        if bound:
            result.update(debt_floor=bound)
            result["tasks"].append("DISCLOSED_COMPONENT_ABOVE_LIMIT")
        else:
            result["tasks"].append("VERIFY_TOTAL_DEBT_AND_EQUITY")
    if "dividend_yield_pct" in missing:
        result["tasks"].append("VERIFY_ANNUAL_DISTRIBUTION")
    if "stable_eps_years" in missing:
        result["tasks"].append("VERIFY_CONTIGUOUS_EPS_FILINGS")
    return result


def annual_facts(doc, info):
    """Report separate concepts from the selected filing, never a proxy score input."""
    last = info["latest"]
    if last["currency"] != "USD" or last["provenance_complete"] is not True:
        raise ValueError("unverified annual context")
    gaap = doc["facts"]["us-gaap"]
    out = dict(period_start=last["period_start"], period_end=last["period_end"],
               accession=last["accession"], filed=last["filed"],
               diluted_eps_usd=last["eps"], revenue_usd=last["revenue"],
               matched_periods=len(info["annual_history"]), paper_eligible=False)
    for name, tag, unit in (
        ("paid_usd_per_share", "CommonStockDividendsPerShareCashPaid", "USD/shares"),
        ("declared_usd_per_share", "CommonStockDividendsPerShareDeclared", "USD/shares"),
        ("equity_usd", "StockholdersEquity", "USD"),
    ):
        start = None if unit == "USD" else last["period_start"]
        values = [r.get("val") for r in gaap.get(tag, {}).get("units", {}).get(unit, [])
                  if r.get("accn") == last["accession"] and r.get("filed") == last["filed"]
                  and r.get("form") in ("10-K", "10-K/A") and r.get("start") == start
                  and r.get("end") == last["period_end"]]
        if values and all(type(v) in (float, int) and isfinite(v) and v == values[0]
                          and (unit == "USD" or v >= 0) for v in values):
            out[name] = values[0]
    if "equity_usd" in out and out["equity_usd"] <= 0:
        out["leverage_unusable"] = "NONPOSITIVE_EQUITY"
    return out


def qualification_bound(row, profile):
    """Upper bound conditional on unchanged PEG and category, never an actual score.

    Only the undisclosed component weights are bounded. Failure of an additional
    category rule can remove a candidate, never increase this upper bound.
    """
    from lynch_strategy import CATEGORY_THRESHOLD
    from math import ceil

    category = row["category"]
    peg = row["peg"]
    if type(peg) not in (int, float) or not isfinite(peg) or peg <= 0:
        raise ValueError("invalid PEG")
    if category not in ("FAST_GROWER", "SLOW_GROWER", "STALWART"):
        raise ValueError("unsupported category")
    peg_ceiling = 60 * max(0, 1 - peg / (1 if category == "FAST_GROWER" else 2))
    other_ceiling = 40
    stable = profile.get("stability")
    if category == "STALWART" and stable is not None:
        if type(stable) is not int or stable < 0:
            raise ValueError("invalid stability")
        # At most 20 leverage points. Stability is already observed.
        other_ceiling = 20 + 2 * min(stable, 10)
    # Round upwards so displayed limits never understate achievable points.
    ceiling = ceil((peg_ceiling + other_ceiling) * 10000) / 10000
    return dict(ceiling=ceiling, threshold=CATEGORY_THRESHOLD,
                below_threshold=ceiling < CATEGORY_THRESHOLD, paper_eligible=False)


def audit_valuation(profile, info, row, mark):
    """Check the published research score against the exact captured price and annual series."""
    from math import isclose
    from lynch_strategy import score_category
    from lynchgrowth import evaluate, three_year_cagr

    years = info["annual_history"][-4:]
    if (len(years) != 4 or years[-1] != info["latest"]
            or years[-1]["eps"] != profile["eps"]
            or mark["date"] != row["price_date"] or mark["revision"] != row["revision"]
            or mark["observed_at"] != row["market_observed_at"]
            or mark["currency"] != "USD"):
        raise ValueError("unmatched valuation context")
    start, end = years[0], years[-1]
    growth = 100 * three_year_cagr(start["eps"], end["eps"])
    sales = 100 * three_year_cagr(start["revenue"], end["revenue"])
    v = evaluate(mark["close"], end["eps"], growth)
    if not all(isclose(a, b, rel_tol=1e-12) for a, b in (
            (growth, profile["eps_growth"]), (sales, profile["sales_growth"]), (v["peg"], row["peg"]))):
        raise ValueError("inconsistent growth or PEG")
    metrics = dict(peg=v["peg"], eps_growth_pct=growth, revenue_growth_pct=sales,
                   debt_to_equity=profile.get("leverage"), stable_eps_years=profile.get("stability"),
                   consecutive_eps_years=profile.get("consecutive_eps_years"))
    if profile.get("annual_dividend") is not None:
        metrics["dividend_yield_pct"] = 100 * profile["annual_dividend"] / mark["close"]
    policy = score_category(info["category"].lower(), metrics)
    if (policy["score"] != row["score"] or any(
            policy.get(k, []) != row[k] for k in ("failed_rules", "missing_metrics"))):
        raise ValueError("category drift")
    return dict(close_usd=mark["close"], pe=v["pe"], metrics=metrics,
                components=policy["components"], threshold=policy["threshold"],
                periods=[dict(end=y["period_end"], accession=y["accession"],
                              diluted_eps_usd=y["eps"], revenue_usd=y["revenue"]) for y in years],
                paper_eligible=False)
