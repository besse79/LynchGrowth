"""Offline publication of research observations after a successful daily close."""
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from issuer_coverage import build_coverage, write_snapshot
from issuer_proof import _instant, review_aliases
from market_calendar import expected_sessions
from research_results import _read

UTC = timezone.utc
LIMIT = 16_000_000
REASONS = {
    "NO_PACKAGE", "STALE_PACKAGE", "INVALID_PACKAGE", "UNVERIFIED_CLOSE",
    "STALE_PROOF", "INCOMPLETE_MARKET", "NO_OBSERVATIONS", "SOURCE_CHANGED",
    "PUBLICATION_FAILED", "TIMEOUT", "WORKER_FAILED", "PUBLISHED",
}
# Remaining exclusions are expected outcomes of the same identity and category
# controls as the manual review. Other evidence gaps must not replace a study.
EXPECTED_BLOCKERS = {
    "NAME_NOT_PROVEN", "DUPLICATE_ISSUER_OR_LISTING", "COMMON_STOCK_UNPROVEN",
    "UNSUPPORTED_CALENDAR", "EVIDENCE_INVALID", "MARKET_OR_SPLIT_UNRESOLVED",
    "LATEST_EPS_REVENUE_NOT_FROM_SAME_PROVENANCED_FILING", "INSUFFICIENT_FOUR_YEAR_HISTORY",
    "NONCONTIGUOUS_FISCAL_HISTORY", "GROWTH_CATEGORY_NOT_RESOLVED",
    "RESEARCH_CLASSIFICATION_ONLY_NO_SIGNAL", "PEG_UNAVAILABLE", "NO_MATCHED_EPS_PROFILE",
    "ALREADY_PRESENT",
}


class Blocked(Exception):
    pass


def _utc(value):
    return _instant(value).astimezone(UTC)


def _digest(raw):
    return sha256(raw).hexdigest()


