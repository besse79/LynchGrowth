"""Research coverage at an actual receipt cutoff, isolated from the PAPER scan.

The index alias archive must match the original daily exclusions. A later MKD
capture corroborates identities and prices. Publication dates alone never
establish local availability. No daily ranking or order contract is returned.
"""
from collections import Counter
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from functools import lru_cache
import fcntl
import json
import re
from pathlib import Path
import tempfile
import time
import os

from issuer_proof import _instant, alias_study, review_aliases
from market_calendar import expected_sessions
from research_results import _read


def _check_market(proof, captured, cutoff, calendar):
    m = proof["market"]
    for k in ("instrument_id", "symbol", "name", "asset_type", "status", "provider",
              "mic", "currency", "valid_from", "valid_to"):
        if captured["current"][k] != m[k]:
            return "IDENTITY_CHANGED"
    doc = captured["history"]
    if (doc["instrument_id"] != m["instrument_id"] or _instant(doc["as_of"]) != cutoff
            or doc["paper_eligible"] is not False or doc["point_in_time_verified"] is not False):
        return "OBSERVATION_SCOPE_CHANGED"
    for k in ("instrument_id", "symbol", "provider", "mic", "currency", "valid_from", "valid_to"):
        if doc["instrument_identity"][k] != m[k]:
            return "BAR_IDENTITY_CHANGED"
    start = max(cutoff.date() - timedelta(days=14), _instant(m["valid_from"]).date())
    expected = calendar(m["mic"], start, cutoff.date(), as_of=cutoff)
    bars = doc["items"]
    if not expected or [date.fromisoformat(x["date"]) for x in bars] != expected:
        return "SESSION_GAP_OR_STALE_PRICE"
    for bar in bars:
        observed = _instant(bar["observed_at"])
        if (bar["provider"] != m["provider"] or bar["currency"] != m["currency"]
                or bar["quality_status"] != "staged_unverified" or type(bar["revision"]) is not int
                or bar["revision"] < 1 or observed.date() < date.fromisoformat(bar["date"])
                or not _instant(bar["published_at"]) <= observed == _instant(bar["first_available_at"])
                <= _instant(bar["ingested_at"]) <= cutoff):
            return "BAR_PROVENANCE_INVALID"
    # The archived study retained Yahoo floating point closes. MKD stores
    # these same values at eight decimals. Always use the actual MKD close.
    q = proof["quote"]
    if (q["day"] != bars[-1]["date"] or _instant(q["observed_at"]) > cutoff
            or Decimal(str(q["close"])).quantize(Decimal("0.00000001"))
            != Decimal(str(bars[-1]["close"]))):
        return "PRICE_BASIS_OR_PERIOD_CHANGED"
    return None


def _validate_sources(archive, report, cutoff, *, prepared=False):
    scan_at = _instant(report["as_of"])
    identity_at = _instant(archive["as_of"])
    if (cutoff > datetime.now(timezone.utc) or _instant(archive["as_of"]) > cutoff
            or (not prepared and scan_at != identity_at)
            or (prepared and not identity_at <= scan_at <= cutoff)
            or not report["universe_discovery"]["sec_mapping_fetched_at"]
            or _instant(report["universe_discovery"]["sec_mapping_fetched_at"]) > cutoff
            or report["source_policy"] != "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD"
            or report["status"] != "OK"):
        raise ValueError("unavailable source or future cutoff")
    excluded = [x for x in report["excluded"] if x.get("reason") == "SEC_ISSUER_NAME_MISMATCH"]
    by_id = {x["instrument_id"]: x for x in excluded}
    proof_rows = archive["rows"]
    proof_ids = {row["market"]["instrument_id"] for row in proof_rows}
    if (not excluded or len(proof_rows) != len(excluded) or len(by_id) != len(excluded)
            or set(by_id) != proof_ids or any(by_id[r["market"]["instrument_id"]] != r["market"]
                                             for r in proof_rows)):
        raise ValueError("complete original exclusion set required")
    return proof_rows


