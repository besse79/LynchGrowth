"""Fail-closed daily Lynch research refresh; no account or order writes."""
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
import json
import os
from uuid import UUID

from lynch_strategy import rank_candidate
from research import screen
from sec_download import fetch_companyfacts, resolve_cik, validate_user_agent
from mkd_observations import observed_history
from market_calendar import expected_sessions, identity_contains
from mkd_sec_universe import (
    discover_sec_confirmed_universe,
    fetch_mkd_universe,
    fetch_sec_ticker_records,
    normalized_issuer_name,
)


def _identity_bound_date(value):
    """Normalize an MKD date or timezone-aware validity timestamp to its date."""
    if not isinstance(value, str) or not value:
        raise ValueError("identity validity bound is required")
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid identity validity bound") from exc
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("identity validity timestamp must have a timezone")
        return instant.date()


def _mapping_for_scan(user_agent, cache_dir, output_dir, now):
    """A 24-hour cache may still be from yesterday at today's scheduled scan."""
    mapping = fetch_sec_ticker_records(user_agent, cache_dir)
    if not mapping["cached"] or not output_dir:
        return mapping
    try:
        from issuer_job import _inbox, _utc, enabled
        from research_results import _read
        directory = Path(output_dir)
        if (mapping.get("fetched_at") and _utc(mapping["fetched_at"]).date() == now.date()
                or not enabled(directory)):
            return mapping
        manifest = json.loads(_read(_inbox(directory) / "ready.json", 2048))
        staged = _utc(manifest["received_at"])
        if staged.date() == now.date() and staged <= now:
            return fetch_sec_ticker_records(user_agent, cache_dir, refresh=True)
    except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
        # The existing scan may continue with its permitted cache. Its original
        # timestamp remains intact and the separate review refuses stale maps.
        pass
    return mapping


