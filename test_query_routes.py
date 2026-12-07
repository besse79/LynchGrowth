import io
import unittest
from email.message import Message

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


if __name__ == "__main__":
    unittest.main()
