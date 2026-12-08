"""Fail-closed daily Lynch research refresh; no account or order writes."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
from uuid import UUID

from lynch_strategy import rank_candidate
from research import screen
from sec_download import fetch_companyfacts, resolve_cik, validate_user_agent
from mkd_observations import observed_history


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
            valid_from = date.fromisoformat(item.get("valid_from", ""))
            valid_to = date.fromisoformat(item["valid_to"]) if item.get("valid_to") else None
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
            market = market_reader(
                instrument_id, currency=currency,
                start=now.date() - timedelta(days=14),
                end=now.date() - timedelta(days=1), as_of=now,
            )
            if not isinstance(market, dict):
                raise ValueError("MKD_RESPONSE_INVALID")
            if (market.get("instrument_id") != instrument_id
                    or market.get("paper_eligible") is not False
                    or market.get("point_in_time_verified") is not False):
                raise ValueError("MKD_RESPONSE_PROVENANCE_INVALID")
            observations = market.get("items", [])
            if not observations:
                raise ValueError("MKD_OBSERVATION_UNAVAILABLE")
            quote = observations[-1]
            market_day = date.fromisoformat(quote["date"])
            required_provenance = ("provider", "revision", "source_version",
                                   "published_at", "expected_sessions_after_market")
            missing_provenance = [key for key in required_provenance if key not in quote]
            if missing_provenance:
                raise ValueError("MKD_PROVENANCE_INCOMPLETE:" + ",".join(missing_provenance))
            if (not isinstance(quote["provider"], str) or quote["provider"].strip().lower() != "yahoo"
                    or type(quote["revision"]) is not int or quote["revision"] < 1
                    or not isinstance(quote["source_version"], str) or not quote["source_version"].strip()):
                raise ValueError("MKD_SOURCE_VERSION_OR_REVISION_INVALID")
            if quote.get("currency") != currency:
                raise ValueError("MKD_CURRENCY_MISMATCH")
            if quote.get("quality_status") != "staged_unverified":
                raise ValueError("MKD_QUALITY_NOT_RESEARCH_ELIGIBLE")
            observed = datetime.fromisoformat(quote["observed_at"].replace("Z", "+00:00"))
            published = datetime.fromisoformat(quote["published_at"].replace("Z", "+00:00"))
            if (observed.utcoffset() is None or published.utcoffset() is None
                    or published > observed or observed > now or observed.date() < market_day):
                raise ValueError("MKD_OBSERVATION_TIME_INVALID")
            sessions = quote.get("expected_sessions_after_market")
            if not isinstance(sessions, list):
                raise ValueError("MKD_CALENDAR_PROVENANCE_MISSING")
            scheduled = [date.fromisoformat(day) for day in sessions]
            if any(day <= market_day for day in scheduled):
                raise ValueError("MKD_CALENDAR_PROVENANCE_INVALID")
            if any(market_day < day <= now.date() for day in scheduled):
                raise ValueError("MKD_OBSERVATION_STALE_BY_CALENDAR")
            if (now.date() - market_day).days > 14:
                raise ValueError("MKD_OBSERVATION_STALE")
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
            category = profile.get("category")
            mapped_category = category.lower() if isinstance(category, str) else None
            metrics = {"peg": result.get("peg"), "market_price": quote.get("close")}
            if profile.get("eps_cagr") is not None:
                metrics["eps_growth_pct"] = 100 * profile["eps_cagr"]
            if profile.get("revenue_cagr") is not None:
                metrics["revenue_growth_pct"] = 100 * profile["revenue_cagr"]
            policy = rank_candidate({
                "category": mapped_category,
                "as_of": cutoff.isoformat(),
                "metrics": metrics,
                "evidence": {"market_source": "MKD_OBSERVED", "market_date": quote["date"],
                             "market_published_at": quote["published_at"],
                             "market_observed_at": quote["observed_at"],
                             "expected_sessions_after_market": sessions,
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
                "sec_ticker_mapping": mapping,
                "sec_cache_file": Path(cache_file).name,
                "currency": currency, "score": result["score"],
                "score_basis": result.get("score_method"),
                "metrics": {"peg": result.get("peg"), "eps_cagr": profile.get("eps_cagr"),
                            "revenue_cagr": profile.get("revenue_cagr"),
                            "growth_consistency_score": profile.get("growth_consistency_score")},
                "category": category, "category_policy": policy,
                "category_rejection_reason": policy.get("reason"),
                "fundamentals_cutoff": cutoff.isoformat(),
                "market": {"date": quote["date"], "close": quote["close"],
                           "quality_status": quote["quality_status"],
                           "provider": quote["provider"], "revision": quote["revision"],
                           "source_version": quote["source_version"],
                           "expected_sessions_after_market": sessions,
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
    return {
        "as_of": now.isoformat(), "source_policy": "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD",
        "status": "OK" if ranked else "BLOCKED",
        "reason": None if ranked else "NO_ELIGIBLE_RESEARCH_ROWS",
        "instruments_analyzed": len(rows), "ranked_count": len(ranked),
        "excluded_count": len(rows) - len(ranked), "ranking": ranked,
        "excluded": [r for r in rows if r["status"] != "RESEARCH_RANKED"],
        "persistent_warning": "Données MKD staged_unverified: non certifiées et recherche uniquement. Aucun signal, ordre, compte ou écriture PAPER n'est créé. Toute future simulation PAPER isolée exige provenance Yahoo/version/révision, séance complète au calendrier, devise EUR/USD et horodatages non futurs.",
        "paper": {"mode": "RESEARCH_ONLY", "paper_enabled": False,
                  "paper_eligible": False, "account_creation": False,
                  "reason": "NO_AUTOMATED_FILL_PATH_ENABLED"},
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


def main(argv=None):
    import argparse
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe", default=os.getenv("LYNCHGROWTH_UNIVERSE"))
    parser.add_argument("--cache-dir", default=os.getenv("SEC_CACHE_DIR", str(Path.home()/".cache/lynchgrowth/sec")))
    parser.add_argument("--output", default="-")
    parser.add_argument("--output-dir", default=os.getenv("LYNCHGROWTH_REPORT_DIR"))
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    if not args.universe:
        result = {"status": "BLOCKED", "as_of": now.isoformat(),
                  "reason": "LYNCHGROWTH_UNIVERSE_NOT_CONFIGURED",
                  "paper": {"mode": "RESEARCH_ONLY", "paper_enabled": False,
                            "paper_eligible": False, "account_creation": False}}
    else:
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