def run_daily_scan(universe, *, as_of, sec_user_agent, cache_dir,
                   resolver=resolve_cik, sec_fetcher=fetch_companyfacts,
                   market_reader=observed_history, screen_function=screen):
    """Refresh explicitly confirmed ticker/MKD mappings from free SEC and MKD.

    Identity confirmation is required for every supplied MKD UUID. Output ranks
    research only. It never initializes a ledger or creates PAPER transactions.
    """
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("as_of must be a timezone-aware timestamp")
    now = as_of.astimezone(timezone.utc)
    if not isinstance(universe, list):
        raise ValueError("universe must be an explicitly configured list")
    try:
        user_agent = validate_user_agent(sec_user_agent)
    except ValueError:
        user_agent = None
    rows, seen_tickers, seen_ids = [], set(), set()
    for item in universe:
        ticker = item.get("ticker") if isinstance(item, dict) else None
        row = {"ticker": ticker, "status": "EXCLUDED", "paper_eligible": False}
        if not isinstance(item, dict):
            row["reason"] = "INVALID_UNIVERSE_ENTRY"
            rows.append(row)
            continue
        try:
            if not isinstance(ticker, str) or not ticker.strip():
                raise ValueError("TICKER_REQUIRED")
            ticker = ticker.strip().upper()
            instrument_id = str(UUID(str(item.get("instrument_id", ""))))
            currency = item.get("currency")
            symbol = item.get("symbol")
            mic = item.get("mic")
            if not isinstance(item.get("valid_from"), str) or not item["valid_from"]:
                raise ValueError("MKD_IDENTITY_VALID_FROM_REQUIRED")
            valid_from = _identity_bound_date(item["valid_from"])
            valid_to = _identity_bound_date(item["valid_to"]) if item.get("valid_to") else None
            if not isinstance(symbol, str) or not symbol.strip() or not isinstance(mic, str) or len(mic) != 4:
                raise ValueError("MKD_SYMBOL_AND_MIC_REQUIRED")
            if valid_from > now.date() or (valid_to is not None and valid_to <= now.date()):
                raise ValueError("MKD_IDENTITY_NOT_CURRENT_AT_CUTOFF")
            if currency not in ("EUR", "USD"):
                raise ValueError("UNSUPPORTED_CURRENCY")
            if item.get("identity_confirmed") is not True:
                raise ValueError("SEC_MKD_IDENTITY_CONFIRMATION_REQUIRED")
            if ticker in seen_tickers or instrument_id in seen_ids:
                raise ValueError("DUPLICATE_ISSUER_OR_MKD_ID")
            seen_tickers.add(ticker)
            seen_ids.add(instrument_id)
            if user_agent is None:
                raise ValueError("SEC_CONTACT_NOT_CONFIGURED")
            mapping = resolver(ticker, user_agent=user_agent, cache_dir=cache_dir)
            cik = mapping.get("cik")
            if mapping.get("ticker") != ticker or type(cik) is not int or cik < 1:
                raise ValueError("SEC_TICKER_MAPPING_INVALID")
            if "sec_cik" in item and item["sec_cik"] != cik:
                raise ValueError("SEC_CIK_CHANGED_AFTER_UNIVERSE_DISCOVERY")
            if (item.get("identity_confirmation_source") ==
                    "EXACT_SEC_TICKER_AND_ISSUER_NAME"):
                expected_issuer = item.get("sec_issuer_name")
                if (not isinstance(expected_issuer, str)
                        or normalized_issuer_name(mapping.get("title"))
                        != normalized_issuer_name(expected_issuer)):
                    raise ValueError("SEC_ISSUER_MAPPING_CHANGED_AFTER_UNIVERSE_DISCOVERY")
            market_start = now.date() - timedelta(days=14)
            market_end = now.date() - timedelta(days=1)
            market = market_reader(
                instrument_id, currency=currency,
                mic=mic.upper(), start=market_start,
                end=market_end, as_of=now,
            )
            if not isinstance(market, dict):
                raise ValueError("MKD_RESPONSE_INVALID")
            if (market.get("instrument_id") != instrument_id
                    or market.get("paper_eligible") is not False
                    or market.get("point_in_time_verified") is not False):
                raise ValueError("MKD_RESPONSE_PROVENANCE_INVALID")
            identity = market.get("instrument_identity")
            if (not isinstance(identity, dict) or identity.get("instrument_id") != instrument_id
                    or identity.get("symbol", "").upper() != symbol.upper()
                    or identity.get("mic", "").upper() != mic.upper()
                    or identity.get("currency") != currency
                    or not isinstance(identity.get("provider"), str)
                    or identity.get("provider", "").lower() != "yahoo"):
                raise ValueError("MKD_CURRENT_IDENTITY_MISMATCH")
            if not isinstance(identity.get("valid_from"), str) or not identity["valid_from"]:
                raise ValueError("MKD_IDENTITY_VALID_FROM_REQUIRED")
            identity_from = _identity_bound_date(identity.get("valid_from", ""))
            identity_to = (_identity_bound_date(identity["valid_to"])
                           if identity.get("valid_to") else None)
            if identity_from != valid_from or identity_to != valid_to:
                raise ValueError("MKD_IDENTITY_VALIDITY_MISMATCH")
            if not identity_contains(now.date(), identity_from, identity_to):
                raise ValueError("MKD_IDENTITY_NOT_CURRENT_AT_CUTOFF")
            observations = market.get("items", [])
            if not observations:
                raise ValueError("MKD_OBSERVATION_UNAVAILABLE")
            quote = observations[-1]
            market_day = date.fromisoformat(quote["date"])
            if not identity_contains(market_day, identity_from, identity_to):
                raise ValueError("MKD_BAR_OUTSIDE_IDENTITY_VALIDITY")
            required_provenance = ("provider", "revision", "published_at",
                                   "first_available_at", "ingested_at", "observed_at")
            missing_provenance = [key for key in required_provenance if key not in quote]
            if missing_provenance:
                raise ValueError("MKD_BAR_PROVENANCE_INCOMPLETE:" + ",".join(missing_provenance))
            if (quote["provider"] != identity["provider"]
                    or type(quote["revision"]) is not int or quote["revision"] < 1):
                raise ValueError("MKD_PROVIDER_OR_REVISION_INVALID")
            if quote.get("currency") != currency:
                raise ValueError("MKD_CURRENCY_MISMATCH")
            if quote.get("quality_status") != "staged_unverified":
                raise ValueError("MKD_QUALITY_NOT_RESEARCH_ELIGIBLE")
            observed = datetime.fromisoformat(quote["observed_at"].replace("Z", "+00:00"))
            first_available = datetime.fromisoformat(quote["first_available_at"].replace("Z", "+00:00"))
            ingested = datetime.fromisoformat(quote["ingested_at"].replace("Z", "+00:00"))
            published = datetime.fromisoformat(quote["published_at"].replace("Z", "+00:00"))
            if (any(value.utcoffset() is None for value in (observed, first_available, ingested, published))
                    or observed != first_available or published > first_available
                    or first_available > ingested or ingested > now or observed > now
                    or observed.date() < market_day):
                raise ValueError("MKD_OBSERVATION_TIME_INVALID")
            coverage_start = max(market_start, identity_from)
            scheduled = expected_sessions(mic.upper(), coverage_start, market_end, as_of=now)
            observation_days = [date.fromisoformat(item["date"]) for item in observations]
            if any(not identity_contains(day, identity_from, identity_to)
                   for day in observation_days):
                raise ValueError("MKD_BAR_OUTSIDE_IDENTITY_VALIDITY")
            present = sorted(set(observation_days))
            if len(present) != len(observations):
                raise ValueError("MKD_REVISION_AMBIGUITY")
            missing = sorted(set(scheduled) - set(present))
            if missing:
                raise ValueError("MKD_EXPECTED_SESSIONS_MISSING:" + ",".join(day.isoformat() for day in missing))
            if not scheduled or market_day != scheduled[-1]:
                raise ValueError("MKD_OBSERVATION_STALE_BY_CALENDAR")
            document, cache_file = sec_fetcher(cik, user_agent=user_agent, cache_dir=cache_dir)
            if document.get("cik") != cik:
                raise ValueError("SEC_CIK_MISMATCH")
            cutoff = market_day - timedelta(days=1)
            result = screen_function(
                {"companyfacts": document, "currency": currency,
                 "as_of": now.date().isoformat(), "mkd_instrument_id": instrument_id},
                market_reader=lambda *_args, **_kwargs: market,
                clock=lambda: now,
            )
            profile = result.get("lynch_profile", {})
            if not isinstance(profile, dict):
                raise ValueError("LYNCH_PROFILE_INVALID")
            if profile.get("status") != "AVAILABLE" or not isinstance(profile.get("latest"), dict):
                profile_reason = profile.get("reason") or "UNRESOLVED"
                raise ValueError("LYNCH_PROFILE_UNRESOLVED:" + str(profile_reason))
            if result.get("peg") is not None:
                eps_periods = [(r["period_end"], r["accession"], r["eps"])
                               for r in result["annual_eps"][-4:]]
                profile_periods = [(r["period_end"], r["accession"], r["eps"])
                                   for r in profile["periods"]]
                if len(eps_periods) != 4 or eps_periods != profile_periods:
                    raise ValueError("PEG_PROFILE_FILING_MISMATCH")
            category = profile.get("category")
            mapped_category = category.lower() if isinstance(category, str) else None
            metrics = {"peg": result.get("peg"), "market_price": quote.get("close")}
            if profile.get("eps_cagr") is not None:
                metrics["eps_growth_pct"] = 100 * profile["eps_cagr"]
            if profile.get("revenue_cagr") is not None:
                metrics["revenue_growth_pct"] = 100 * profile["revenue_cagr"]
            if (profile.get("annual_dividend_per_share") is not None
                    and quote.get("close") is not None and float(quote["close"]) > 0):
                metrics["dividend_yield_pct"] = (
                    100 * profile["annual_dividend_per_share"] / float(quote["close"]))
            if profile.get("consecutive_positive_eps_years") is not None:
                metrics["consecutive_eps_years"] = profile["consecutive_positive_eps_years"]
            from category_inputs import annual_inputs, profitability
            extra = annual_inputs(profile, document, currency)
            metrics.update(extra)
            policy = rank_candidate({
                "category": mapped_category,
                "as_of": now.date().isoformat(),
                "metrics": metrics,
                "evidence": {"market_source": "MKD_OBSERVED", "market_date": quote["date"],
                             "market_published_at": quote["published_at"],
                             "market_observed_at": quote["observed_at"],
                             "expected_sessions_after_market": [day.isoformat() for day in scheduled if day > market_day],
                             "market_first_available_at": quote["first_available_at"],
                             "market_ingested_at": quote["ingested_at"],
                             "fundamentals_filed_at": profile.get("latest", {}).get("filed"),
                             "currency": currency, "quality_status": quote["quality_status"]},
            })
            if result.get("score") is None:
                raise ValueError(result.get("reason") or "PEG_UNAVAILABLE")
            row.update({
                "status": "RESEARCH_RANKED", "reason": "PEG_RESEARCH_RANK_ONLY",
                "instrument_id": instrument_id, "cik": cik,
                "symbol": symbol.upper(), "mic": mic.upper(),
                "identity_valid_from": valid_from.isoformat(),
                "identity_valid_to": valid_to.isoformat() if valid_to else None,
                "identity_confirmation_source": item.get(
                    "identity_confirmation_source", "OPERATOR_CONFIRMED_CONFIG"),
                "sec_issuer_name": item.get("sec_issuer_name"),
                "sec_ticker_mapping": mapping,
                "sec_cache_file": Path(cache_file).name,
                "currency": currency, "score": result["score"],
                "score_basis": result.get("score_method"),
                "profitability": profitability(profile, document, currency),
                "metrics": {**extra, "pe": result.get("pe"), "peg": result.get("peg"), "eps_cagr": profile.get("eps_cagr"),
                            "revenue_cagr": profile.get("revenue_cagr"),
                            "consecutive_positive_eps_years": profile.get("consecutive_positive_eps_years"),
                            "annual_dividend_per_share": profile.get("annual_dividend_per_share"),
                            "growth_consistency_score": profile.get("growth_consistency_score")},
                "category": category, "category_policy": policy,
                "category_rejection_reason": policy.get("reason"),
                "fundamentals_cutoff": cutoff.isoformat(),
                "market": {"date": quote["date"], "close": quote["close"],
                           "quality_status": quote["quality_status"],
                           "provider": quote["provider"], "revision": quote["revision"],
                           "first_available_at": quote["first_available_at"],
                           "ingested_at": quote["ingested_at"],
                           "source": "MKD_OBSERVED",
                           "published_at": quote["published_at"],
                           "observed_at": quote["observed_at"]},
                "profile": profile, "paper_eligible": False,
            })
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            row["reason"] = str(exc) or "SOURCE_OR_PROVENANCE_UNAVAILABLE"
        rows.append(row)
    ranked = sorted((r for r in rows if r["status"] == "RESEARCH_RANKED"),
                    key=lambda r: (-float(r["score"]), r.get("ticker") or ""))
    # A research rank/category candidate is not an entry signal. The scanner
    # currently emits no confirmed BUY signal, so the existing ledger adapter
    # must remain idle until a strategy rule supplies one explicitly.
    paper_blockers = ["NO_CONFIRMED_ENTRY_SIGNAL"]
    if user_agent is None:
        paper_blockers.append("SEC_CONTACT_NOT_CONFIGURED")
    if not os.getenv("LYNCH_PAPER_DSN"):
        paper_blockers.append("LYNCH_PAPER_DSN_NOT_CONFIGURED")
    if not any(row.get("category_policy", {}).get("simulation_candidate") is True for row in ranked):
        paper_blockers.append("NO_CURRENT_CATEGORY_SIMULATION_CANDIDATE")
    return {
        "as_of": now.isoformat(), "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
        "status": "OK" if ranked else "BLOCKED",
        "reason": None if ranked else "NO_ELIGIBLE_RESEARCH_ROWS",
        "instruments_analyzed": len(rows), "ranked_count": len(ranked),
        "excluded_count": len(rows) - len(ranked), "ranking": ranked,
        "excluded": [r for r in rows if r["status"] != "RESEARCH_RANKED"],
        "persistent_warning": "Données MKD staged_unverified: elles ne sont jamais certifiées ici. Le PAPER ne peut consommer qu'un signal d'entrée explicite confirmé, avec identité, calendrier, devise, fraîcheur, point-in-time et provenance valides; aucun ordre réel n'est possible.",
        "paper": {"mode": "RESEARCH_ONLY", "status": "BLOCKED",
                  "paper_enabled": False, "paper_eligible": False,
                  "live_execution_authorized": False, "account_creation": False,
                  "blockers": paper_blockers},
    }


