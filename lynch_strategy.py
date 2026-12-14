"""Category-aware Lynch research ranking with explicit evidence gates.

This is a research/PAPER screening policy only. It never certifies MKD inputs and
never authorizes live orders. Categories are never inferred from ticker or name.
"""
from datetime import date
from math import isfinite

CATEGORIES = {
    "slow_grower", "stalwart", "fast_grower",
    "cyclical", "turnaround", "asset_play",
}

_REQUIRED = {
    "slow_grower": ("eps_growth_pct", "dividend_yield_pct", "consecutive_eps_years", "peg"),
    "stalwart": ("eps_growth_pct", "debt_to_equity", "stable_eps_years", "peg"),
    "fast_grower": ("eps_growth_pct", "revenue_growth_pct", "stable_eps_years", "peg"),
    "cyclical": ("full_cycle_years", "normalized_eps", "debt_to_equity", "market_price"),
    "turnaround": ("prior_loss_years", "positive_eps_quarters", "net_debt_to_ebitda", "free_cash_flow"),
    "asset_play": ("net_tangible_assets_per_share", "market_price", "net_debt", "shares"),
}


def _number(metrics, key, *, minimum=None):
    value = metrics.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    if minimum is not None and value < minimum:
        return None
    return float(value)


def rank_candidate(candidate):
    """Return explicit category-specific screen status and explain missing facts."""
    if not isinstance(candidate, dict):
        raise ValueError("candidate must be an object")
    category = candidate.get("category")
    if not isinstance(category, str) or category not in CATEGORIES:
        return {"status": "EXCLUDED", "reason": "CATEGORY_UNPROVEN",
                "paper_eligible": False, "score": None}
    metrics = candidate.get("metrics")
    evidence = candidate.get("evidence")
    if not isinstance(metrics, dict) or not isinstance(evidence, dict):
        return {"status": "EXCLUDED", "reason": "METRICS_OR_PROVENANCE_MISSING",
                "category": category, "paper_eligible": False, "score": None}
    missing = [key for key in _REQUIRED[category] if _number(metrics, key) is None]
    if missing:
        return {"status": "EXCLUDED", "reason": "CATEGORY_FACTS_MISSING",
                "missing_metrics": missing, "category": category,
                "paper_eligible": False, "score": None}
    quality = evidence.get("quality_status")
    if quality != "staged_unverified":
        return {"status": "EXCLUDED", "reason": "MARKET_DATA_NOT_PAPER_SIMULATION_ELIGIBLE",
                "category": category, "paper_eligible": False, "score": None}
    for key in ("market_source", "market_date", "market_published_at",
                "market_observed_at", "expected_sessions_after_market",
                "fundamentals_filed_at", "currency"):
        if key not in evidence or (key != "expected_sessions_after_market" and not evidence.get(key)):
            return {"status": "EXCLUDED", "reason": "PROVENANCE_MISSING",
                    "missing_evidence": key, "category": category,
                    "paper_eligible": False, "score": None}
    if evidence.get("market_source") != "MKD_OBSERVED":
        return {"status": "EXCLUDED", "reason": "MARKET_SOURCE_NOT_MKD",
                "category": category, "paper_eligible": False, "score": None}
    if evidence["currency"] not in ("EUR", "USD"):
        return {"status": "EXCLUDED", "reason": "UNSUPPORTED_CURRENCY",
                "category": category, "paper_eligible": False, "score": None}
    try:
        market_day = date.fromisoformat(evidence["market_date"])
        filed = date.fromisoformat(evidence["fundamentals_filed_at"])
        as_of = date.fromisoformat(candidate["as_of"])
    except (KeyError, TypeError, ValueError):
        return {"status": "EXCLUDED", "reason": "INVALID_PIT_DATES",
                "category": category, "paper_eligible": False, "score": None}
    if market_day > as_of:
        return {"status": "EXCLUDED", "reason": "MARKET_SESSION_IN_FUTURE",
                "category": category, "paper_eligible": False, "score": None}
    if filed >= market_day:
        return {"status": "EXCLUDED", "reason": "FUNDAMENTALS_NOT_KNOWN_BEFORE_SESSION",
                "category": category, "paper_eligible": False, "score": None}
    sessions = evidence["expected_sessions_after_market"]
    if not isinstance(sessions, list):
        return {"status": "EXCLUDED", "reason": "MARKET_CALENDAR_MISSING",
                "category": category, "paper_eligible": False, "score": None}
    try:
        scheduled = [date.fromisoformat(day) for day in sessions]
    except (TypeError, ValueError):
        return {"status": "EXCLUDED", "reason": "MARKET_CALENDAR_INVALID",
                "category": category, "paper_eligible": False, "score": None}
    if any(day <= market_day or day > as_of for day in scheduled):
        return {"status": "EXCLUDED", "reason": "MARKET_CALENDAR_INVALID",
                "category": category, "paper_eligible": False, "score": None}
    if any(market_day < day <= as_of for day in scheduled):
        return {"status": "EXCLUDED", "reason": "MARKET_DATA_STALE_BY_CALENDAR",
                "category": category, "paper_eligible": False, "score": None}

    result = score_category(category, metrics)
    ranked = result["score"] is not None
    return {**result, "category": category, "evidence": evidence,
            "status": "RESEARCH_RANKED" if ranked else "EXCLUDED",
            "reason": "RESEARCH_ONLY_UNVERIFIED_DATA" if ranked else "CATEGORY_RULE_NOT_MET"}


