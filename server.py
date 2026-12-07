"""Local-only research HTTP service; no persistence or order endpoints."""
import argparse
import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from sec_download import fetch_companyfacts

from research import screen

MAX_BODY = 5 * 1024 * 1024


class SECConfigurationError(RuntimeError):
    pass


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
            automatic_sec = False
            if isinstance(payload, dict) and "cik" in payload:
                if "companyfacts" in payload:
                    raise ValueError("provide either a CIK or Company Facts JSON, not both")
                user_agent = os.getenv("SEC_USER_AGENT", "").strip()
                if not user_agent:
                    raise SECConfigurationError("SEC_USER_AGENT is not configured")
                cache_dir = os.getenv(
                    "SEC_CACHE_DIR",
                    str(Path.home() / ".cache" / "lynchgrowth" / "sec"),
                )
                document, cache_file = fetch_companyfacts(
                    payload["cik"], user_agent=user_agent, cache_dir=cache_dir,
                )
                payload = dict(payload)
                payload.pop("cik")
                payload["companyfacts"] = document
                automatic_sec = True
            result = screen(payload)
            if automatic_sec:
                result["source"] = "SEC Company Facts (automatically fetched)"
                result["sec_fetched_at"] = datetime.now(timezone.utc).isoformat()
                result["sec_cache_file"] = Path(cache_file).name
            status = 200
        except SECConfigurationError as exc:
            result, status = {"error": str(exc)}, 503
        except OSError:
            result, status = {"error": "SEC or MKD source unavailable"}, 503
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
