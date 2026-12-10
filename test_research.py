import io
import json
import unittest

from research import screen, sec_annual_eps
from email.message import Message
from server import Handler


def fixture():
    facts = []
    for year in range(2021, 2025):
        facts.append({"start": f"{year}-01-01", "end": f"{year}-12-31",
                      "filed": f"{year+1}-02-01", "form": "10-K", "fp": "FY",
                      "accn": f"0000000123-{year+1-2000:02d}-{year-2020+1:06d}",
                      "val": 2 * 1.2 ** (year - 2021)})
    return {"entityName": "Example", "cik": 123, "facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": facts}}}}}


def request_data():
    return {"price": 50, "currency": "USD", "as_of": "2025-03-01", "companyfacts": fixture()}


class ResearchTests(unittest.TestCase):
    def test_screen_and_score(self):
        result = screen(request_data())
        self.assertAlmostEqual(result["growth_pct"], 20)
        self.assertAlmostEqual(result["peg"], 50 / (2 * 1.2 ** 3) / 20)
        self.assertEqual(result["score"], 64)
        self.assertRegex(result["annual_eps"][-1]["accession"], r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
        self.assertFalse(result["certified"])
        self.assertFalse(result["paper_eligible"])

    def test_filing_cutoff_restatement_and_quarter(self):
        data = fixture()
        facts = data["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
        facts.extend([{**facts[0], "filed": "2025-04-01", "form": "10-K/A",
                       "accn": "0000000123-25-000001", "val": 9},
                      {**facts[0], "start": "2021-10-01", "val": 99}])
        self.assertEqual(sec_annual_eps(data, "USD", "2025-03-01")[0]["eps"], 2)
        self.assertEqual(sec_annual_eps(data, "USD", "2025-05-01")[0]["eps"], 9)

    def test_conflicting_filing(self):
        data = fixture()
        facts = data["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
        facts.append({**facts[0], "val": 5})
        with self.assertRaises(ValueError):
            sec_annual_eps(data, "USD", "2025-03-01")

    def test_latest_eps_without_accession_is_not_used_for_peg(self):
        data = fixture()
        facts = data["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
        facts[-1].pop("accn")
        with self.assertRaisesRegex(ValueError, "accession-incomplete"):
            sec_annual_eps(data, "USD", "2025-03-01")

    def test_insufficient_and_currency(self):
        data = request_data()
        data["as_of"] = "2025-01-01"
        self.assertEqual(screen(data)["status"], "INSUFFICIENT_HISTORY")
        self.assertIsNone(screen(data)["score"])
        data["currency"] = "GBP"
        with self.assertRaises(ValueError):
            screen(data)


class ApiTests(unittest.TestCase):
    def call(self, method, path, body=None):
        payload = (body or "").encode()
        handler = Handler.__new__(Handler)
        handler.path = path
        handler.command = method
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"{method} {path} HTTP/1.1"
        handler.headers = Message()
        handler.headers["Content-Length"] = str(len(payload))
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        handler.client_address = ("127.0.0.1", 1234)
        getattr(handler, "do_" + method)()
        headers, response_body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split(b" ")[1]), response_body

    def test_ui_and_api(self):
        status, page = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Recherche uniquement".encode(), page)
        self.assertIn(b"RESEARCH_ONLY", page)
        status, body = self.call("POST", "/api/screen", json.dumps(request_data()))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "RESEARCH_ONLY")
        self.assertEqual(self.call("POST", "/api/screen", "{")[0], 400)
        self.assertEqual(self.call("POST", "/orders", "{}")[0], 404)
