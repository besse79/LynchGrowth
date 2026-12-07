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
    if category not in CATEGORIES:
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
    if filed >= as_of:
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

    score = None
    reason = "CATEGORY_RULE_NOT_MET"
    if category == "slow_grower":
        growth, dividend, peg = (_number(metrics,k) for k in ("eps_growth_pct","dividend_yield_pct","peg"))
        if 0 < growth <= 5 and dividend > 0 and peg > 0:
            score = 60 * max(0, 1 - peg / 2) + 40 * min(dividend, 10) / 10
    elif category == "stalwart":
        growth, debt, years, peg = (_number(metrics,k) for k in
            ("eps_growth_pct","debt_to_equity","stable_eps_years","peg"))
        if 5 < growth <= 15 and debt <= 0.5 and years >= 5 and peg > 0:
            score = 60 * max(0, 1 - peg / 2) + 20 * (1 - debt / 0.5) + 20 * min(years, 10) / 10
    elif category == "fast_grower":
        growth, revenue, years, peg = (_number(metrics,k) for k in
            ("eps_growth_pct","revenue_growth_pct","stable_eps_years","peg"))
        if 15 < growth <= 30 and revenue > 0 and years >= 4 and 0 < peg <= 1:
            score = 60 * (1 - peg) + 20 * min(growth, 30) / 30 + 20 * min(years, 8) / 8
    elif category == "cyclical":
        cycle, eps, debt = (_number(metrics,k) for k in
            ("full_cycle_years","normalized_eps","debt_to_equity"))
        if cycle >= 8 and eps > 0 and debt <= 0.5:
            price, = (_number(metrics,k) for k in ("market_price",))
            normalized_pe = price / eps
            score = max(0, min(100, 100 * (1 - normalized_pe / 15)))
    elif category == "turnaround":
        losses, quarters, leverage, fcf = (_number(metrics,k) for k in
            ("prior_loss_years","positive_eps_quarters","net_debt_to_ebitda","free_cash_flow"))
        if losses >= 1 and quarters >= 4 and leverage <= 2 and fcf > 0:
            score = max(0, min(100, 60 + 10 * min(losses, 3) + 5 * min(quarters-4, 4)))
    elif category == "asset_play":
        nav = _number(metrics, "net_tangible_assets_per_share", minimum=0)
        price = _number(metrics, "market_price", minimum=0)
        debt = _number(metrics, "net_debt")
        shares = _number(metrics, "shares", minimum=0)
        if shares > 0 and nav > 0 and price > 0 and price <= nav * 0.67 and debt <= 0:
            score = max(0, min(100, 100 * (1 - price / nav)))

    if score is None:
        return {"status": "EXCLUDED", "reason": reason, "category": category,
                "paper_eligible": False, "score": None, "evidence": evidence}
    final_score = round(max(0, min(100, score)), 4)
    return {"status": "RESEARCH_RANKED", "category": category,
            "score": final_score,
            "simulation_candidate": final_score >= 70,
            "paper_eligible": False,
            "reason": "RESEARCH_ONLY_UNVERIFIED_DATA",
            "evidence": evidence}


def rank_universe(candidates):
    """Stable score ranking; rejected candidates remain visible with their reasons."""
    rows = [rank_candidate(candidate) for candidate in candidates]
    return sorted(rows, key=lambda row: (
        row.get("status") != "RESEARCH_RANKED",
        -(row.get("score") or 0),
        row.get("category") or "",
    ))
