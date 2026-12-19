"""Private exclusion matrix. Reconstruct only a previously published research close."""
import json
from pathlib import Path
import sys
from issuer_coverage import build_coverage
from issuer_job import LIMIT, _close, _digest, _inbox, _package, _read, _utc


def reconstruct(directory):
    path = directory / "issuer-coverage.json"
    original = _read(path, 2_000_000)
    digest, raw = original.split(b"\n", 1)
    if _digest(raw).encode() != digest:
        raise ValueError("coverage digest")
    saved = json.loads(raw)
    report, scan, close, sources = _close(directory, _utc(saved["as_of"]))
    package, sources["manifest"] = _package(directory, scan)
    if sources != saved["sources"]:
        raise ValueError("unmatched close")
    rows = {}
    replay = build_coverage(**package, report=report, review_at=close.isoformat(),
                            private_rows=rows)
    if (dict(replay, sources=sources) != saved or len(rows) != saved["excluded"]
            or _digest(_read(directory / "latest.json", LIMIT)) != sources["report"]
            or _digest(_read(directory / "forward.json", LIMIT)) != sources["close"]
            or _digest(_read(_inbox(directory) / "ready.json", 2048)) != sources["manifest"]
            or _read(path, 2_000_000) != original):
        raise ValueError("coverage changed")
    from issuer_tasks import tasks
    for evidence in package["archive"]["rows"]:
        row = rows[evidence["market"]["instrument_id"]]
        try:
            mark = None
            if "peg" in row:
                key = evidence["market"]["instrument_id"]
                mark = package["capture"]["rows"][key]["history"]["items"][-1]
            review = tasks(_inbox(directory), evidence, row, mark)
        except (ValueError, KeyError, TypeError, OSError, EOFError, ArithmeticError):
            review = dict(tasks=["VERIFY_SOURCE"], paper_eligible=False)
        if review:
            row["review"] = review
    if (_read(path, 2_000_000) != original
            or _digest(_read(directory / "latest.json", LIMIT)) != sources["report"]
            or _digest(_read(directory / "forward.json", LIMIT)) != sources["close"]
            or _digest(_read(_inbox(directory) / "ready.json", 2048)) != sources["manifest"]):
        raise ValueError("coverage changed during annual checks")
    return dict(paper_eligible=False, as_of=saved["as_of"], digest=digest.decode(),
                sources=sources, rows=rows)


if __name__ == "__main__":
    print(json.dumps(reconstruct(Path(sys.argv[1])), sort_keys=True, allow_nan=False))
