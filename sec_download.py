"""Free SEC Company Facts downloader with an explicit contact User-Agent."""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

SEC_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"


def fetch_companyfacts(cik, user_agent, cache_dir, opener=urlopen):
    if type(cik) is not int or not 1 <= cik <= 9_999_999_999:
        raise ValueError("CIK must be an integer between 1 and 9999999999")
    if not isinstance(user_agent, str) or "@" not in user_agent or len(user_agent.strip()) < 12:
        raise ValueError("SEC_USER_AGENT must identify the requester with a contact email")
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
