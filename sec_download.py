"""Free SEC Company Facts downloader with an explicit contact User-Agent."""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

SEC_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"


def validate_user_agent(user_agent):
    """Validate an explicit SEC contact before any request."""
    if not isinstance(user_agent, str):
        raise ValueError("SEC_USER_AGENT must contain an application name and contact email")
    normalized = user_agent.strip()
    if not normalized or "@" not in normalized or len(normalized) < 12:
        raise ValueError("SEC_USER_AGENT must contain an application name and contact email")
    return normalized


def fetch_companyfacts(cik, user_agent, cache_dir, opener=urlopen):
    if type(cik) is not int or not 1 <= cik <= 9_999_999_999:
        raise ValueError("CIK must be an integer between 1 and 9999999999")
    user_agent = validate_user_agent(user_agent)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"CIK{cik:010d}.json"
    request = Request(SEC_URL.format(cik=cik), headers={
        "User-Agent": user_agent.strip(), "Accept": "application/json",
    })
    with opener(request, timeout=25) as response:
        payload = response.read(20_000_001)
    if len(payload) > 20_000_000:
        raise ValueError("SEC response exceeds size limit")
    document = json.loads(payload)
    if (not isinstance(document, dict) or type(document.get("cik")) is not int
            or document["cik"] != cik or not isinstance(document.get("facts"), dict)):
        raise ValueError("SEC response has an invalid or mismatched CIK")
    temporary = None
    try:
        with NamedTemporaryFile(dir=cache_dir, prefix=target.name + ".", suffix=".tmp",
                               delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return document, target

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_TICKERS_CACHE_SECONDS = 24 * 60 * 60


def resolve_cik(ticker, user_agent, cache_dir, opener=urlopen, now=None):
    """Resolve a current ticker through SEC's public mapping; never infer MKD IDs."""
    if not isinstance(ticker, str):
        raise ValueError("ticker must be text")
    ticker = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,14}", ticker):
        raise ValueError("invalid ticker")
    user_agent = validate_user_agent(user_agent)

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / "company_tickers.json"
    timestamp = time.time() if now is None else float(now)
    cached = False
    if target.is_file():
        age = timestamp - target.stat().st_mtime
        if 0 <= age <= SEC_TICKERS_CACHE_SECONDS:
            payload = target.read_bytes()
            cached = True
        else:
            payload = None
    else:
        payload = None

    if payload is None:
        request = Request(SEC_TICKERS_URL, headers={
            "User-Agent": user_agent.strip(), "Accept": "application/json",
        })
        with opener(request, timeout=25) as response:
            payload = response.read(10_000_001)
        if len(payload) > 10_000_000:
            raise ValueError("SEC ticker mapping exceeds size limit")
        # Validate before replacing a usable cache.
        records = json.loads(payload)
        if not isinstance(records, (dict, list)):
            raise ValueError("SEC ticker mapping has an invalid shape")
        temporary = None
        try:
            with NamedTemporaryFile(dir=cache_dir, prefix="company_tickers.",
                                   suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        timestamp = time.time()

    records = json.loads(payload)
    values = records.values() if isinstance(records, dict) else records
    matches = []
    for row in values:
        if not isinstance(row, dict):
            continue
        row_ticker = row.get("ticker")
        cik = row.get("cik_str", row.get("cik"))
        title = row.get("title")
        if (isinstance(row_ticker, str) and row_ticker.strip().upper() == ticker
                and type(cik) is int and 1 <= cik <= 9_999_999_999
                and isinstance(title, str) and title.strip()):
            matches.append({"cik": cik, "ticker": row_ticker.strip().upper(),
                            "title": title.strip()})
    unique = {row["cik"]: row for row in matches}
    if not unique:
        raise ValueError("ticker not found in SEC company tickers mapping")
    if len(unique) != 1:
        raise ValueError("ticker is ambiguous in SEC company tickers mapping")
    result = next(iter(unique.values()))
    result.update({
        "mapping_source": "SEC_COMPANY_TICKERS",
        "mapping_fetched_at": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
        "mapping_cached": cached,
    })
    return result