def _write(path, data, *, immutable=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            if immutable:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    if _read(path, LIMIT) != data:
                        raise ValueError("conflicting archived evidence")
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _inbox(directory):
    inbox = directory / "issuer-inbox"
    if inbox.is_symlink() or not inbox.is_dir() or inbox.stat().st_mode & 0o077:
        raise ValueError("private inbox required")
    return inbox


def stage(directory, *, archive, archive_sha256, capture, capture_sha256):
    """Stage trusted inputs by digest. Never alter their as_of values."""
    inbox = _inbox(directory)
    manifest = {}
    times = []
    for name, path, digest in (("archive", archive, archive_sha256),
                               ("capture", capture, capture_sha256)):
        raw = _read(path, LIMIT)
        if _digest(raw) != digest:
            raise ValueError("evidence digest mismatch")
        times.append(_utc(json.loads(raw)["as_of"]))
        _write(inbox / (digest + ".json"), raw, immutable=True)
        manifest[name] = digest
    now = datetime.now(UTC)
    if not times[0] <= times[1] <= now or times[0].date() != now.date():
        raise ValueError("fresh same-day evidence required")
    manifest["received_at"] = now.isoformat()
    raw = json.dumps(manifest, sort_keys=True).encode()
    _write(inbox / (_digest(raw) + ".manifest"), raw, immutable=True)
    _write(inbox / "ready.json", raw)


def _package(directory, scan):
    inbox = _inbox(directory)
    try:
        raw = _read(inbox / "ready.json", 2048)
    except FileNotFoundError:
        raise Blocked("NO_PACKAGE")
    if _read(inbox / (_digest(raw) + ".manifest"), 2048) != raw:
        raise Blocked("INVALID_PACKAGE")
    manifest = json.loads(raw)
    received = _utc(manifest["received_at"])
    if received > scan or received.date() != scan.date():
        raise Blocked("STALE_PACKAGE")
    package = {}
    for key in ("archive", "capture"):
        digest = manifest[key]
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise Blocked("INVALID_PACKAGE")
        payload = _read(inbox / (digest + ".json"), LIMIT)
        if _digest(payload) != digest:
            raise Blocked("INVALID_PACKAGE")
        package[key] = json.loads(payload)
    identity = _utc(package["archive"]["as_of"])
    capture = _utc(package["capture"]["as_of"])
    if not identity <= capture <= received or identity.date() != scan.date():
        raise Blocked("STALE_PACKAGE")
    return package, _digest(raw)


def _fresh_sources(archive, capture, review_at, calendar):
    # The job uses a conservative one-cycle freshness policy. An older filing
    # can still be valid, but the latest version must have been checked today.
    identity = _utc(archive["as_of"])
    market = _utc(capture["as_of"])
    proofs = review_aliases(archive["rows"], as_of=archive["as_of"])
    sessions = {}
    for row, proof in zip(archive["rows"], proofs, strict=True):
        if proof["reason"] != "ALIAS_CORROBORATED_FOR_RESEARCH":
            continue
        receipts = (row["listing_observed_at"], row["constituent_observed_at"],
                    row["submissions"]["observed_at"])
        if any(_utc(t).date() != identity.date() or _utc(t) > identity for t in receipts):
            raise Blocked("STALE_PROOF")
        q = row.get("quote") or {}
        if q.get("split_review_clear") is not True:
            continue
        facts = row.get("profile")
        if facts and (_utc(facts["observed"]).date() != identity.date()
                      or _utc(facts["observed"]) > market):
            raise Blocked("STALE_PROOF")
        mic = proof["mic"]
        if mic not in sessions:
            days = calendar(mic, review_at.date() - timedelta(days=14),
                            review_at.date(), as_of=review_at)
            if not days:
                raise Blocked("INCOMPLETE_MARKET")
            sessions[mic] = days[-1].isoformat()
        if (q["day"] != sessions[mic] or _utc(q["observed_at"]) > market
                or proof["instrument_id"] not in capture["rows"]):
            raise Blocked("INCOMPLETE_MARKET")


def _close(directory, now):
    raw = _read(directory / "latest.json", LIMIT)
    state = _read(directory / "forward.json", LIMIT)
    report = json.loads(raw)
    forward = json.loads(state)
    scan, close = _utc(report["as_of"]), _utc(forward["at"])
    metadata = report["universe_discovery"]
    if (not now - timedelta(hours=2) <= scan <= close <= now
            or scan.date() != now.date() or report["status"] != "OK"
            or report["paper_execution"]["status"] != "NO_SIGNAL"
            or forward["real_orders"] != 0
            or forward["valuation"]["valuation_date"] != close.date().isoformat()
            or metadata["mkd_identity_only"] is not True or metadata["paper_eligible"] is not False
            or metadata["sec_mapping_receipt_verified"] is not True
            or metadata["sec_mapping_source"] != "SEC_COMPANY_TICKERS"
            or metadata["mkd_source"] != "MKD_READ_ONLY_UNIVERSE"
            or _utc(metadata["as_of"]) != scan
            or scan.date() != _utc(metadata["sec_mapping_fetched_at"]).date()
            or _utc(metadata["sec_mapping_fetched_at"]) > close):
        raise Blocked("UNVERIFIED_CLOSE")
    return report, scan, close, {"report": _digest(raw), "close": _digest(state)}


def publish(directory, *, now, calendar=expected_sessions):
    """Use only the committed files. No database or market client is opened."""
    try:
        report, scan, close, sources = _close(directory, now)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        raise Blocked("UNVERIFIED_CLOSE")
    package, sources["manifest"] = _package(directory, scan)
    _fresh_sources(**package, review_at=close, calendar=calendar)
    result = build_coverage(**package, report=report, review_at=close.isoformat(), calendar=calendar)
    if set(result["blockers"]) - EXPECTED_BLOCKERS:
        raise Blocked("INCOMPLETE_MARKET")
    if not result["observations"]:
        raise Blocked("NO_OBSERVATIONS")
    if (_digest(_read(directory / "latest.json", LIMIT)) != sources["report"]
            or _digest(_read(directory / "forward.json", LIMIT)) != sources["close"]
            or _digest(_read(_inbox(directory) / "ready.json", 2048)) != sources["manifest"]):
        raise Blocked("SOURCE_CHANGED")
    result["sources"] = sources
    try:
        write_snapshot(directory, result, keep_history=True)
    except (ValueError, OSError):
        raise Blocked("PUBLICATION_FAILED")
    return "PUBLISHED"


def _receipt(directory, status, now):
    event = {"status": status, "attempted_at": now.isoformat()}
    raw = json.dumps(event, sort_keys=True).encode()
    _write(directory / ("issuer-attempt-" + _digest(raw) + ".json"), raw, immutable=True)
    _write(directory / "issuer-attempt.json", raw)
    return event


def enabled(directory):
    if not (directory / "issuer-inbox").exists():
        return False
    try:
        return _read(_inbox(directory) / "enabled", 64) == b"RESEARCH_ONLY\n"
    except FileNotFoundError:
        return False


def read_attempt(directory):
    directory = Path(directory)
    try:
        if not enabled(directory):
            return {"status": "DISABLED"}
    except (OSError, ValueError):
        return {"status": "DISABLED"}
    try:
        raw = _read(directory / "issuer-attempt.json", 512)
    except FileNotFoundError:
        return {"status": "WAITING"}
    except (OSError, ValueError):
        return {"status": "INVALID"}
    try:
        event = json.loads(raw)
        if (event["status"] not in REASONS or _utc(event["attempted_at"]) > datetime.now(UTC)
                or _read(directory / ("issuer-attempt-" + _digest(raw) + ".json"), 512) != raw):
            raise ValueError("invalid event")
        return {"status": event["status"], "attempted_at": event["attempted_at"]}
    except (KeyError, AttributeError, OSError, TypeError, ValueError):
        return {"status": "INVALID"}


def after_close(directory):
    """Separate process, no inherited credentials or descriptors, hard deadline."""
    if not enabled(directory):
        return
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-s", str(Path(__file__).resolve()),
             "review", str(directory.resolve())],
            env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "LC_ALL": "C.UTF-8"},
            close_fds=True, cwd=Path(__file__).resolve().parent,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=20)
        if result.returncode == 0:
            return
        status = "WORKER_FAILED"
    except subprocess.TimeoutExpired:
        status = "TIMEOUT"
    except OSError:
        status = "WORKER_FAILED"
    _receipt(directory, status, datetime.now(UTC))


def _worker(directory):
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (12, 12))

    def offline(event, args):
        if event.startswith("socket.") or event == "subprocess.Popen":
            raise PermissionError("offline research only")

    sys.addaudithook(offline)
    if not enabled(directory):
        return
    fd = os.open(_inbox(directory), os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        now = datetime.now(UTC)
        try:
            status = publish(directory, now=now)
        except Blocked as exc:
            status = str(exc)
        except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError, ArithmeticError):
            status = "INVALID_PACKAGE"
        _receipt(directory, status, now)
    finally:
        os.close(fd)


if __name__ == "__main__":
    from argparse import ArgumentParser
    parser = ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    review = modes.add_parser("review")
    review.add_argument("directory", type=Path)
    prepare = modes.add_parser("stage")
    prepare.add_argument("directory", type=Path)
    for name in ("archive", "capture"):
        prepare.add_argument("--" + name, type=Path, required=True)
        prepare.add_argument("--" + name + "-sha256", required=True)
    inputs = vars(parser.parse_args())
    if inputs.pop("action") == "stage":
        stage(**inputs)
    else:
        _worker(**inputs)