CATEGORY_THRESHOLD = 70


def score_category(category, metrics):
    """Explain the category formula independently of market authorization.

    Growth and yield are percentage points. Debt/equity and PEG are ratios.
    Unknown facts never produce a partial score or an imputed zero.
    """
    result = dict(threshold=CATEGORY_THRESHOLD, score=None, components={},
                  simulation_candidate=False, paper_eligible=False)
    if category not in _REQUIRED:
        return dict(result, failed_rules=["CATEGORY_UNPROVEN"])
    missing = [k for k in _REQUIRED[category] if _number(metrics, k) is None]
    if missing:
        return dict(result, missing_metrics=missing)
    m = {k: _number(metrics, k) for k in _REQUIRED[category]}
    failed = []
    def require(condition, reason):
        if not condition:
            failed.append(reason)

    for name, value in m.items():
        if name.endswith(("_years", "_quarters")):
            require(value >= 0 and value.is_integer(), "INVALID_" + name.upper())
    if "debt_to_equity" in m:
        require(0 <= m["debt_to_equity"] <= 0.5, "DEBT_EQUITY_OUTSIDE_0_0_5")
    if "market_price" in m:
        require(m["market_price"] > 0, "NONPOSITIVE_PRICE")
    if "peg" in m:
        peg, growth = m["peg"], m["eps_growth_pct"]
        require(peg > 0, "NONPOSITIVE_PEG")
    if category == "slow_grower":
        require(0 < growth <= 5, "EPS_GROWTH_OUTSIDE_0_5_PCT")
        require(m["dividend_yield_pct"] > 0, "NONPOSITIVE_DIVIDEND_YIELD")
        require(m["consecutive_eps_years"] > 0, "NO_POSITIVE_EPS_YEAR")
        parts = dict(peg=60 * max(0, 1 - peg / 2),
                     dividend_yield=40 * min(m["dividend_yield_pct"], 10) / 10)
    elif category == "stalwart":
        require(5 < growth <= 15, "EPS_GROWTH_OUTSIDE_5_15_PCT")
        require(m["stable_eps_years"] >= 5, "STABLE_YEARS_BELOW_5")
        parts = dict(peg=60 * max(0, 1 - peg / 2),
                     leverage=20 * (1 - m["debt_to_equity"] / 0.5),
                     stability=20 * min(m["stable_eps_years"], 10) / 10)
    elif category == "fast_grower":
        require(15 < growth <= 30, "EPS_GROWTH_OUTSIDE_15_30_PCT")
        require(m["revenue_growth_pct"] > 0, "NONPOSITIVE_REVENUE_GROWTH")
        require(m["stable_eps_years"] >= 4, "STABLE_YEARS_BELOW_4")
        require(peg <= 1, "PEG_ABOVE_1")
        parts = dict(peg=60 * (1 - peg), growth=20 * min(growth, 30) / 30,
                     stability=20 * min(m["stable_eps_years"], 8) / 8)
    elif category == "cyclical":
        require(m["full_cycle_years"] >= 8, "CYCLE_BELOW_8_YEARS")
        require(m["normalized_eps"] > 0, "NONPOSITIVE_NORMALIZED_EPS")
        if not failed:
            parts = dict(normalized_pe=max(0, 100 * (1 - m["market_price"] / m["normalized_eps"] / 15)))
    elif category == "turnaround":
        require(m["prior_loss_years"] >= 1, "NO_PRIOR_LOSS")
        require(m["positive_eps_quarters"] >= 4, "POSITIVE_QUARTERS_BELOW_4")
        require(m["net_debt_to_ebitda"] <= 2, "LEVERAGE_ABOVE_2")
        require(m["free_cash_flow"] > 0, "NONPOSITIVE_FCF")
        loss_points = 10 * min(m["prior_loss_years"], 3)
        parts = dict(base=60, prior_losses=loss_points,
                     recovery=min(40 - loss_points, 5 * min(m["positive_eps_quarters"] - 4, 4)))
    else:
        nav, price = m["net_tangible_assets_per_share"], m["market_price"]
        require(m["shares"] > 0, "NONPOSITIVE_SHARES")
        require(nav > 0, "NONPOSITIVE_NAV")
        require(price <= nav * 0.67, "INSUFFICIENT_NAV_DISCOUNT")
        require(m["net_debt"] <= 0, "POSITIVE_NET_DEBT")
        if not failed:
            parts = dict(nav_discount=100 * (1 - price / nav))

    if failed:
        return dict(result, failed_rules=failed)
    raw = sum(parts.values())
    # A rounded value of 70.0000 is insufficient if the underlying score is lower.
    return dict(result, score=round(raw, 4), components=parts,
                simulation_candidate=raw >= CATEGORY_THRESHOLD)


def rank_universe(candidates):
    """Stable score ranking; rejected candidates remain visible with their reasons."""
    rows = [rank_candidate(candidate) for candidate in candidates]
    return sorted(rows, key=lambda row: (
        row.get("status") != "RESEARCH_RANKED",
        -(row.get("score") or 0),
        row.get("category") or "",
    ))