def collect(archive, report, *, universe_reader=None, market_reader=None, pause=time.sleep):
    """Read only the corroborated subset of the MKD feed, sequentially."""
    now = datetime.now(timezone.utc)
    rows = _validate_sources(archive, report, now)
    return collect_rows(rows, now, universe_reader=universe_reader, market_reader=market_reader, pause=pause)


def collect_rows(rows, now, *, universe_reader=None, market_reader=None, pause=time.sleep):
    """Capture a fresh read-only MKD view without creating a synthetic daily scan."""
    from mkd_sec_universe import fetch_mkd_universe
    from mkd_observations import observed_history
    universe = (universe_reader or fetch_mkd_universe)(now)
    if (universe.get("paper_eligible") is not False or universe.get("identity_only") is not True
            or _instant(universe["as_of"]) != now):
        raise ValueError("unexpected universe cutoff or permissions")
    identities = {r["instrument_id"]: r for r in universe["items"]}
    if len(identities) != len(universe["items"]):
        raise ValueError("duplicate instrument")
    data = {}
    for row, proof in zip(rows, review_aliases(rows, as_of=now.isoformat()), strict=True):
        if (proof["reason"] != "ALIAS_CORROBORATED_FOR_RESEARCH"
                or (row.get("quote") or {}).get("split_review_clear") is not True):
            continue
        key = proof["instrument_id"]
        current = identities.get(key)
        if not current:
            continue
        if any(current[k] != row["market"][k] for k in (
                "symbol", "name", "asset_type", "status", "provider", "mic",
                "currency", "valid_from", "valid_to")):
            data[key] = dict(current=current)
            continue
        pause(0.15)
        history = (market_reader or observed_history)(
            key, currency="USD", mic=proof["mic"], start=now.date()-timedelta(days=14),
            end=now.date()-timedelta(days=1), as_of=now)
        data[key] = dict(current=current, history=history)
    return dict(as_of=now.isoformat(), rows=data)


def build_coverage(archive, report, capture, *, calendar=expected_sessions, review_at=None, private_rows=None):
    """Match the exact exclusions without changing original receipt timestamps.

    A scheduled review may use evidence prepared before the scan. MKD history
    stays bound to its capture cutoff and identities are checked at close too.
    """
    cutoff = _instant(capture["as_of"])
    as_of = review_at or capture["as_of"]
    if review_at is not None and not _instant(archive["as_of"]) <= cutoff <= _instant(report["as_of"]):
        raise ValueError("invalid prepared capture cutoff")
    calendar = lru_cache(maxsize=32)(calendar)
    proof_rows = _validate_sources(archive, report, _instant(as_of), prepared=review_at is not None)
    base = review_aliases(proof_rows, as_of=archive["as_of"])
    current = review_aliases(proof_rows, as_of=as_of)
    ranked = {r["instrument_id"] for r in report["ranking"]}
    issuers = {r["cik"] for r in report["ranking"]}
    observations = []
    blockers = Counter()
    corroborated = 0
    sessions = set()

    def reject(item, reason):
        blockers[reason] += 1
        if private_rows is not None:
            market = item["market"]
            private_rows[market["instrument_id"]] = dict(
                symbol=market.get("symbol"), mic=market.get("mic"),
                blocker=reason, paper_eligible=False)

    for evidence, old, new in zip(proof_rows, base, current, strict=True):
        if old["reason"] != "ALIAS_CORROBORATED_FOR_RESEARCH":
            reject(evidence, old["reason"])
            continue
        if new["reason"] != old["reason"]:
            reject(evidence, new["reason"])
            continue
        key = new["instrument_id"]
        if key in ranked or new["cik"] in issuers:
            reject(evidence, "ALREADY_PRESENT")
            continue
        corroborated += 1
        try:
            if (evidence.get("quote") or {}).get("split_review_clear") is not True:
                reject(evidence, "MARKET_OR_SPLIT_UNRESOLVED")
                continue
            captured = capture["rows"][key]
            failure = _check_market(evidence, captured, cutoff, calendar)
            if failure:
                reject(evidence, failure)
                continue
            mark = captured["history"]["items"][-1]
            sessions.add(mark["date"])
            profile = evidence.get("profile") or {}
            if not profile or profile.get("cik") != new["cik"]:
                reject(evidence, "NO_MATCHED_EPS_PROFILE")
                continue
            if _instant(profile["observed"]) > cutoff:
                reject(evidence, "FUNDAMENTALS_RECEIVED_LATER")
                continue
            if not profile.get("eps_acc"):
                reason = profile.get("profile_state")
                known = {"RESEARCH_CLASSIFICATION_ONLY_NO_SIGNAL",
                         "LATEST_EPS_REVENUE_NOT_FROM_SAME_PROVENANCED_FILING",
                         "INSUFFICIENT_FOUR_YEAR_HISTORY", "NONCONTIGUOUS_FISCAL_HISTORY",
                         "GROWTH_CATEGORY_NOT_RESOLVED"}
                reject(evidence, reason if reason in known else "NO_MATCHED_EPS_PROFILE")
                continue
            quote = dict(evidence["quote"], close=mark["close"], observed_at=mark["observed_at"])
            result = alias_study([dict(evidence, quote=quote)], as_of=capture["as_of"],
                                 explain_scores=True)["rows"][0]
            if "peg" not in result:
                reject(evidence, result["blocker"])
                continue
            observations.append(dict(symbol=result["symbol"], mic=result["mic"], price_date=mark["date"],
                                     market_observed_at=mark["observed_at"], revision=mark["revision"],
                                     facts_observed_at=result["facts_observed_at"], peg=result["peg"],
                                     category=result["category"], score=result["score"],
                                     missing_metrics=result["missing_metrics"],
                                     failed_rules=result["failed_rules"]))
            if private_rows is not None:
                private_rows[key] = dict(observations[-1], paper_eligible=False)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            reject(evidence, "EVIDENCE_UNAVAILABLE")
    if len(sessions) > 1:
        raise ValueError("inconsistent market sessions")
    return dict(status="RESEARCH_ONLY", paper_eligible=False, membership_verified=False,
                scan_at=report["as_of"], as_of=as_of, market_day=next(iter(sessions), None),
                excluded=len(proof_rows), corroborated=corroborated, blockers=dict(blockers),
                peg_count=len(observations), scored_count=sum(r["score"] is not None for r in observations),
                observations=sorted(observations, key=lambda x: x["symbol"]))


