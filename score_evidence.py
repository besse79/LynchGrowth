"""Descriptive audit of category scores. No scoring defaults and no order interface."""
from collections import Counter
from math import isclose, isfinite
from statistics import median

from lynch_strategy import CATEGORY_THRESHOLD, CATEGORIES

BOUNDS = {
    "slow_grower": {"peg": 60, "dividend_yield": 40},
    "stalwart": {"peg": 60, "leverage": 20, "stability": 20},
    "fast_grower": {"peg": 60, "growth": 20, "stability": 20},
    "cyclical": {"normalized_pe": 100},
    "turnaround": {"base": 60, "prior_losses": 30, "recovery": 20},
    "asset_play": {"nav_discount": 100},
}
BANDS = ("lt20", "20_40", "40_60", "60_70", "qualified")


class ScoreAudit:
    """Track non-exclusive reasons separately from the mutually exclusive outcomes."""
    def __init__(self):
        self.by_category = {}
        self.scores = []
        self.bands = dict.fromkeys(BANDS, 0)
        self.missing = Counter()
        self.failures = Counter()
        self.partial = Counter()

    def add(self, category, policy, *, profitability=None):
        if category not in CATEGORIES or policy["threshold"] != CATEGORY_THRESHOLD:
            raise ValueError("unapproved category or threshold")
        group = self.by_category.setdefault(category, {
            "seen": 0, "missing": 0, "excluded": 0, "scored": 0, "qualified": 0,
            "points": Counter(),
        })
        group["seen"] += 1
        for key in ("net_margin", "operating_margin", "roe", "cash_conversion"):
            v = (profitability or {}).get(key)
            if type(v) in (float, int) and isfinite(v):
                self.partial[key] += 1
        missing, failed = policy.get("missing_metrics", []), policy.get("failed_rules", [])
        value = policy["score"]
        if value is None:
            if bool(missing) == bool(failed) or policy["simulation_candidate"] or policy["components"]:
                raise ValueError("inconsistent exclusion")
            group["missing" if missing else "excluded"] += 1
            self.missing.update(set(missing))
            self.failures.update(set(failed))
            return
        parts = policy["components"]
        bounds = BOUNDS[category]
        if (missing or failed or set(parts) != set(bounds)
                or any(not 0 <= v <= bounds[k] for k, v in parts.items())):
            raise ValueError("invalid point allocation")
        raw = sum(parts.values())
        if (not 0 <= raw <= 100 or not isclose(round(raw, 4), value, abs_tol=1e-10)
                or policy["simulation_candidate"] is not (raw >= CATEGORY_THRESHOLD)):
            raise ValueError("inconsistent score or threshold decision")
        group["scored"] += 1
        group["qualified"] += int(policy["simulation_candidate"])
        group["points"].update(parts)
        self.scores.append(value)
        self.bands[BANDS[sum(raw >= edge for edge in (20, 40, 60, CATEGORY_THRESHOLD))]] += 1

    def summary(self):
        def category(name, group):
            n = group["scored"]
            result = {k: v for k, v in group.items() if k != "points"}
            result["mean_points"] = {k: round(v/n, 5) for k, v in group["points"].items()}
            # Turnaround recovery and prior-loss caps overlap. Do not assign
            # independent "lost points" against both caps.
            if name != "turnaround":
                result["mean_shortfall"] = {k: round(BOUNDS[name][k] - v/n, 5)
                                            for k, v in group["points"].items()}
            return result
        return dict(threshold=CATEGORY_THRESHOLD, scored=len(self.scores), bands=dict(self.bands),
                    minimum=min(self.scores) if self.scores else None,
                    median=median(self.scores) if self.scores else None,
                    maximum=max(self.scores) if self.scores else None,
                    missing_metrics=dict(self.missing), failed_rules=dict(self.failures),
                    profitability_coverage=dict(self.partial),
                    categories={k: category(k, v) for k, v in self.by_category.items()})


