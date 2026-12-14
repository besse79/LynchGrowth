"""Fail-closed adapter from confirmed Lynch signals to the existing PAPER ledger.

Research rankings are deliberately not entry signals. A fill is considered only
when a future scanner emits an explicit, provenance-complete ``paper_signal``.
This module never creates an account or schema and never contacts a broker.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import hashlib

from paper_portfolio import (
    PostgresPaperLedger,
    qualify_evidence,
    size_long_position,
)

ACCOUNT_ID = "lynchgrowth-paper-500-eur"
_VALID_CATEGORIES = {
    "slow_grower", "stalwart", "fast_grower", "cyclical", "turnaround", "asset_play",
}


def _instant(value, field):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp") from exc
    if parsed.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp")
    return parsed


def idempotency_key(signal_id):
    if not isinstance(signal_id, str) or not signal_id.strip():
        raise ValueError("signal_id is required")
    return "lynch-buy-" + hashlib.sha256(signal_id.encode("utf-8")).hexdigest()


def _validate_signal(signal, ranked_row):
    if not isinstance(signal, dict) or signal.get("status") != "CONFIRMED":
        raise ValueError("only an explicit CONFIRMED entry signal can be considered")
    if not isinstance(ranked_row, dict) or ranked_row.get("status") != "RESEARCH_RANKED":
        raise ValueError("entry signal must belong to a ranked research row")
    if signal.get("side") != "BUY" or signal.get("source") != "LYNCH_STRATEGY":
        raise ValueError("unsupported or unproven signal source")
    if not isinstance(signal.get("rule_id"), str) or not signal["rule_id"].strip():
        raise ValueError("entry rule evidence is required")
    signal_at = signal.get("signal_at")
    executed_at = signal.get("execution_at")
    _instant(signal_at, "signal_at")
    _instant(executed_at, "execution_at")
    evidence = signal.get("evidence")
    strategy = signal.get("strategy_evidence")
    if not isinstance(evidence, dict) or not isinstance(strategy, dict):
        raise ValueError("market provenance and strategy evidence are required")
    category = strategy.get("category")
    if (strategy.get("status") != "RESEARCH_RANKED"
            or strategy.get("simulation_candidate") is not True
            or category not in _VALID_CATEGORIES
            or isinstance(strategy.get("score"), bool)
            or not isinstance(strategy.get("score"), (int, float))
            or not 70 <= strategy["score"] <= 100):
        raise ValueError("category policy does not confirm a simulation candidate")
    if evidence.get("instrument_id") != signal.get("instrument_id"):
        raise ValueError("signal and market instrument identity mismatch")
    if ranked_row.get("instrument_id") != signal.get("instrument_id"):
        raise ValueError("signal and ranked row instrument identity mismatch")
    if ranked_row.get("category_policy") != strategy:
        raise ValueError("strategy evidence does not match the ranked category policy")
    if evidence.get("currency") != signal.get("currency"):
        raise ValueError("signal and market currency mismatch")
    qualify_evidence(evidence, signal_at=signal_at, execution_at=executed_at)
    try:
        stop = Decimal(str(signal.get("stop_price")))
        price = Decimal(str(evidence.get("market_price")))
    except Exception as exc:
        raise ValueError("finite signal stop and market price are required") from exc
    if not stop.is_finite() or not price.is_finite() or stop <= 0 or stop >= price:
        raise ValueError("signal stop must be finite, positive, and below market price")
    key = idempotency_key(signal.get("signal_id"))
    return signal_at, executed_at, evidence, strategy, stop, price, key


def run_paper_orchestration(report, *, dsn=None, enabled=False, dry_run=False,
                            connect=None, ledger_factory=PostgresPaperLedger):
    """Consume only explicit scanner signals; never promote a research ranking.

    In dry-run mode the configured ledger is queried read-only and no writes occur.
    Live PAPER writes require both a validated signal and an explicit automation
    switch. Account/schema initialization is intentionally never performed here.
    """
    if (not isinstance(report, dict) or type(enabled) is not bool or type(dry_run) is not bool):
        return {"status": "BLOCKED", "reason": "INVALID_SCAN_REPORT", "signals": 0,
                "ledger_writes": 0, "real_orders": 0}
    if report.get("status") != "OK":
        return {"status": "BLOCKED", "reason": "SCAN_NOT_OK", "signals": 0,
                "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}
    if not isinstance(report.get("ranking"), list):
        return {"status": "BLOCKED", "reason": "INVALID_SCAN_REPORT", "signals": 0,
                "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}
    if report.get("source_policy") != "SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD":
        return {"status": "BLOCKED", "reason": "UNTRUSTED_SCAN_SOURCE_POLICY", "signals": 0,
                "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}

    ranking = report["ranking"]
    if any(not isinstance(row, dict) for row in ranking):
        return {"status": "BLOCKED", "reason": "INVALID_SCAN_ROW", "signals": 0,
                "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}
    signal_rows = [(row, row["paper_signal"]) for row in ranking
                   if row.get("paper_signal") is not None]
    signals = [signal for _row, signal in signal_rows]
    if not signals:
        return {"status": "NO_SIGNAL", "reason": "NO_CONFIRMED_ENTRY_SIGNAL",
                "signals": 0, "ledger_writes": 0, "real_orders": 0,
                "paper_enabled": False}
    if not enabled and not dry_run:
        return {"status": "DISABLED", "reason": "PAPER_AUTOMATION_NOT_ENABLED",
                "signals": len(signals), "ledger_writes": 0, "real_orders": 0,
                "paper_enabled": False}
    if not isinstance(dsn, str) or not dsn.strip():
        return {"status": "BLOCKED", "reason": "LYNCH_PAPER_DSN_NOT_CONFIGURED",
                "signals": len(signals), "ledger_writes": 0, "real_orders": 0,
                "paper_enabled": False}
    if connect is None:
        try:
            import psycopg
        except ImportError:
            return {"status": "BLOCKED", "reason": "POSTGRES_DRIVER_UNAVAILABLE",
                    "signals": len(signals), "ledger_writes": 0, "real_orders": 0,
                    "paper_enabled": False}
        connect = psycopg.connect

    try:
        validated = [_validate_signal(signal, row) for row, signal in signal_rows]
    except ValueError as exc:
        return {"status": "BLOCKED", "reason": str(exc), "signals": len(signals),
                "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}

    outcomes = []
    try:
        with connect(dsn) as connection:
            ledger = ledger_factory(connection)
            status = ledger.read_status(ACCOUNT_ID)
            if status.get("status") != "AVAILABLE":
                return {"status": "BLOCKED", "reason": "PAPER_LEDGER_UNAVAILABLE",
                        "signals": len(signals), "ledger_writes": 0, "real_orders": 0,
                        "paper_enabled": False}
            if len(signals) != 1:
                # Until the scanner exposes a portfolio-level risk snapshot for a
                # ranked batch, one-at-a-time processing prevents stale-size races.
                return {"status": "BLOCKED", "reason": "BATCH_RISK_SNAPSHOT_UNAVAILABLE",
                        "signals": len(signals), "ledger_writes": 0, "real_orders": 0,
                        "paper_enabled": False}
            signal = signals[0]
            signal_at, executed_at, evidence, strategy, stop, price, key = validated[0]
            if ledger.has_idempotency_key(key):
                return {"status": "DUPLICATE", "reason": None, "signals": 1,
                        "idempotency_key": key, "ledger_writes": 0,
                        "real_orders": 0, "paper_enabled": enabled and not dry_run}
            positions = status.get("positions", [])
            equity = status.get("equity_eur")
            cash = status.get("cash_eur")
            if equity is None:
                if positions:
                    return {"status": "BLOCKED", "reason": "CURRENT_EQUITY_UNAVAILABLE",
                            "signals": 1, "ledger_writes": 0, "real_orders": 0,
                            "paper_enabled": False}
                equity = cash
            eur_per_unit = evidence.get("eur_per_unit", 1)
            quantity = size_long_position(fractional=True,
                cash_eur=cash, equity_eur=equity, price=price,
                eur_per_unit=eur_per_unit, stop_price=stop,
                open_positions=len(positions),
            )
            if quantity <= 0:
                return {"status": "BLOCKED", "reason": "RISK_OR_CAPITAL_LIMIT",
                        "signals": 1, "ledger_writes": 0, "real_orders": 0,
                        "paper_enabled": False}
            if dry_run:
                return {"status": "DRY_RUN", "reason": None, "signals": 1,
                        "quantity": float(quantity), "idempotency_key": key,
                        "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}
            outcome = ledger.apply_fill(
                account_id=ACCOUNT_ID,
                instrument_id=signal["instrument_id"],
                side="BUY", quantity=quantity, price=price,
                currency=signal["currency"], idempotency_key=key,
                signal_at=signal_at, executed_at=executed_at,
                stop_price=stop, evidence=evidence,
                strategy_evidence=strategy,
            )
            outcomes.append(outcome)
    except (KeyError, TypeError, ValueError) as exc:
        return {"status": "BLOCKED", "reason": str(exc), "signals": len(signals),
                "ledger_writes": 0, "real_orders": 0, "paper_enabled": False}

    writes = sum(outcome.get("status") != "DUPLICATE" for outcome in outcomes)
    return {"status": "EXECUTED" if writes else "DUPLICATE", "reason": None,
            "signals": len(signals), "ledger_writes": writes, "real_orders": 0,
            "paper_enabled": enabled, "outcomes": outcomes}