def persist_report(report, output_dir):
    """Keep a timestamped history and atomically update latest.json."""
    import os
    import tempfile

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.fromisoformat(report["as_of"]).astimezone(timezone.utc)
    from uuid import uuid4
    target = directory / f"daily-{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}.json"
    encoded = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    for path in (target, directory / "latest.json"):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                             prefix=".daily-", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return target


def runtime_diagnostics(*, sec_user_agent, universe_path, report_dir, ledger):
    """Return read-only service diagnostics without fetching data or creating accounts."""
    from paper_portfolio import read_status_from_dsn

    blockers = []
    try:
        validate_user_agent(sec_user_agent)
        sec_contact_configured = True
    except ValueError:
        sec_contact_configured = False
        blockers.append("SEC_CONTACT_NOT_CONFIGURED")

    universe_configured = bool(universe_path)
    dated_entries = 0
    if not universe_configured:
        blockers.append("LYNCHGROWTH_UNIVERSE_NOT_CONFIGURED")
    else:
        try:
            with open(universe_path, encoding="utf-8") as handle:
                universe = json.load(handle)
            if not isinstance(universe, list) or not universe:
                raise ValueError("universe must be a non-empty list")
            for item in universe:
                if not isinstance(item, dict):
                    raise ValueError("invalid universe row")
                required = ("ticker", "instrument_id", "currency", "symbol", "mic",
                            "valid_from", "identity_confirmed")
                if any(key not in item for key in required):
                    raise ValueError("universe row is incomplete")
                valid_from = _identity_bound_date(item["valid_from"])
                UUID(str(item["instrument_id"]))
                if item["currency"] not in ("EUR", "USD") or item["identity_confirmed"] is not True:
                    raise ValueError("currency and confirmed identity are required")
                if item.get("valid_to"):
                    valid_to = _identity_bound_date(item["valid_to"])
                    if valid_to <= valid_from:
                        raise ValueError("identity interval must be non-empty")
                dated_entries += 1
        except (OSError, ValueError, TypeError):
            blockers.append("LYNCHGROWTH_UNIVERSE_INVALID_OR_UNDATED")
            dated_entries = 0

    ledger_status = read_status_from_dsn(ledger, "lynchgrowth-paper-500-eur")
    if ledger_status.get("status") != "AVAILABLE":
        blockers.append("LYNCH_PAPER_LEDGER_UNAVAILABLE")

    report = None
    if report_dir:
        try:
            with open(Path(report_dir) / "latest.json", encoding="utf-8") as handle:
                latest = json.load(handle)
            if isinstance(latest, dict):
                report = {key: latest.get(key) for key in
                          ("as_of", "status", "instruments_analyzed", "ranked_count", "excluded_count")}
        except (OSError, ValueError, TypeError):
            pass
    if report is None:
        blockers.append("DAILY_SCAN_REPORT_NOT_AVAILABLE")
    elif report.get("status") != "OK":
        blockers.append("LATEST_DAILY_SCAN_BLOCKED")

    return {
        "status": "DIAGNOSTICS_AVAILABLE" if not blockers else "BLOCKED",
        "mode": "RESEARCH_ONLY", "paper_enabled": False, "paper_eligible": False,
        "live_execution_authorized": False, "account_creation": False,
        "sec_contact_configured": sec_contact_configured,
        "dated_universe_configured": universe_configured and dated_entries > 0,
        "dated_universe_entries": dated_entries,
        "ledger_status": ledger_status.get("status"),
        "latest_daily_scan": report,
        "blockers": blockers,
        "persistent_warning": "MKD staged_unverified reste non certifié; cette route ne déclenche aucun scan ni transaction.",
    }


