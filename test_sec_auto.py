import io
import json
import os
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from email.message import Message

from research import screen
from server import Handler


def eps_facts():
    annual = []
    for year in range(2021, 2025):
        annual.append({
            "start": f"{year}-01-01",
            "end": f"{year}-12-31",
            "filed": f"{year + 1}-02-01",
            "form": "10-K",
            "fp": "FY",
            "accn": f"0000000123-{year + 1 - 2000:02d}-{year - 2020 + 1:06d}",
            "val": 2 * 1.2 ** (year - 2021),
        })
    # Restatement filed on the price date must not be used by a same-day screen.
    annual.append({
        "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-03-01",
        "form": "10-K/A", "fp": "FY", "accn": "0000000123-25-000001", "val": 99,
    })
    return {
        "entityName": "Example Corp",
        "cik": 123,
        "facts": {"us-gaap": {
            "EarningsPerShareDiluted": {"units": {"USD/shares": annual}}
        }},
    }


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


class AutomaticSecApiTests(unittest.TestCase):
    def test_cik_download_is_used_without_manual_facts_file(self):
        payload = {
            "cik": 123,
            "mkd_instrument_id": "00000000-0000-0000-0000-000000000001",
            "currency": "USD",
            "as_of": "2025-03-01",
            "price": 50,
        }
        document = eps_facts()
        with patch.dict(os.environ, {
            "SEC_USER_AGENT": "LynchGrowth Research qa@example.com",
            "SEC_CACHE_DIR": "/tmp/lynchgrowth-sec-tests",
        }):
            with patch("server.fetch_companyfacts",
                       return_value=(document, Path("/tmp/CIK0000000123.json"))) as fetch:
                with patch("server.screen", return_value={
                    "status": "RESEARCH_ONLY", "paper_eligible": False,
                    "source": "SEC Company Facts (user supplied)",
                }) as research:
                    status, result = call_post("/api/screen?view=research", payload)
        self.assertEqual(status, 200)
        fetch.assert_called_once_with(123, user_agent="LynchGrowth Research qa@example.com",
                                      cache_dir="/tmp/lynchgrowth-sec-tests")
        used = research.call_args.args[0]
        self.assertNotIn("cik", used)
        self.assertEqual(used["companyfacts"], document)
        self.assertEqual(result["source"], "SEC Company Facts (automatically fetched)")
        self.assertEqual(result["sec_cache_file"], "CIK0000000123.json")
        self.assertFalse(result["paper_eligible"])
        self.assertIn("sec_fetched_at", result)
        self.assertEqual(result["issuer_link_status"], "MANUAL_CONFIRMATION_REQUIRED")

    def test_missing_sec_user_agent_fails_closed(self):
        with patch.dict(os.environ, {"SEC_USER_AGENT": ""}):
            with patch("server.fetch_companyfacts") as fetch:
                status, result = call_post("/api/screen", {
                    "cik": 123, "mkd_instrument_id": "00000000-0000-0000-0000-000000000001",
                    "currency": "USD", "as_of": "2025-03-01", "price": 50,
                })
        self.assertEqual(status, 503)
        self.assertIn("SEC_USER_AGENT", result["error"])
        fetch.assert_not_called()

    def test_cannot_mix_cik_and_user_supplied_facts(self):
        status, result = call_post("/api/screen", {
            "cik": 123, "companyfacts": {}, "currency": "USD",
            "as_of": "2025-03-01", "price": 50,
        })
        self.assertEqual(status, 400)
        self.assertIn("ticker/CIK or Company Facts", result["error"])

    def test_session_date_filing_is_excluded_for_same_day_valuation(self):
        result = screen({
            "companyfacts": eps_facts(),
            "currency": "USD",
            "as_of": "2025-03-01",
            "price": 50,
        })
        self.assertEqual(result["fundamentals_as_of"], "2025-02-28")
        self.assertEqual(result["annual_eps"][-1]["eps"], 2 * 1.2 ** 3)
        self.assertNotEqual(result["annual_eps"][-1]["eps"], 99)
        self.assertFalse(result["paper_eligible"])


if __name__ == "__main__":
    unittest.main()
