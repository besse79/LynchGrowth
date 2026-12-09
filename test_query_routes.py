import io
import unittest
import json
import os
import tempfile
from email.message import Message
from unittest.mock import patch

from server import Handler


class QueryRouteTests(unittest.TestCase):
    def call_get(self, path):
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
        response = handler.wfile.getvalue()
        headers, body = response.split(b"\r\n\r\n", 1)
        return int(headers.split(b" ")[1]), body

    def test_root_with_query_string_serves_application(self):
        status, body = self.call_get("/?ticker=AAPL&currency=USD")
        self.assertEqual(status, 200)
        self.assertIn(b"LynchGrowth", body)

    def test_non_root_path_remains_not_found(self):
        status, _ = self.call_get("/missing?from=dashboard")
        self.assertEqual(status, 404)

    def test_daily_status_route_fails_closed_without_runtime_inputs(self):
        with tempfile.TemporaryDirectory() as report_dir:
            with patch.dict(os.environ, {
                "SEC_USER_AGENT": "", "LYNCHGROWTH_UNIVERSE": "",
                "LYNCH_PAPER_DSN": "", "LYNCHGROWTH_REPORT_DIR": report_dir,
            }, clear=False):
                status, body = self.call_get("/api/research/daily/status")
        result = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["mode"], "RESEARCH_ONLY")
        self.assertFalse(result["paper_enabled"])
        self.assertFalse(result["account_creation"])
        self.assertIn("SEC_CONTACT_NOT_CONFIGURED", result["blockers"])
        self.assertIn("LYNCHGROWTH_UNIVERSE_NOT_CONFIGURED", result["blockers"])
        self.assertIn("LYNCH_PAPER_LEDGER_UNAVAILABLE", result["blockers"])
        self.assertIn("DAILY_SCAN_REPORT_NOT_AVAILABLE", result["blockers"])

    def test_daily_status_rejects_universe_without_confirmed_validity_date(self):
        with tempfile.TemporaryDirectory() as directory:
            universe = os.path.join(directory, "universe.json")
            with open(universe, "w", encoding="utf-8") as handle:
                json.dump([{"ticker": "EXAMPLE"}], handle)
            with patch.dict(os.environ, {
                "SEC_USER_AGENT": "", "LYNCHGROWTH_UNIVERSE": universe,
                "LYNCH_PAPER_DSN": "", "LYNCHGROWTH_REPORT_DIR": os.path.join(directory, "reports"),
            }, clear=False):
                status, body = self.call_get("/api/research/daily/status")
        result = json.loads(body)
        self.assertEqual(status, 200)
        self.assertFalse(result["dated_universe_configured"])
        self.assertIn("LYNCHGROWTH_UNIVERSE_INVALID_OR_UNDATED", result["blockers"])


if __name__ == "__main__":
    unittest.main()