def main(argv=None):
    import argparse
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe", default=None,
                        help="explicit, operator-curated universe (otherwise discover MKD+SEC automatically)")
    parser.add_argument("--confirmed-universe", default=os.getenv("LYNCHGROWTH_UNIVERSE"),
                        help="optional existing operator-confirmed mappings supplementing automatic discovery")
    parser.add_argument("--mkd-api-base", default=os.getenv("MKD_API_URL"))
    parser.add_argument("--cache-dir", default=os.getenv("SEC_CACHE_DIR", str(Path.home()/".cache/lynchgrowth/sec")))
    parser.add_argument("--output", default="-")
    parser.add_argument("--output-dir", default=os.getenv("LYNCHGROWTH_REPORT_DIR"))
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.universe:
        try:
            with open(args.universe, encoding="utf-8") as handle:
                universe = json.load(handle)
            result = run_daily_scan(universe, as_of=now,
                                    sec_user_agent=os.getenv("SEC_USER_AGENT"),
                                    cache_dir=args.cache_dir)
        except (OSError, ValueError, TypeError) as exc:
            result = {"status": "BLOCKED", "as_of": now.isoformat(),
                      "reason": "UNIVERSE_CONFIGURATION_INVALID",
                      "detail": type(exc).__name__,
                      "paper": {"mode": "RESEARCH_ONLY", "paper_enabled": False,
                                "paper_eligible": False, "account_creation": False}}
    else:
        user_agent = os.getenv("SEC_USER_AGENT")
        try:
            user_agent = validate_user_agent(user_agent)
            mkd = fetch_mkd_universe(now, base_url=args.mkd_api_base)
            sec = _mapping_for_scan(user_agent, args.cache_dir, args.output_dir, now)
            overrides = []
            if args.confirmed_universe:
                try:
                    with open(args.confirmed_universe, encoding="utf-8") as handle:
                        overrides = json.load(handle)
                except FileNotFoundError:
                    # The automatic exact SEC/MKD join remains usable without
                    # a configured override file; absence is visible below.
                    overrides = []
            discovery = discover_sec_confirmed_universe(
                mkd["items"], sec["records"], as_of=now,
                configured_overrides=overrides,
            )
            result = run_daily_scan(
                discovery["eligible"], as_of=now, sec_user_agent=user_agent,
                cache_dir=args.cache_dir,
            )
            analysis_excluded = result.get("excluded", [])
            result["universe_discovery"] = {
                key: value for key, value in discovery.items() if key != "eligible"
            }
            result["universe_discovery"].update({
                "mkd_source": mkd["source"],
                "mkd_identity_only": mkd["identity_only"],
                "sec_mapping_source": sec["source"],
                "sec_mapping_fetched_at": sec["fetched_at"],
                "sec_mapping_receipt_verified": sec["fetched_at"] is not None,
                "sec_mapping_cached": sec["cached"],
                "confirmed_universe_count": len(discovery["eligible"]),
            })
            result["research_rows_scanned"] = len(discovery["eligible"])
            result["instruments_analyzed"] = discovery["total_mkd_identities"]
            result["excluded_count"] = discovery["excluded_count"] + len(analysis_excluded)
            result["excluded"] = discovery["excluded"] + analysis_excluded
            if not discovery["eligible"]:
                result["status"] = "BLOCKED"
                result["reason"] = "NO_SEC_CONFIRMED_MKD_IDENTITIES"
                result["paper"].update({
                    "status": "BLOCKED", "paper_enabled": False,
                    "paper_eligible": False,
                })
        except (OSError, ValueError, TypeError) as exc:
            result = {"status": "BLOCKED", "as_of": now.isoformat(),
                      "reason": "AUTOMATIC_MKD_SEC_UNIVERSE_DISCOVERY_FAILED",
                      "detail": type(exc).__name__,
                      "paper": {"mode": "RESEARCH_ONLY", "paper_enabled": False,
                                "paper_eligible": False, "account_creation": False}}
    from paper_orchestration import run_paper_orchestration
    enabled = os.getenv("LYNCH_PAPER_AUTOMATION_ENABLED", "").strip().lower() == "true"
    dry_run = os.getenv("LYNCH_PAPER_DRY_RUN", "").strip().lower() == "true"
    result["paper_execution"] = run_paper_orchestration(
        result, dsn=os.getenv("LYNCH_PAPER_DSN"), enabled=enabled, dry_run=dry_run,
    )
    output = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output_dir:
        persist_report(result, args.output_dir)
    if args.output == "-":
        print(output, end="")
    else:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            handle.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
