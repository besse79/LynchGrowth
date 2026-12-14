"""Small public summary of a local exploratory backtest. Never returns raw rows."""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import stat


def _read(path, limit):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("regular file required")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("oversized result")
        return data


def _summary(row, mode, fractional):
    status = row["status"]
    if (row["certified"] is not False or row["paper_eligible"] is not False
            or row["information_set"] != mode or row["fractional"] is not fractional
            or status not in {"NO_OBSERVATIONS", "EXPLORATORY"}):
        raise ValueError("unapproved result type")
    start, end = date.fromisoformat(row["first"]), date.fromisoformat(row["last"])
    sessions = row["sessions"]
    if (type(sessions) is not int or not 1 <= sessions <= (end-start).days+1
            or end > datetime.now(timezone.utc).date()):
        raise ValueError("invalid study period")
    counts = {k: row["counts"].get(k, 0) for k in
              ("peg", "scored", "crossings", "scored_crossings", "confirmed_peg", "unavailable")}
    if (any(type(n) is not int or n < 0 for n in counts.values())
            or not counts["scored_crossings"] <= counts["scored"] <= counts["peg"]
            or not counts["confirmed_peg"] <= counts["crossings"] <= counts["peg"]
            or counts["scored_crossings"] > counts["crossings"]):
        raise ValueError("inconsistent observation counts")
    if not isinstance(row["trades"], list):
        raise ValueError("invalid trades")
    result = dict(status=status, first=str(start), last=str(end), sessions=sessions,
                  counts=counts, trades=len(row["trades"]), fractional=fractional)
    if status == "NO_OBSERVATIONS":
        if counts["peg"] or result["trades"] or row["net_return"] is not None:
            raise ValueError("empty study with performance")
        return result
    if not counts["peg"]:
        raise ValueError("missing observations")
    for k in ("max_crossing_score", "net_return", "max_drawdown", "exposure", "turnover",
              "sharpe", "sortino", "profit_factor", "win_rate", "mean_holding_sessions"):
        v = row[k]
        if v is not None and (type(v) not in (int, float) or not isfinite(v)):
            raise ValueError("invalid performance")
        result[k] = v
    for k in ("fees_eur", "slippage_eur", "equity_eur"):
        value = Decimal(str(row[k]))
        if not value.is_finite() or not 0 <= value <= 10**12:
            raise ValueError("invalid monetary amount")
        result[k] = float(value)
    if (abs(result["net_return"] - (result["equity_eur"]/500 - 1)) > 1e-8
            or not 0 <= result["max_drawdown"] <= 1 or not 0 <= result["exposure"] <= 1):
        raise ValueError("invalid portfolio metrics")
    return result


def read_backtest(directory):
    """Treat the SHA-256 as an integrity check only, never as certification."""
    try:
        path = Path(directory) / "backtest.json"
        raw = _read(path, 2_000_000)
        digest = sha256(raw).hexdigest()
        if digest != _read(path.with_suffix(".sha256"), 128).decode("ascii").strip():
            raise ValueError("stale manifest")
        data = json.loads(raw)
        strict = _summary(data["local"], "LOCAL", False)
        windows = []
        for horizon in ("1m", "3m", "6m", "12m", "24m", "full"):
            if horizon == "24m" and not any(k.startswith("24m_") for k in data):
                continue
            for fractional in (False, True):
                key = horizon + ("_fractional" if fractional else "_integer")
                summary = _summary(data[key], "PUBLICATION_SENSITIVITY", fractional)
                if (summary["last"] != strict["last"] or summary["first"] < strict["first"]
                        or (horizon == "full" and summary["first"] != strict["first"])):
                    raise ValueError("inconsistent study windows")
                windows.append(dict(horizon=horizon, **summary))
        return dict(status="EXPLORATORY", certified=False, paper_eligible=False,
                    sha256=digest, local=strict, windows=windows)
    except FileNotFoundError:
        return {"status": "UNAVAILABLE"}
    except (OSError, ValueError, InvalidOperation, KeyError, TypeError, RecursionError,
            OverflowError, AttributeError):
        return {"status": "INVALID"}
