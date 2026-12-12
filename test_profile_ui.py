"""Guard the explicit, provenance-aware growth profile panel."""
from pathlib import Path
import io
import json
import unittest
from email.message import Message
from unittest.mock import patch

from server import Handler


PAGE = (Path(__file__).resolve().parent / "index.html").read_text()


class ProfileUiTests(unittest.TestCase):
    def test_profile_panel_renders_sec_cutoff_and_provenance(self):
        for token in ("id=\"lynch-profile\"", "data?.lynch_profile",
                      "data.fundamentals_as_of", "profile.source", "profile.eps_cagr",
                      "profile.revenue_cagr", "profile.growth_consistency_score",
                      "latest?.filed", "latest?.accession", "profile.provenance_complete"):
            self.assertIn(token, PAGE)
        self.assertIn("aucun signal", PAGE.lower())
        self.assertIn('class="mode">Vérification en cours', PAGE)
        self.assertIn('Recherche uniquement · RESEARCH_ONLY', PAGE)
        self.assertIn("data?.paper_enabled===true", PAGE)
        self.assertNotIn('PAPER bloqué', PAGE)

    def test_profile_values_are_written_as_text(self):
        self.assertIn("term.textContent=label", PAGE)
        self.assertIn("description.textContent=value", PAGE)
        self.assertNotIn("profileEvidence.innerHTML", PAGE)

    def test_api_passes_descriptive_profile_to_ui_without_order_fields(self):
        raw = json.dumps({"companyfacts": {}, "currency": "USD", "as_of": "2025-01-01",
                          "price": 10}).encode()
        handler = Handler.__new__(Handler)
        handler.path = "/api/screen"
        handler.command = "POST"
        handler.request_version = "HTTP/1.1"
        handler.requestline = "POST /api/screen HTTP/1.1"
        handler.headers = Message()
        handler.headers["Content-Length"] = str(len(raw))
        handler.rfile = io.BytesIO(raw)
        handler.wfile = io.BytesIO()
        handler.client_address = ("127.0.0.1", 1234)
        payload = {"status": "RESEARCH_ONLY", "paper_eligible": False,
                   "signal_generated": False,
                   "lynch_profile": {"status": "AVAILABLE", "category": "FAST_GROWER",
                                     "as_of": "2024-12-31", "provenance_complete": True}}
        with patch("server.screen", return_value=payload):
            handler.do_POST()
        headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        self.assertIn(b"200", headers.split(b"\r\n", 1)[0])
        result = json.loads(body)
        self.assertEqual(result["lynch_profile"]["category"], "FAST_GROWER")
        self.assertFalse(result["paper_eligible"])
        self.assertFalse(result["signal_generated"])


if __name__ == "__main__":
    unittest.main()
