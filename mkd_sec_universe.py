"""Read-only MKD universe discovery joined conservatively to SEC issuers.

Only exact Yahoo ticker + normalized issuer-name matches are auto-confirmed.
Unmatched or ambiguous listings remain visible as excluded rows; no CIK or
instrument identity is guessed. This module never changes MKD or a PAPER ledger.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
import unicodedata
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

from sec_download import ticker_receipt, validate_user_agent

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_TICKERS_CACHE_SECONDS = 24 * 60 * 60
DEFAULT_MKD_API = "http://127.0.0.1:8100"


def normalized_issuer_name(value):
    if not isinstance(value, str) or not value.strip():
        return ""
    normalized = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", value))
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return "".join(char for char in normalized.casefold() if char.isalnum())


def _ticker_records(payload):
    if not isinstance(payload, (dict, list)):
        raise ValueError("SEC ticker mapping has an invalid shape")
    values = payload.values() if isinstance(payload, dict) else payload
    result = []
    for row in values:
        if not isinstance(row, dict):
            continue
        ticker, title = row.get("ticker"), row.get("title")
        cik = row.get("cik_str", row.get("cik"))
        if (isinstance(ticker, str) and ticker.strip()
                and isinstance(title, str) and title.strip()
                and type(cik) is int and 1 <= cik <= 9_999_999_999):
            result.append({"ticker": ticker.strip().upper(), "title": title.strip(), "cik": cik})
    if not result:
        raise ValueError("SEC ticker mapping contains no valid issuers")
    return result


def fetch_sec_ticker_records(user_agent, cache_dir, *, opener=urlopen, now=None, refresh=False):
    """Fetch SEC's free issuer map once daily, preserving the SEC contact header."""
    user_agent = validate_user_agent(user_agent)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / "company_tickers.json"
    timestamp = time.time() if now is None else float(now)
    payload = None
    cached = False
    if not refresh and target.is_file():
        age = timestamp - target.stat().st_mtime
        if 0 <= age <= SEC_TICKERS_CACHE_SECONDS:
            candidate = target.read_bytes()
            try:
                _ticker_records(json.loads(candidate))
            except (ValueError, json.JSONDecodeError):
                pass
            else:
                payload, cached = candidate, True
    if payload is None:
        request = Request(SEC_TICKERS_URL, headers={
            "User-Agent": user_agent,
            "Accept": "application/json",
        })
        with opener(request, timeout=25) as response:
            payload = response.read(10_000_001)
        if len(payload) > 10_000_000:
            raise ValueError("SEC ticker mapping exceeds size limit")
        records = _ticker_records(json.loads(payload))
        temporary = None
        try:
            from tempfile import NamedTemporaryFile
            with NamedTemporaryFile(dir=cache_dir, prefix="company_tickers.", suffix=".tmp",
                                   delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        timestamp = time.time()
    else:
        records = _ticker_records(json.loads(payload))
    return {"records": records,
            "fetched_at": ticker_receipt(target, payload, timestamp, cached=cached),
            "cached": cached,
            "source": "SEC_COMPANY_TICKERS"}


def fetch_mkd_universe(as_of, *, base_url=None, opener=urlopen, page_size=500):
    """Read the complete active/inactive identity universe from MKD without writes."""
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone aware")
    if type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("page_size must be between 1 and 1000")
    base_url = (base_url or os.getenv("MKD_API_URL") or DEFAULT_MKD_API).rstrip("/")
    items, offset, seen_ids = [], 0, set()
    while True:
        query = urlencode({"as_of": as_of.isoformat(), "offset": offset, "limit": page_size})
        with opener(f"{base_url}/v1/universe?{query}", timeout=15) as response:
            document = json.load(response)
        if (not isinstance(document, dict)
                or document.get("identity_only") is not True
                or document.get("paper_eligible") is not False
                or not isinstance(document.get("items"), list)
                or not isinstance(document.get("next_offset"), (int, type(None)))):
            raise ValueError("MKD universe response contract is invalid")
        try:
            returned_as_of = datetime.fromisoformat(document["as_of"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError) as exc:
            raise ValueError("MKD universe response has invalid as_of") from exc
        if returned_as_of.utcoffset() is None or returned_as_of != as_of:
            raise ValueError("MKD universe response cutoff mismatch")
        for item in document["items"]:
            if not isinstance(item, dict):
                raise ValueError("MKD universe contains a non-object identity")
            try:
                instrument_id = str(UUID(str(item.get("instrument_id", ""))))
            except (ValueError, TypeError, AttributeError) as exc:
                raise ValueError("MKD universe contains an invalid instrument UUID") from exc
            if instrument_id in seen_ids:
                raise ValueError("MKD universe contains a duplicate instrument UUID")
            seen_ids.add(instrument_id)
            items.append(item)
        next_offset = document["next_offset"]
        if next_offset is None:
            break
        if next_offset <= offset or next_offset != offset + len(document["items"]):
            raise ValueError("MKD universe pagination did not advance consistently")
        offset = next_offset
        if offset > 10_000:
            raise ValueError("MKD universe exceeds safety limit")
    return {"as_of": as_of.isoformat(), "source": "MKD_READ_ONLY_UNIVERSE",
            "identity_only": True, "paper_eligible": False, "items": items}


def _excluded(item, reason):
    keys = ("symbol", "instrument_id", "name", "asset_type", "status",
            "provider", "currency", "mic", "valid_from", "valid_to")
    row = {key: item.get(key) for key in keys} if isinstance(item, dict) else {}
    return {**row, "reason": reason, "paper_eligible": False}


def discover_sec_confirmed_universe(mkd_items, sec_records, *, as_of,
                                    configured_overrides=()):
    """Join current MKD identities to SEC mappings; exact name match only.

    ``configured_overrides`` are operator-confirmed one-time mappings and are
    accepted only while the identical MKD UUID/symbol/MIC/currency/validity is
    still active. The usual daily path needs no new manual input.
    """
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone aware")
    if not isinstance(mkd_items, list) or not isinstance(sec_records, list):
        raise ValueError("MKD identities and SEC records must be lists")
    if not isinstance(configured_overrides, (list, tuple)):
        raise ValueError("configured overrides must be a list")

    by_ticker = {}
    for record in sec_records:
        if not isinstance(record, dict):
            continue
        try:
            ticker = record.get("ticker", "").strip().upper()
            cik = record.get("cik")
            title = record.get("title")
            if (not ticker or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,14}", ticker)
                    or type(cik) is not int or not 1 <= cik <= 9_999_999_999
                    or not isinstance(title, str) or not title.strip()):
                continue
            by_ticker.setdefault(ticker, []).append({"ticker": ticker, "cik": cik,
                                                     "title": title.strip()})
        except (AttributeError, TypeError):
            continue

    by_id = {}
    exclusions = []
    for item in mkd_items:
        if not isinstance(item, dict):
            exclusions.append(_excluded({}, "INVALID_MKD_IDENTITY"))
            continue
        try:
            iid = str(UUID(str(item.get("instrument_id", ""))))
            status, asset_type = item.get("status"), item.get("asset_type")
            provider, symbol, mic = item.get("provider"), item.get("symbol"), item.get("mic")
            name, currency = item.get("name"), item.get("currency")
            valid_from, valid_to = item.get("valid_from"), item.get("valid_to")
            if status != "active":
                exclusions.append(_excluded(item, "MKD_IDENTITY_NOT_ACTIVE")); continue
            if asset_type != "stock":
                exclusions.append(_excluded(item, "UNSUPPORTED_ASSET_TYPE")); continue
            if currency not in ("EUR", "USD"):
                exclusions.append(_excluded(item, "UNSUPPORTED_CURRENCY")); continue
            if provider != "yahoo":
                exclusions.append(_excluded(item, "UNSUPPORTED_MARKET_PROVIDER")); continue
            if (not isinstance(symbol, str) or not symbol.strip()
                    or not isinstance(mic, str) or not re.fullmatch(r"[A-Za-z0-9]{4}", mic)
                    or not isinstance(name, str) or not name.strip()
                    or not isinstance(valid_from, str) or not valid_from.strip()):
                exclusions.append(_excluded(item, "MKD_IDENTITY_FIELDS_INCOMPLETE")); continue
            start = datetime.fromisoformat(valid_from.replace("Z", "+00:00"))
            finish = (datetime.fromisoformat(valid_to.replace("Z", "+00:00"))
                      if valid_to else None)
            if (start.utcoffset() is None or start > as_of
                    or (finish is not None and (finish.utcoffset() is None or finish <= as_of))):
                exclusions.append(_excluded(item, "MKD_IDENTITY_NOT_CURRENT_AT_CUTOFF")); continue
            item = dict(item, instrument_id=iid, symbol=symbol.strip().upper(), mic=mic.upper())
            if iid in by_id:
                exclusions.append(_excluded(item, "DUPLICATE_MKD_INSTRUMENT_ID")); continue
            by_id[iid] = item
        except (ValueError, TypeError, AttributeError):
            exclusions.append(_excluded(item, "MKD_IDENTITY_FIELDS_INVALID"))

    matched, matched_ids = [], set()
    for item in by_id.values():
        matches = by_ticker.get(item["symbol"], [])
        unique_mappings = {(record["cik"], normalized_issuer_name(record["title"])) for record in matches}
        if not matches:
            row = _excluded(item, "SEC_TICKER_NOT_FOUND")
            row["sec_ticker_matches"] = []
            exclusions.append(row); continue
        if len(unique_mappings) != 1:
            row = _excluded(item, "SEC_TICKER_AMBIGUOUS")
            row["sec_ticker_matches"] = [{"ticker": record["ticker"], "cik": record["cik"],
                                          "title": record["title"]} for record in matches]
            exclusions.append(row); continue
        record = next(record for record in matches
                      if (record["cik"], normalized_issuer_name(record["title"])) in unique_mappings)
        if normalized_issuer_name(item["name"]) != normalized_issuer_name(record["title"]):
            row = _excluded(item, "SEC_ISSUER_NAME_MISMATCH")
            row["sec_ticker_matches"] = [{"ticker": record["ticker"], "cik": record["cik"],
                                          "title": record["title"]} for record in matches]
            exclusions.append(row); continue
        matched.append({
            "ticker": item["symbol"], "instrument_id": item["instrument_id"],
            "currency": item["currency"], "symbol": item["symbol"], "mic": item["mic"],
            "valid_from": item["valid_from"], "valid_to": item.get("valid_to"),
            "identity_confirmed": True, "identity_confirmation_source": "EXACT_SEC_TICKER_AND_ISSUER_NAME",
            "issuer_name": item["name"], "sec_issuer_name": record["title"],
            "sec_cik": record["cik"], "provider": item["provider"],
        })
        matched_ids.add(item["instrument_id"])

    # One issuer may have multiple share classes/listings in MKD. Exclude every
    # auto-joined duplicate CIK, preventing the same issuer from being counted
    # as multiple independent candidates or positions.
    by_cik = {}
    for item in matched:
        by_cik.setdefault(item["sec_cik"], []).append(item)
    duplicate_ciks = {cik for cik, rows in by_cik.items() if len(rows) > 1}
    if duplicate_ciks:
        for item in matched:
            if item["sec_cik"] in duplicate_ciks:
                exclusions.append(_excluded(item, "DUPLICATE_SEC_ISSUER_LISTING"))
        matched = [item for item in matched if item["sec_cik"] not in duplicate_ciks]
        matched_ids = {item["instrument_id"] for item in matched}

    # Explicit, previously operator-confirmed rows supplement strict automatic
    # matches for non-primary exchange tickers; their UUID and active identity
    # must still agree exactly with MKD at this cutoff.
    for override in configured_overrides:
        if not isinstance(override, dict):
            exclusions.append(_excluded({}, "INVALID_CONFIGURED_IDENTITY_OVERRIDE")); continue
        try:
            iid = str(UUID(str(override.get("instrument_id", ""))))
            current = by_id.get(iid)
            if current is None:
                exclusions.append(_excluded(override, "CONFIGURED_IDENTITY_NOT_ACTIVE_IN_MKD")); continue
            exact = all(override.get(key) == current.get(key)
                        for key in ("symbol", "mic", "currency", "valid_from", "valid_to"))
            if override.get("identity_confirmed") is not True or not exact:
                exclusions.append(_excluded(override, "CONFIGURED_IDENTITY_OVERRIDE_MISMATCH")); continue
            if iid in matched_ids:
                continue
            ticker = override.get("ticker")
            records = by_ticker.get(str(ticker).strip().upper(), []) if isinstance(ticker, str) else []
            unique = {(record["cik"], normalized_issuer_name(record["title"])) for record in records}
            if not records or len(unique) != 1:
                exclusions.append(_excluded(override, "CONFIGURED_TICKER_NOT_UNIQUELY_IN_SEC")); continue
            sec_row = records[0]
            matched.append({**current, **override, "instrument_id": iid,
                            "identity_confirmation_source": "OPERATOR_CONFIRMED_CONFIG",
                            "sec_issuer_name": sec_row["title"], "sec_cik": sec_row["cik"]})
            matched_ids.add(iid)
        except (ValueError, TypeError, AttributeError):
            exclusions.append(_excluded(override, "CONFIGURED_IDENTITY_OVERRIDE_INVALID"))

    # Overrides supplement the automatic set, so apply the issuer uniqueness
    # invariant once more across the complete daily universe.
    by_cik = {}
    for item in matched:
        by_cik.setdefault(item.get("sec_cik"), []).append(item)
    duplicate_ciks = {cik for cik, rows in by_cik.items()
                      if cik is not None and len(rows) > 1}
    if duplicate_ciks:
        for item in matched:
            if item.get("sec_cik") in duplicate_ciks:
                exclusions.append(_excluded(item, "DUPLICATE_SEC_ISSUER_LISTING"))
        matched = [item for item in matched if item.get("sec_cik") not in duplicate_ciks]

    # The scanner itself also rejects duplicate tickers and UUIDs; do that here
    # so every discovery rejection is reported before making any SEC requests.
    seen_tickers, seen_ids, unique_matches = set(), set(), []
    for item in sorted(matched, key=lambda row: (row["ticker"], row["instrument_id"])):
        if item["ticker"] in seen_tickers:
            exclusions.append(_excluded(item, "DUPLICATE_TICKER_IN_DISCOVERED_UNIVERSE")); continue
        if item["instrument_id"] in seen_ids:
            exclusions.append(_excluded(item, "DUPLICATE_MKD_INSTRUMENT_ID")); continue
        seen_tickers.add(item["ticker"]); seen_ids.add(item["instrument_id"])
        unique_matches.append(item)

    return {"source": "MKD_ACTIVE_IDENTITIES_JOINED_TO_SEC_COMPANY_TICKERS",
            "as_of": as_of.isoformat(), "total_mkd_identities": len(mkd_items),
            "confirmed_universe_count": len(unique_matches),
            "excluded_count": len(exclusions), "eligible": unique_matches,
            "excluded": exclusions,
            "identity_join_policy": "exact symbol + exact normalized issuer name; ambiguity/mismatch excluded",
            "paper_eligible": False}
