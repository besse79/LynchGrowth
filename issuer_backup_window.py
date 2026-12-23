"""Research-only fallback after a complete enumeration with EXSA.DE alone missing."""
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

from issuer_job import _read


def allowed(report, stamp, now):
    if any(t.utcoffset() is None for t in (stamp, now)):
        raise ValueError("unqualified clock")
    local = now.astimezone(ZoneInfo("Europe/Paris"))
    day = now.astimezone(timezone.utc).date()
    stamp = stamp.astimezone(timezone.utc)
    errors = report.get("errors")
    return (1 <= local.weekday() <= 4 and 15*60 <= local.hour*60 + local.minute < 15*60+10
            and stamp.date() == day and stamp.hour >= 13 and stamp <= now
            and report.get("end_exclusive") == str(day) and report.get("success") is False
            and report.get("dry_run") is False and type(report.get("expected")) is int
            and type(report.get("processed")) is int and report["processed"] == report["expected"]
            and report["expected"] > 1 and report.get("failed") == ["EXSA.DE"]
            and isinstance(errors, list) and len(errors) == 3
            and all(isinstance(e, dict) and e.get("symbol") == "EXSA.DE"
                    and e.get("mic") == "XETR" and e.get("currency") == "EUR"
                    and e.get("type") == "IncompleteYahooCandle" and e.get("attempt") == i
                    for i, e in enumerate(errors, 1)))


def run(root, evidence, *, clock=lambda: datetime.now(timezone.utc), execute=subprocess.run):
    now = clock()
    day = now.astimezone(timezone.utc).date()
    reports = root / "paper-ledgers/reports/lynchgrowth"
    incoming = reports / "issuer-inbox"
    with (evidence / "daily-eod.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        paths = sorted(evidence.glob(day.strftime("daily-%Y%m%dT??????Z.json")))
        if not paths or any(incoming.glob("build-" + str(day) + "-*")):
            return False
        path = paths[-1]
        stamp = datetime.strptime(path.name, "daily-%Y%m%dT%H%M%SZ.json").replace(tzinfo=timezone.utc)
        data = json.loads(_read(path, 8_000_000))
        if not allowed(data, stamp, clock()):
            return False
        ready = incoming / "ready.json"
        if ready.is_symlink():
            raise ValueError("invalid receipt")
        if ready.exists():
            seen = datetime.fromisoformat(json.loads(_read(ready, 2048))["received_at"])
            if seen.utcoffset() is None or seen > now:
                raise ValueError("invalid clock")
            if seen.astimezone(timezone.utc).date() == day:
                return False
        # The normal producer still verifies all per-listing histories, prices,
        # timestamps, split reviews, identity receipts and SEC documents.
        execute(["/usr/bin/python3", "-I", "-B", str(root / "ops-2252/lg-issuer/produce.py")],
                check=True, timeout=850)
        return True


if __name__ == "__main__":
    print("producer invoked", run(Path.home() / "trading-factory-closure",
                                  Path.home() / "market-data-hub/evidence"))
