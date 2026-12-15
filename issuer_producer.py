"""Build the same-day, research-only issuer package before the scheduled scan."""
from datetime import datetime, date, timedelta, timezone
from functools import lru_cache
import fcntl
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from issuer_coverage import collect_rows, _check_market
from issuer_job import enabled, stage, _fresh_sources, _inbox, _utc
from issuer_proof import alias_study, review_aliases
from issuer_sources import NASDAQ, CONSTITUENTS, listings, submission, quote, profile
from market_calendar import expected_sessions
from mkd_sec_universe import SEC_TICKERS_URL, _ticker_records, discover_sec_confirmed_universe, fetch_mkd_universe
from sec_download import SEC_URL, validate_user_agent

UTC = timezone.utc
PARIS = ZoneInfo("Europe/Paris")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("unexpected source redirect")


def _now():
    return datetime.now(UTC)


def _window(day, now):
    hour = now.astimezone(PARIS)
    if day != now.date() or not (11*60+10 <= hour.hour*60+hour.minute < 15*60+20):
        raise ValueError("outside the same-day collection window")


def _agent(path):
    lines = path.read_text().splitlines()
    values = [shlex.split(line.split("=", 1)[1]) for line in lines if line.startswith("SEC_USER_AGENT=")]
    if len(values) != 1 or len(values[0]) != 1:
        raise ValueError("SEC contact configuration required")
    return validate_user_agent(values[0][0])


def _dump(path, document):
    raw = json.dumps(document, allow_nan=False, sort_keys=True).encode()
    with path.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    return sha256(raw).hexdigest()


class Fresh:
    """Fixed sources, serialized SEC requests, no contact header on other hosts."""
    def __init__(self, path, day, contact):
        self.path, self.day, self.contact = path, day, contact
        self.opener = build_opener(NoRedirect)
        self.next_sec = 0

    def read(self, name, url, *, sec=False):
        _window(self.day, _now())
        if sec:
            is_cik = name.isascii() and name.isdecimal() and 1 <= len(name) <= 10 and name[0] != "0"
            if not ((name == "tickers" and url == SEC_TICKERS_URL)
                    or (is_cik and url == SEC_URL.format(cik=int(name)))):
                raise ValueError("unexpected SEC target")
            time.sleep(max(0, self.next_sec - time.monotonic()))
            self.next_sec = time.monotonic() + 0.6
        elif (name, url) not in (("nasdaq", NASDAQ), ("sp_dataset", CONSTITUENTS)):
            raise ValueError("unexpected directory target")
        request = Request(url, headers={"User-Agent": self.contact if sec else "LynchGrowth Research/1.0",
                                        "Accept-Encoding": "identity", "Cache-Control": "no-cache"})
        limit = 20_000_000 if sec else 8_000_000
        with self.opener.open(request, timeout=30) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError("unexpected source response")
            raw = response.read(limit+1)
        received = _now()
        _window(self.day, received)
        if not raw or len(raw)>limit:
            raise ValueError("invalid source length")
        digest = sha256(raw).hexdigest()
        with (self.path/(name+".gz")).open("xb") as f:
            f.write(gzip.compress(raw, compresslevel=2))
        receipt = dict(url=url, observed_at=received.isoformat(), sha256=digest)
        _dump(self.path/(name+".receipt"), receipt)
        return raw, receipt


def _universe(now):
    return fetch_mkd_universe(now, base_url="http://127.0.0.1:8100")


def _rows(root, feed, universe, as_of):
    raw, receipt = feed.read("nasdaq", NASDAQ)
    nasdaq = listings(raw, "|", {"Symbol","Security Name","Listing Exchange","Nasdaq Traded","ETF","Test Issue"})
    raw, ref = feed.read("sp_dataset", CONSTITUENTS)
    constituents = listings(raw, ",", {"Symbol","CIK","Security"})
    raw, mapping = feed.read("tickers", SEC_TICKERS_URL, sec=True)
    records = _ticker_records(json.loads(raw))
    when = as_of()
    for r in (receipt, ref, mapping):
        if _utc(r["observed_at"]).date() != when.date() or _utc(r["observed_at"]) > when:
            raise ValueError("stale directory receipt")
    mkd = universe(when)
    if (mkd.get("identity_only") is not True or mkd.get("paper_eligible") is not False
            or _utc(mkd["as_of"]) != when):
        raise ValueError("unexpected MKD identity response")
    source = discover_sec_confirmed_universe(mkd["items"], records, as_of=when)
    rows, references = [], set()
    for m in source["excluded"]:
        if m["reason"] != "SEC_ISSUER_NAME_MISMATCH":
            continue
        sub, _ = submission(root, m, when)
        references.add(sub["reference_sha256"])
        rows.append(dict(market=m, submissions=sub, listing=nasdaq.get(m["symbol"], {}),
                         listing_sha256=receipt["sha256"], listing_observed_at=receipt["observed_at"],
                         constituent=constituents.get(m["symbol"], {}), constituent_sha256=ref["sha256"],
                         constituent_observed_at=ref["observed_at"]))
    if not rows or len(references) != 1:
        raise ValueError("missing or mixed SEC archive")
    return dict(as_of=when.isoformat(), rows=rows, sec_mapping=mapping, paper_eligible=False)


