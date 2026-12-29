import io
import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from server import Handler, latest_daily_report


class DailyReportRouteTests(unittest.TestCase):
    def test_discovery_failure_before_counts(self):
        with tempfile.TemporaryDirectory() as root:
            data = dict(status="BLOCKED", as_of="2026-12-29T14:54:15Z",
                        reason="AUTOMATIC_MKD_SEC_UNIVERSE_DISCOVERY_FAILED", detail="private")
            path = Path(root) / "latest.json"
            path.write_text(json.dumps(data))
            result = latest_daily_report(root)["report"]
            self.assertEqual(result["reason"], data["reason"])
            self.assertNotIn("detail", result)
            self.assertNotIn("ranked_count", result)
            path.write_text(json.dumps(dict(data, ranked_count=0)))
            self.assertEqual(latest_daily_report(root)["status"], "INVALID")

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
        headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split(b" ")[1]), json.loads(body)

    def report(self):
        return {
            "as_of": "2026-12-10T09:00:00+00:00", "status": "OK",
            "instruments_analyzed": 1, "ranked_count": 1, "excluded_count": 0,
            "persistent_warning": "staged_unverified — research only",
            "paper_execution": {"status": "NO_SIGNAL", "signals": 0,
                                "ledger_writes": 0, "real_orders": 0,
                                "paper_enabled": False, "secret": "must-not-be-returned"},
            "ranking": [{"ticker": "SYNTH", "symbol": "SYNTH", "mic": "XNAS",
                         "currency": "USD", "score": 61.0, "cik": 123,
                         "metrics": {"peg": 0.8}, "paper_eligible": False,
                         "category_rejection_reason": "CATEGORY_FACTS_MISSING",
                         "market": {"date": "2026-12-09", "close": 42.0}}],
            "excluded": [],
        }

    def test_latest_route_returns_bounded_research_summary_without_identity_secret_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "latest.json").write_text(json.dumps(self.report()))
            with patch.dict(os.environ, {"LYNCHGROWTH_REPORT_DIR": directory}):
                status, result = self.call_get("/api/research/daily/latest")
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "AVAILABLE")
        row = result["report"]["ranking"][0]
        self.assertEqual(row["ticker"], "SYNTH")
        self.assertNotIn("cik", row)
        self.assertFalse(row["paper_eligible"])
        self.assertEqual(row["category_rejection_reason"], "CATEGORY_FACTS_MISSING")
        self.assertEqual(result["report"]["paper_execution"]["status"], "NO_SIGNAL")
        self.assertNotIn("secret", result["report"]["paper_execution"])

    def test_missing_latest_report_is_explicitly_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"LYNCHGROWTH_REPORT_DIR": directory}):
                status, result = self.call_get("/api/research/daily/latest")
        self.assertEqual(status, 200)
        self.assertEqual(result, {"status": "UNAVAILABLE",
                                  "reason": "DAILY_SCAN_REPORT_NOT_AVAILABLE"})

    def test_latest_report_symlink_and_inconsistent_counts_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory, "report.json")
            report.write_text(json.dumps(self.report()))
            Path(directory, "latest.json").symlink_to(report)
            self.assertEqual(latest_daily_report(directory)["status"], "INVALID")
            Path(directory, "latest.json").unlink()
            payload = self.report()
            payload["ranked_count"] = 2
            Path(directory, "latest.json").write_text(json.dumps(payload))
            self.assertEqual(latest_daily_report(directory)["status"], "INVALID")

    def test_dashboard_has_read_only_daily_ranking_and_no_unsafe_html_rendering(self):
        page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        for marker in ("/api/research/daily/status", "/api/research/daily/latest",
                       "Classement de recherche", "Instruments exclus", "RESEARCH_ONLY",
                       "textContent=value", "Orchestration PAPER",
                       "category_rejection_reason", "Données disponibles",
                       "Décision / motif"):
            self.assertIn(marker, page)
        self.assertNotIn("innerHTML", page)


if __name__ == "__main__":
    unittest.main()
