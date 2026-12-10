import io
import json
import os
import tempfile
import unittest
from email.message import Message
from unittest.mock import patch
from pathlib import Path

from sec_download import SEC_TICKERS_URL, resolve_cik
from server import Handler


def call_post(path, payload):
    raw = json.dumps(payload).encode()
    handler = Handler.__new__(Handler)
    handler.path = path
    handler.command = "POST"
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"POST {path} HTTP/1.1"
    handler.headers = Message()
    handler.headers["Content-Length"] = str(len(raw))
    handler.rfile = io.BytesIO(raw)
    handler.wfile = io.BytesIO()
    handler.client_address = ("127.0.0.1", 1234)
    handler.do_POST()
    headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    return int(headers.split(b" ")[1]), json.loads(body)


def call_get(path):
    handler = Handler.__new__(Handler)
    handler.path = path
    handler.command = "GET"
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"GET {path} HTTP/1.1"
    handler.headers = Message()
    handler.rfile = io.BytesIO()
    handler.wfile = io.BytesIO()
    handler.client_address = ("127.0.0.1", 1234)
    handler.do_GET()
    headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    return int(headers.split(b" ")[1]), body


class SecTickerResolutionTests(unittest.TestCase):
    def mapping(self):
        return json.dumps({
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
            "1": {"cik_str": 789019, "ticker": "MSFT", "title": "Microsoft Corp."},
        }).encode()

    def test_sec_ticker_mapping_uses_contact_and_local_cache(self):
        seen = []

        def opener(request, timeout):
            seen.append((request, timeout))
            return io.BytesIO(self.mapping())

        with tempfile.TemporaryDirectory() as cache:
            resolved = resolve_cik("aapl", "LynchGrowth Research qa@example.com", cache, opener=opener)
            self.assertEqual(resolved["cik"], 320193)
            self.assertEqual(resolved["ticker"], "AAPL")
            self.assertEqual(resolved["title"], "Apple Inc.")
            self.assertEqual(resolved["mapping_source"], "SEC_COMPANY_TICKERS")
            self.assertFalse(resolved["mapping_cached"])
            self.assertEqual(seen[0][0].full_url, SEC_TICKERS_URL)
            self.assertEqual(seen[0][0].get_header("User-agent"), "LynchGrowth Research qa@example.com")
            cached = resolve_cik("AAPL", "LynchGrowth Research qa@example.com", cache,
                                 opener=lambda *_args, **_kwargs: self.fail("cache should avoid a second download"))
            self.assertTrue(cached["mapping_cached"])
            self.assertEqual(cached["cik"], 320193)

    def test_invalid_contact_rejected_before_cache_or_network(self):
        with tempfile.TemporaryDirectory() as cache:
            with self.assertRaisesRegex(ValueError,"SEC_USER_AGENT"):
                resolve_cik("AAPL","LynchGrowth Research REPLACE_WITH_REAL_EMAIL",cache,
                            opener=lambda *_args,**_kwargs:self.fail("invalid config must fail before network"))
            self.assertEqual(list(Path(cache).iterdir()),[])

    def test_ambiguous_or_unknown_ticker_is_rejected(self):
        ambiguous = json.dumps({
            "0": {"cik_str": 1, "ticker": "ABC", "title": "First"},
            "1": {"cik_str": 2, "ticker": "ABC", "title": "Second"},
        }).encode()
        with tempfile.TemporaryDirectory() as cache:
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                resolve_cik("ABC", "LynchGrowth Research qa@example.com", cache,
                            opener=lambda *_args, **_kwargs: io.BytesIO(ambiguous))
        with tempfile.TemporaryDirectory() as cache:
            with self.assertRaisesRegex(ValueError, "not found"):
                resolve_cik("MISS", "LynchGrowth Research qa@example.com", cache,
                            opener=lambda *_args, **_kwargs: io.BytesIO(self.mapping()))

    def test_ticker_screen_uses_only_sec_mapping_and_requires_explicit_mkd_uuid(self):
        document = {"cik": 320193, "entityName": "Apple Inc.", "facts": {}}
        payload = {
            "ticker": "AAPL",
            "mkd_instrument_id": "00000000-0000-0000-0000-000000000001",
            "currency": "USD",
            "as_of": "2025-03-01",
        }
        mapping = {
            "cik": 320193, "ticker": "AAPL", "title": "Apple Inc.",
            "mapping_source": "SEC_COMPANY_TICKERS",
            "mapping_fetched_at": "2026-12-07T10:00:00+00:00",
        }
        with patch.dict(os.environ, {"SEC_USER_AGENT": "LynchGrowth Research qa@example.com"}):
            with patch("server.resolve_cik", return_value=mapping) as resolve:
                with patch("server.fetch_companyfacts",
                           return_value=(document, Path("/tmp/CIK0000320193.json"))) as fetch:
                    with patch("server.screen", return_value={
                        "cik": "320193", "entity_name": "Apple Inc.",
                        "paper_eligible": False, "price_source": "MKD_OBSERVED",
                    }) as screen:
                        status, result = call_post("/api/screen?view=research", payload)
        self.assertEqual(status, 200)
        resolve.assert_called_once_with("AAPL", user_agent="LynchGrowth Research qa@example.com",
                                        cache_dir=os.path.expanduser("~/.cache/lynchgrowth/sec"))
        fetch.assert_called_once_with(320193, user_agent="LynchGrowth Research qa@example.com",
                                      cache_dir=os.path.expanduser("~/.cache/lynchgrowth/sec"))
        used = screen.call_args.args[0]
        self.assertNotIn("ticker", used)
        self.assertNotIn("cik", used)
        self.assertEqual(used["companyfacts"], document)
        self.assertEqual(result["sec_ticker"], "AAPL")
        self.assertEqual(result["ticker_mapping_source"], "SEC_COMPANY_TICKERS")
        self.assertEqual(result["issuer_link_status"], "MANUAL_CONFIRMATION_REQUIRED")
        self.assertIn("MKD UUID", result["issuer_link_warning"])
        self.assertFalse(result["paper_eligible"])

    def test_invalid_contact_fails_closed_before_sec_or_mkd_requests(self):
        payload={"ticker":"AAPL","mkd_instrument_id":"00000000-0000-0000-0000-000000000001",
                 "currency":"USD","as_of":"2025-03-01"}
        with patch.dict(os.environ,{"SEC_USER_AGENT":"invalid"}):
            with patch("server.resolve_cik") as resolve:
                with patch("server.fetch_companyfacts") as fetch:
                    status,result=call_post("/api/screen",payload)
        self.assertEqual(status,503)
        self.assertIn("~/.config/lynchgrowth/sec.env",result["error"])
        resolve.assert_not_called()
        fetch.assert_not_called()

    def test_status_explains_malformed_sec_contact(self):
        with patch.dict(os.environ,{"SEC_USER_AGENT":"invalid"}):
            status,body=call_get("/api/paper/status")
        self.assertEqual(status,200)
        result=json.loads(body)
        self.assertTrue(any("SEC_USER_AGENT is missing or invalid" in reason
                            for reason in result["ineligibility_reasons"]))

    def test_automatic_lookup_requires_mkd_uuid(self):
        with patch.dict(os.environ, {"SEC_USER_AGENT": "LynchGrowth Research qa@example.com"}):
            with patch("server.resolve_cik") as resolve:
                status, result = call_post("/api/screen", {
                    "ticker": "AAPL", "currency": "USD", "as_of": "2025-03-01", "price": 50,
                })
        self.assertEqual(status, 400)
        self.assertIn("explicit MKD instrument UUID", result["error"])
        resolve.assert_not_called()

    def test_research_only_paper_status_is_read_only_and_explains_blockers(self):
        with patch.dict(os.environ, {"LYNCH_PAPER_DSN": ""}):
            status, body = call_get("/api/paper/status?view=dashboard")
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["mode"], "RESEARCH_ONLY")
        self.assertFalse(result["paper_enabled"])
        self.assertFalse(result["paper_eligible"])
        self.assertEqual(result["initial_capital_eur"], "500.00")
        self.assertEqual(result["positions"], [])
        self.assertEqual(result["ledger_status"], "UNCONFIGURED")
        self.assertIsNone(result["cash_eur"])
        self.assertTrue(result["ineligibility_reasons"])
        self.assertTrue(any("LYNCH_PAPER_DSN" in reason for reason in result["ineligibility_reasons"]))

    def test_ui_exposes_ticker_input_and_identity_confirmation(self):
        status, body = call_get("/?as_of=2025-03-01")
        self.assertEqual(status, 200)
        self.assertIn(b'id="ticker"', body)
        self.assertIn(b'id="cik"', body)
        self.assertIn(b'id="mkd"', body)
        self.assertIn("ne devine pas".encode(), body.lower())
        self.assertIn(b'id="paper-status"', body)
        self.assertIn(b"/api/paper/status", body)


if __name__ == "__main__":
    unittest.main()