def validated_summary(audit, total, scored):
    """Whitelist public fields and reconcile each coverage funnel."""
    from lynch_strategy import _REQUIRED
    from re import fullmatch
    def number(x, low=0, high=100):
        return type(x) in (float, int) and isfinite(x) and low <= x <= high
    def count(n):
        return type(n) is int and 0 <= n <= total
    if audit["threshold"] != CATEGORY_THRESHOLD or audit["scored"] != scored:
        raise ValueError("threshold or score count mismatch")
    bands = audit["bands"]
    if (set(bands) != set(BANDS) or not all(count(n) for n in bands.values())
            or sum(bands.values()) != scored):
        raise ValueError("inconsistent score bands")
    lo, mid, hi = (audit[k] for k in ("minimum", "median", "maximum"))
    if (scored and (not all(number(v) for v in (lo, mid, hi)) or not lo <= mid <= hi)
            or not scored and (lo, mid, hi) != (None, None, None)):
        raise ValueError("invalid score distribution")
    result = dict(threshold=CATEGORY_THRESHOLD, scored=scored, bands=dict(bands),
                  minimum=lo, median=mid, maximum=hi, categories={})
    totals = Counter()
    for name, group in audit["categories"].items():
        bounds = BOUNDS[name]
        values = {k: group[k] for k in ("seen", "scored", "missing", "excluded", "qualified")}
        if (not all(count(n) for n in values.values()) or values["qualified"] > values["scored"]
                or values["missing"] + values["excluded"] + values["scored"] != values["seen"]):
            raise ValueError("invalid category counts")
        totals.update(values)
        means = group["mean_points"]
        if (set(means) != (set(bounds) if group["scored"] else set())
                or any(not number(v, 0, bounds[k]) for k, v in means.items())
                or sum(means.values()) > 100.0001):
            raise ValueError("invalid component distribution")
        values["mean_points"] = dict(means)
        if name != "turnaround":
            values["mean_shortfall"] = {k: round(bounds[k] - v, 5) for k, v in means.items()}
        result["categories"][name] = values
    if totals["seen"] != total or totals["scored"] != scored or totals["qualified"] != bands["qualified"]:
        raise ValueError("inconsistent category totals")
    for key, limit in (("missing_metrics", totals["missing"]), ("failed_rules", totals["excluded"]),
                       ("profitability_coverage", total)):
        counts = audit[key]
        if (any(not count(n) or not 1 <= n <= limit for n in counts.values())
                or (key != "profitability_coverage" and sum(counts.values()) < limit)):
            raise ValueError("invalid rejection count")
        result[key] = dict(counts)
    if (set(result["missing_metrics"]) - {k for keys in _REQUIRED.values() for k in keys}
            or any(not fullmatch(r"[A-Z0-9_]{1,72}", k) for k in result["failed_rules"])
            or set(result["profitability_coverage"]) - {"roe", "net_margin", "operating_margin", "cash_conversion"}):
        raise ValueError("unexpected evidence labels")
    return result


def annual_coverage(records, end):
    """Count each issuer once, retaining its most recent known normalized version."""
    from datetime import date, datetime
    cutoff = date.fromisoformat(end)
    latest = {}
    seen = set()
    for row in records:
        cik, start = row["cik"], date.fromisoformat(row["from_check"])
        if start > cutoff:
            continue
        if type(cik) is not int or cik <= 0 or (cik, start) in seen:
            raise ValueError("ambiguous annual coverage")
        seen.add((cik, start))
        if cik not in latest or row["from_check"] > latest[cik]["from_check"]:
            latest[cik] = row
    if not latest:
        raise ValueError("no annual observations")
    receipts = [datetime.fromisoformat(row["observed"]) for row in latest.values()]
    if any(t.utcoffset() is None for t in receipts):
        raise ValueError("missing receipt timezone")
    counts = dict.fromkeys(("net_margin", "operating_margin", "roe", "cash_conversion",
                            "eps_profile", "debt_to_equity", "stable_eps_years"), 0)
    for row in latest.values():
        for key in ("net_margin", "operating_margin", "roe", "cash_conversion"):
            v = row["verified_profitability"].get(key)
            counts[key] += int(type(v) in (float, int) and isfinite(v))
        if row.get("eps_acc") and row["eps"] > 0 and row["eps_growth"] > 0:
            counts["eps_profile"] += 1
            counts["debt_to_equity"] += int(row.get("leverage") is not None)
            counts["stable_eps_years"] += int(row.get("stability") is not None)
    return dict(end=end, issuers=len(latest), last_receipt=max(receipts).isoformat(),
                counts=counts, paper_eligible=False)