def write_snapshot(directory, result, *, keep_history=False):
    """Atomic, private and separate from latest.json and forward.json."""
    directory = Path(directory)
    content = json.dumps(result, allow_nan=False, sort_keys=True).encode()
    if len(content) + 65 > 2_000_000:
        raise ValueError("coverage snapshot too large")
    digest = sha256(content).hexdigest()
    target = directory / "issuer-coverage.json"
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        previous = read_snapshot(directory)
        if previous["status"] == "INVALID":
            raise ValueError("invalid existing coverage")
        if previous["status"] != "UNAVAILABLE":
            old = _read(target, 2_000_000)
            current = old.split(b"\n", 1)[0].decode()
            if digest == current:
                return digest
            if _instant(result["as_of"]) <= _instant(previous["as_of"]):
                raise ValueError("refusing a stale or conflicting coverage snapshot")
            if keep_history:
                history = directory / ("issuer-coverage-" + current + ".json")
                try:
                    os.link(target, history, follow_symlinks=False)
                except FileExistsError:
                    if _read(history, 2_000_000) != old:
                        raise ValueError("conflicting coverage history")
                os.fsync(fd)
        _publish(directory, target, digest, content)
        os.fsync(fd)
        return digest
    finally:
        os.close(fd)


def _publish(directory, target, digest, content):
    with tempfile.NamedTemporaryFile("wb", dir=directory, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(digest.encode() + b"\n" + content)
            out.flush()
            os.fsync(out.fileno())
            _summary(content)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def read_snapshot(directory):
    """Only return aggregate counts and display fields. Never expose source files."""
    try:
        digest, raw = _read(Path(directory)/"issuer-coverage.json", 2_000_000).split(b"\n", 1)
        if sha256(raw).hexdigest().encode() != digest:
            raise ValueError("invalid digest")
        return _summary(raw)
    except FileNotFoundError:
        return {"status": "UNAVAILABLE"}
    except (OSError, KeyError, TypeError, ValueError, AttributeError, ArithmeticError, RecursionError):
        return {"status": "INVALID"}


def _summary(raw):
    data = json.loads(raw)
    rows = data["observations"]
    counts = data["blockers"]
    if data["market_day"] is not None:
        date.fromisoformat(data["market_day"])
    if (not isinstance(rows, list) or not isinstance(counts, dict)
            or any(not re.fullmatch(r"[A-Z0-9_]{1,80}", k) for k in counts)
            or any(type(data[k]) is not int for k in
                   ("peg_count", "corroborated", "excluded", "scored_count"))
            or data["status"] != "RESEARCH_ONLY" or data["paper_eligible"] is not False
            or data["membership_verified"] is not False
            or not _instant(data["scan_at"]) <= _instant(data["as_of"]) <= datetime.now(timezone.utc)
            or data["peg_count"] != len(rows)
            or not len(rows) <= data["corroborated"] <= data["excluded"]
            or len(rows) != len({r["symbol"] for r in rows})
            or any(type(n) is not int or n < 0 for n in counts.values())
            or sum(counts.values()) + len(rows) != data["excluded"]
            or data["scored_count"] != sum(r["score"] is not None for r in rows)):
        raise ValueError("inconsistent coverage summary")
    for row in rows:
        day = date.fromisoformat(row["price_date"])
        observed = _instant(row["market_observed_at"])
        errors = row["missing_metrics"] + row["failed_rules"]
        if (not isinstance(errors, list) or not all(re.fullmatch(r"[a-zA-Z0-9_]{1,80}", e) for e in errors)
                or not re.fullmatch(r"[A-Z0-9.-]{1,16}", row["symbol"])
                or not re.fullmatch(r"[A-Z_]{1,32}", row["category"])
                or bool(errors) != (row["score"] is None)
                or row["price_date"] != data["market_day"] or day > observed.date()
                or max(observed, _instant(row["facts_observed_at"])) > _instant(data["as_of"])
                or row["mic"] not in ("XNAS", "XNYS") or type(row["revision"]) is not int
                or row["revision"] < 1 or type(row["peg"]) not in (int, float) or row["peg"] <= 0
                or (row["score"] is not None and
                    (type(row["score"]) not in (int, float) or not 0 <= row["score"] <= 100))):
            raise ValueError("invalid coverage observation")
    summary = {k: data[k] for k in ("status", "paper_eligible", "membership_verified",
                                   "scan_at", "as_of", "market_day", "excluded", "corroborated",
                                   "peg_count", "scored_count", "blockers")}
    summary["observations"] = [{k: row[k] for k in ("symbol", "mic", "peg", "category", "score",
                                                      "missing_metrics", "failed_rules",
                                                      "price_date", "facts_observed_at",
                                                      "market_observed_at", "revision")} for row in rows]
    json.dumps(summary, allow_nan=False)
    return summary


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "report"):
        parser.add_argument("--" + name, type=Path, required=True)
        parser.add_argument("--" + name + "-sha256", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", type=Path)
    mode.add_argument("--collect", action="store_true")
    parser.add_argument("--capture-sha256")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    inputs, sources = {}, {}
    if args.collect and args.capture_sha256:
        parser.error("capture digest belongs to a saved capture")
    for key in (("archive", "report") if args.collect else ("archive", "report", "capture")):
        payload = _read(getattr(args, key), 64_000_000)
        sources[key] = sha256(payload).hexdigest()
        if sources[key] != getattr(args, key + "_sha256"):
            parser.error("incorrect source digest for " + key)
        inputs[key] = json.loads(payload)
    if args.collect:
        inputs["capture"] = collect(**inputs)
        raw = json.dumps(inputs["capture"], allow_nan=False, sort_keys=True).encode()
        sources["capture"] = sha256(raw).hexdigest()
        # A separate immutable capture supports inspection after feed changes.
        filename = args.output_dir / ("issuer-capture-" + sources["capture"] + ".json")
        fd = os.open(filename, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    result = build_coverage(**inputs)
    result["sources"] = sources
    print(write_snapshot(args.output_dir, result))


if __name__ == "__main__":
    main()
