"""Local-only research HTTP service; no persistence or order endpoints."""
import argparse
import json
import os
import stat
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from sec_download import fetch_companyfacts, resolve_cik, validate_user_agent
from paper_portfolio import read_status_from_dsn
from daily_pipeline import runtime_diagnostics

from research import screen

MAX_BODY = 5 * 1024 * 1024
MAX_DAILY_REPORT = 5 * 1024 * 1024


class SECConfigurationError(RuntimeError):
    pass


PAGE = Path(__file__).with_name("index.html")


def latest_daily_report(report_dir):
    """Read a bounded, regular latest report without following symlinks."""
    target = Path(report_dir) / "latest.json"
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DAILY_REPORT:
                raise ValueError("DAILY_SCAN_REPORT_INVALID")
            raw = handle.read(MAX_DAILY_REPORT + 1)
        if len(raw) > MAX_DAILY_REPORT:
            raise ValueError("DAILY_SCAN_REPORT_INVALID")
        report = json.loads(raw)
        if not isinstance(report, dict):
            raise ValueError("DAILY_SCAN_REPORT_INVALID")
        as_of = report.get("as_of")
        if not isinstance(as_of, str):
            raise ValueError("DAILY_SCAN_REPORT_INVALID")
        parsed = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        if parsed.utcoffset() is None or report.get("status") not in ("OK", "BLOCKED"):
            raise ValueError("DAILY_SCAN_REPORT_INVALID")
        # Discovery can fail before counts exist. Never infer an empty universe.
        discovery_failed = (report["status"] == "BLOCKED"
            and report.get("reason") == "AUTOMATIC_MKD_SEC_UNIVERSE_DISCOVERY_FAILED"
            and not {"ranking","excluded","instruments_analyzed","ranked_count","excluded_count"}.intersection(report))
        if discovery_failed:
            return {"status": "AVAILABLE", "report": {
                "as_of": as_of, "status": "BLOCKED", "reason": report["reason"],
                "persistent_warning": "Découverte MKD/SEC impossible · univers N/D"}}
        ranking = report.get("ranking")
        excluded = report.get("excluded")
        if not isinstance(ranking, list) or not isinstance(excluded, list):
            raise ValueError("DAILY_SCAN_REPORT_INVALID")
        summary = {}
        for key in ("as_of", "status", "reason", "instruments_analyzed", "ranked_count",
                    "excluded_count", "persistent_warning"):
            summary[key] = report.get(key)
        paper_execution = report.get("paper_execution")
        if paper_execution is not None:
            if not isinstance(paper_execution, dict):
                raise ValueError("DAILY_SCAN_REPORT_INVALID")
            execution_status = paper_execution.get("status")
            allowed_execution_statuses = {
                "NO_SIGNAL", "BLOCKED", "DISABLED", "DRY_RUN", "EXECUTED", "DUPLICATE",
            }
            if execution_status not in allowed_execution_statuses:
                raise ValueError("DAILY_SCAN_REPORT_INVALID")
            summary["paper_execution"] = {
                key: paper_execution.get(key)
                for key in ("status", "reason", "signals", "ledger_writes", "real_orders",
                            "quantity", "paper_enabled")
            }
        summary["ranking"] = [
            {key: row.get(key) for key in (
                "ticker", "symbol", "mic", "currency", "score", "score_basis", "metrics",
                "category", "category_policy", "category_rejection_reason", "fundamentals_cutoff",
                "market", "profile", "reason", "paper_eligible")}
            for row in ranking if isinstance(row, dict)
        ]
        summary["excluded"] = [
            {key: row.get(key) for key in (
                "ticker", "symbol", "mic", "currency", "status", "reason", "paper_eligible")}
            for row in excluded if isinstance(row, dict)
        ]
        if (type(summary.get("instruments_analyzed")) is not int
                or type(summary.get("ranked_count")) is not int
                or type(summary.get("excluded_count")) is not int
                or summary["ranked_count"] != len(summary["ranking"])
                or summary["excluded_count"] != len(summary["excluded"])):
            raise ValueError("DAILY_SCAN_REPORT_INVALID")
        return {"status": "AVAILABLE", "report": summary}
    except FileNotFoundError:
        return {"status": "UNAVAILABLE", "reason": "DAILY_SCAN_REPORT_NOT_AVAILABLE"}
    except (OSError, ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "INVALID", "reason": "DAILY_SCAN_REPORT_INVALID"}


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
        path = urlsplit(self.path).path
        # Browsers may request the app root with ordinary query parameters.
        if path == "/":
            self.send_bytes(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/private-scan":
            import hashlib
            try:
                payload = b'{"empty":true}'
                if os.getenv("TF_LG_SCAN"):
                    payload = Path(os.environ["TF_LG_SCAN"]).read_bytes()
                    data = json.loads(payload)
                    if not (hashlib.sha256(payload).hexdigest() == os.getenv("TF_LG_SHA256")
                            and data["product"] == "LG" and data["research_only"] is True
                            and data["paper"] is False and data["certified"] is False
                            and isinstance(data["trace"], list) and data["trace"]):
                        raise ValueError()
                self.send_bytes(200, payload, "application/json")
            except (OSError, ValueError, KeyError, TypeError):
                self.send_bytes(422, b'{}', "application/json")
        elif path == "/api/paper/status":
            reasons = []
            try:
                validate_user_agent(os.getenv("SEC_USER_AGENT"))
            except ValueError:
                reasons.append(
                    "SEC_USER_AGENT is missing or invalid; configure ~/.config/lynchgrowth/sec.env "
                    "with your own SEC contact. Automatic SEC remains fail-closed."
                )
            ledger = read_status_from_dsn(
                os.getenv("LYNCH_PAPER_DSN"), "lynchgrowth-paper-500-eur"
            )
            if ledger.get("status") != "AVAILABLE":
                reasons.append(ledger.get("reason", "PAPER PostgreSQL account is not available"))
            from forward_close import RULE, verify_snapshot
            enabled = (not reasons and os.getenv("LYNCH_ENTRY_RULE") == RULE
                       and os.getenv("LYNCH_PAPER_AUTOMATION_ENABLED") == "true"
                       and os.getenv("LYNCH_PAPER_DRY_RUN") == "false")
            close = {}
            if enabled:
                try:
                    with open(os.path.join(os.environ["LYNCHGROWTH_REPORT_DIR"], "forward.json")) as f:
                        state = json.load(f)
                    verify_snapshot(state, ledger)
                    close = {"at": state["at"], "pending": len(state["pending"]),
                             "fills": len(state["fills"]), "rule": state.get("rule")}
                except (KeyError, OSError, TypeError, ValueError, ArithmeticError, AttributeError):
                    reasons.append("Clôture PAPER indisponible ou incohérente avec le registre")
            else:
                reasons.append("Simulation automatique non autorisée ou indisponible")
            status = {
                "mode": "PAPER_SIMULATION_ONLY" if enabled else "RESEARCH_ONLY",
                "paper_enabled": enabled,
                "live_execution_authorized": False,
                "endpoint_read_only": True,
                "forward_close": close,
                "configured_rule": RULE if enabled else None,
                "paper_eligible": False,
                "initial_capital_eur": ledger.get("initial_cash_eur", "500.00"),
                "ledger_status": ledger.get("status"),
                "cash_eur": ledger.get("cash_eur"),
                "equity_eur": ledger.get("equity_eur"),
                "positions": ledger.get("positions", []),
                "trade_count": ledger.get("trade_count", 0),
                "last_trade_at": ledger.get("last_trade_at"),
                "last_valuation": ledger.get("last_valuation"),
                "ineligibility_reasons": reasons,
                "data_notice": "No observation has been certified or changed by LynchGrowth.",
            }
            self.send_bytes(200, json.dumps(status).encode(), "application/json; charset=utf-8")
        elif path == "/api/research/daily/status":
            status = runtime_diagnostics(
                sec_user_agent=os.getenv("SEC_USER_AGENT"),
                universe_path=os.getenv("LYNCHGROWTH_UNIVERSE"),
                report_dir=os.getenv("LYNCHGROWTH_REPORT_DIR",
                                     str(Path.home() / ".local/state/lynchgrowth/daily-research")),
                ledger=os.getenv("LYNCH_PAPER_DSN"),
            )
            self.send_bytes(200, json.dumps(status).encode(), "application/json; charset=utf-8")
        elif path == "/api/research/issuer-coverage/latest":
            from issuer_coverage import read_snapshot
            directory = os.getenv("LYNCHGROWTH_REPORT_DIR",
                                  str(Path.home() / ".local/state/lynchgrowth/daily-research"))
            from issuer_job import read_attempt
            payload = dict(read_snapshot(directory), automation=read_attempt(directory))
            self.send_bytes(200, json.dumps(payload, allow_nan=False).encode(),
                            "application/json; charset=utf-8")
        elif path == "/api/research/backtest/latest":
            from research_results import read_backtest
            directory = os.getenv("LYNCHGROWTH_REPORT_DIR",
                                  str(Path.home() / ".local/state/lynchgrowth/daily-research"))
            self.send_bytes(200, json.dumps(read_backtest(directory), allow_nan=False).encode(),
                            "application/json; charset=utf-8")
        elif path == "/api/research/daily/latest":
            report_dir = os.getenv(
                "LYNCHGROWTH_REPORT_DIR",
                str(Path.home() / ".local/state/lynchgrowth/daily-research"),
            )
            result = latest_daily_report(report_dir)
            self.send_bytes(200, json.dumps(result, allow_nan=False).encode(),
                            "application/json; charset=utf-8")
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
            ticker_mapping = None
            if isinstance(payload, dict) and ("cik" in payload or "ticker" in payload):
                if "cik" in payload and "ticker" in payload:
                    raise ValueError("provide either a ticker or a CIK, not both")
                if "companyfacts" in payload:
                    raise ValueError("provide either a ticker/CIK or Company Facts JSON, not both")
                if not payload.get("mkd_instrument_id"):
                    raise ValueError("automatic SEC screens require an explicit MKD instrument UUID")
                try:
                    user_agent = validate_user_agent(os.getenv("SEC_USER_AGENT"))
                except ValueError as exc:
                    raise SECConfigurationError(
                        f"{exc}; configure ~/.config/lynchgrowth/sec.env with your own SEC contact"
                    ) from exc
                cache_dir = os.getenv(
                    "SEC_CACHE_DIR",
                    str(Path.home() / ".cache" / "lynchgrowth" / "sec"),
                )
                cik = payload.get("cik")
                if "ticker" in payload:
                    ticker_mapping = resolve_cik(
                        payload["ticker"], user_agent=user_agent, cache_dir=cache_dir,
                    )
                    cik = ticker_mapping["cik"]
                document, cache_file = fetch_companyfacts(
                    cik, user_agent=user_agent, cache_dir=cache_dir,
                )
                payload = dict(payload)
                payload.pop("cik", None)
                payload.pop("ticker", None)
                payload["companyfacts"] = document
                automatic_sec = True
            result = screen(payload)
            if automatic_sec:
                result["source"] = "SEC Company Facts (automatically fetched)"
                result["sec_fetched_at"] = datetime.now(timezone.utc).isoformat()
                result["sec_cache_file"] = Path(cache_file).name
                result["issuer_link_status"] = "MANUAL_CONFIRMATION_REQUIRED"
                result["issuer_link_warning"] = (
                    "Confirm that the SEC issuer and the supplied MKD UUID identify the same company."
                )
                if ticker_mapping:
                    result["sec_ticker"] = ticker_mapping["ticker"]
                    result["sec_issuer_title"] = ticker_mapping["title"]
                    result["ticker_mapping_source"] = ticker_mapping["mapping_source"]
                    result["ticker_mapping_fetched_at"] = ticker_mapping["mapping_fetched_at"]
                    result["ticker_mapping_cached"] = ticker_mapping.get("mapping_cached")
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
