"""Publish only a separate, digest-addressed LG supplement after an observed close."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile

from issuer_job import _read
from supplemental_scores import generate


def publish(reports, folder, archive, now):
    if not archive.is_dir() or archive.is_symlink() or archive.stat().st_mode & 0o077:
        raise ValueError("private archive required")
    raw = _read(reports/"issuer-coverage.json", 2_000_000)
    digest, body = raw.split(b"\n", 1)
    if hashlib.sha256(body).hexdigest().encode() != digest:
        raise ValueError("unverified coverage")
    selected = []
    for path in (reports/"private-matrices").glob("*.json"):
        data = json.loads(_read(path, 8_000_000))
        if (data.get("digest") == digest.decode() and data.get("as_of") == json.loads(body)["as_of"]
                and all("valuation" in r.get("review", {}) for r in data["rows"].values() if "peg" in r)):
            selected.append(path)
    if len(selected) != 1:
        raise ValueError("missing or ambiguous completed matrix")
    result = generate(selected[0], reports/"issuer-inbox", folder, now)
    if _read(reports/"issuer-coverage.json", 2_000_000) != raw:
        raise ValueError("close changed")
    payload = json.dumps(result, sort_keys=True, allow_nan=False).encode() + b"\n"
    dest = archive/(hashlib.sha256(payload).hexdigest()+".json")
    with tempfile.NamedTemporaryFile(dir=archive) as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, dest)
        except FileExistsError:
            if dest.is_symlink() or dest.read_bytes() != payload:
                raise ValueError("archive conflict")
    return dest


if __name__ == "__main__":
    os.umask(0o077)
    reports, folder, archive = map(Path, sys.argv[1:])
    print(publish(reports, folder, archive, datetime.now(timezone.utc)))
