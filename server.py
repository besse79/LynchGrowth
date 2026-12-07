"""Local-only research HTTP service; no persistence or order endpoints."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from research import screen

MAX_BODY = 5 * 1024 * 1024
PAGE = Path(__file__).with_name("index.html")


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # Browsers may request the app root with ordinary query parameters.
        if urlsplit(self.path).path == "/":
            self.send_bytes(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        else:
            self.send_bytes(404, b'Not found', "text/plain; charset=utf-8")

    def do_POST(self):
        if urlsplit(self.path).path != "/api/screen":
            self.send_bytes(404, b'Not found', "text/plain; charset=utf-8")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_BODY:
                raise ValueError("request body must be 1 byte to 5 MiB")
            payload = json.loads(self.rfile.read(size))
            result = screen(payload)
            status = 200
        except OSError:
            result, status = {"error": "MKD observation service unavailable"}, 503
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            result, status = {"error": str(exc)}, 400
        self.send_bytes(status, json.dumps(result, allow_nan=False).encode(), "application/json; charset=utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Research UI: http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