def _enrich(root, feed, archive, calendar):
    when = _utc(archive["as_of"])
    rows = archive["rows"]
    proofs = review_aliases(rows, as_of=archive["as_of"])
    requested = []
    for row, proof in zip(rows, proofs, strict=True):
        if proof["reason"] != "ALIAS_CORROBORATED_FOR_RESEARCH":
            continue
        days = calendar(proof["mic"], when.date()-timedelta(days=14), when.date(), as_of=when)
        row["quote"] = quote(root, row["market"], when, days)
        if row["quote"]["split_review_clear"]:
            requested.append(row)
    if not requested:
        raise ValueError("no eligible evidence")
    for row in requested:
        original, recent = submission(root, row["market"], when)
        if original != row["submissions"]:
            raise ValueError("SEC archive changed")
        cik = original["cik"]
        raw, facts = feed.read(str(cik), SEC_URL.format(cik=cik), sec=True)
        row["profile"] = profile(json.loads(raw), recent, row["quote"], cik,
                                 facts["observed_at"], facts["sha256"], original["observed_at"])


def prepare(directory, root, path, feed, day, *, universe=_universe, history=None,
            clock=_now, calendar=expected_sessions, pause=time.sleep):
    """Stage only after checks of the archive, split evidence, receipts and MKD bars."""
    calendar = lru_cache(maxsize=32)(calendar)
    _window(day, clock())
    if not enabled(directory):
        raise ValueError("issuer job disabled")
    feed.phase = "directories and submissions"
    archive = _rows(root, feed, universe, clock)
    feed.phase = "Yahoo and SEC profiles"
    _enrich(root, feed, archive, calendar)
    capture_at = clock()
    _window(day, capture_at)
    rows = archive["rows"]
    feed.phase = "MKD comparison"
    capture = collect_rows(rows, capture_at, universe_reader=universe, market_reader=history, pause=pause)
    _fresh_sources(archive, capture, capture_at, calendar)
    for row in rows:
        if not row.get("quote", {}).get("split_review_clear"):
            continue
        item = capture["rows"][row["market"]["instrument_id"]]
        conflict = _check_market(row, item, capture_at, calendar)
        if conflict:
            raise ValueError(conflict)
    study = alias_study(rows, as_of=capture["as_of"])
    if not study["peg_count"]:
        raise ValueError("no verified ratios")
    feed.phase = "local staging"
    a, c = path/"archive.json", path/"capture.json"
    ad, cd = _dump(a, archive), _dump(c, capture)
    _window(day, clock())
    stage(directory, archive=a, archive_sha256=ad, capture=c, capture_sha256=cd)
    return dict(status="STAGED_FOR_RESEARCH", paper_eligible=False, excluded=len(rows),
                corroborated=study["reasons"].get("ALIAS_CORROBORATED_FOR_RESEARCH", 0),
                captured=len(capture["rows"]), peg=study["peg_count"], scored=study["scored_count"],
                split_blocked=sum(r.get("quote",{}).get("split_review_clear") is False for r in rows),
                archive_sha256=ad, capture_sha256=cd)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--reports", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--sec-env", type=Path, required=True)
    args = parser.parse_args()
    feed = None
    os.umask(0o077)
    try:
        _window(args.date, _now())
        root = args.evidence/args.date.isoformat()
        if not (root/"issuer-alerts").is_dir():
            raise ValueError("daily submission archive missing")
        inbox = _inbox(args.reports)
        fd = os.open(inbox, os.O_DIRECTORY | os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = Path(tempfile.mkdtemp(prefix="build-"+args.date.isoformat()+"-", dir=inbox))
            feed = Fresh(path, args.date, _agent(args.sec_env))
            print(json.dumps(prepare(args.reports, root, path, feed, args.date), sort_keys=True))
        finally:
            os.close(fd)
    except HTTPError as exc:
        parser.exit(1, f"remote source rejected request ({exc.code}), staging aborted\n")
    except Exception as exc:
        parser.exit(1, f"{type(exc).__name__} during {getattr(feed, 'phase', 'setup')}, staging aborted\n")


if __name__ == "__main__":
    main()
