"""Research-only Peter Lynch long-only PAPER ledger with provenance and idempotent PostgreSQL writes.

This module never connects to a broker. Callers must provide source evidence for each
fill. staged_unverified is allowed only for explicitly labeled PAPER simulation;
legacy or missing provenance is rejected.
"""
from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR
import json

INITIAL_CASH_EUR = Decimal("500.00")
MAX_POSITIONS = 5
MAX_POSITION_EQUITY_FRACTION = Decimal("0.20")
MAX_TRADE_RISK_FRACTION = Decimal("0.02")
FEE_RATE = Decimal("0.001")
SLIPPAGE_RATE = Decimal("0.001")


def _decimal(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


def _instant(value, name):
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return parsed


def qualify_evidence(evidence, *, signal_at, execution_at):
    """Fail closed on stale, future, unpublished, or unproven market/fundamental rows."""
    if not isinstance(evidence, dict):
        raise ValueError("provenance evidence is required")
    signal = _instant(signal_at, "signal_at")
    execution = _instant(execution_at, "execution_at")
    if execution <= signal:
        raise ValueError("execution must occur after the signal")
    quality = evidence.get("quality_status")
    if quality != "staged_unverified":
        raise ValueError("only explicitly staged_unverified observations may enter PAPER")
    if evidence.get("source") != "MKD_OBSERVED":
        raise ValueError("market prices must come from the read-only MKD observation API")
    for key in ("provider", "source", "market_date", "published_at",
                "observed_at", "fundamentals_filed_at", "market_price",
                "expected_sessions_after_market"):
        if key not in evidence or (key != "expected_sessions_after_market" and not evidence.get(key)):
            raise ValueError(f"missing provenance field: {key}")
    market_day = date.fromisoformat(evidence["market_date"])
    published = _instant(evidence["published_at"], "published_at")
    observed = _instant(evidence["observed_at"], "observed_at")
    filed = date.fromisoformat(evidence["fundamentals_filed_at"])
    if published > observed or observed <= signal or observed > execution or observed.date() < market_day:
        raise ValueError("market publication/observation is future or inconsistent")
    sessions = evidence["expected_sessions_after_market"]
    if not isinstance(sessions, list):
        raise ValueError("expected exchange sessions must be a list")
    scheduled = [date.fromisoformat(item) for item in sessions]
    if any(day <= market_day or day > execution.date() for day in scheduled):
        raise ValueError("invalid expected-session provenance")
    if any(market_day < day <= execution.date() for day in scheduled):
        raise ValueError("market observation is stale by the instrument calendar")
    if filed >= signal.date():
        raise ValueError("fundamentals must be published before the signal date")
    if evidence.get("legacy_unverified"):
        raise ValueError("legacy unverified data are not PAPER-eligible")
    currency = evidence.get("currency")
    if currency not in ("EUR", "USD"):
        raise ValueError("unsupported currency")
    fx_rate = _decimal(evidence.get("eur_per_unit", 1), "eur_per_unit")
    if fx_rate <= 0 or (currency == "EUR" and fx_rate != 1):
        raise ValueError("invalid or inconsistent EUR FX rate")
    if _decimal(evidence["market_price"], "market_price") <= 0:
        raise ValueError("market price must be positive")
    if currency == "USD":
        if "eur_per_unit" not in evidence:
            raise ValueError("missing USD conversion rate")
        if evidence.get("fx_source") != "ECB" or not evidence.get("fx_date") or not evidence.get("fx_observed_at"):
            raise ValueError("USD PAPER requires a dated ECB FX observation")
        fx_day = date.fromisoformat(evidence["fx_date"])
        fx_observed = _instant(evidence["fx_observed_at"], "fx_observed_at")
        if fx_day > execution.date() or fx_observed > execution:
            raise ValueError("FX observation is future")
    return currency, fx_rate


def size_long_position(*, cash_eur, equity_eur, price, eur_per_unit,
                       stop_price, max_positions=MAX_POSITIONS,
                       open_positions=0, risk_fraction=MAX_TRADE_RISK_FRACTION,
                       exposure_fraction=MAX_POSITION_EQUITY_FRACTION,
                       fee_rate=FEE_RATE, slippage_rate=SLIPPAGE_RATE, fractional=False):
    """PAPER long sizing, capped by both 2% stop risk and 20% exposure."""
    cash, equity = _decimal(cash_eur, "cash_eur"), _decimal(equity_eur, "equity_eur")
    px, fx = _decimal(price, "price"), _decimal(eur_per_unit, "eur_per_unit")
    stop = _decimal(stop_price, "stop_price")
    if cash < 0 or equity <= 0 or px <= 0 or fx <= 0 or stop <= 0 or stop >= px:
        raise ValueError("invalid long risk inputs")
    if type(open_positions) is not int or open_positions < 0 or open_positions >= max_positions:
        return 0
    fee, slip = _decimal(fee_rate, "fee_rate"), _decimal(slippage_rate, "slippage_rate")
    risk = _decimal(risk_fraction, "risk_fraction")
    exposure = _decimal(exposure_fraction, "exposure_fraction")
    if min(fee, slip, risk, exposure) < 0 or slip >= 1:
        raise ValueError("invalid cost or risk parameter")
    fill = px * (1 + slip)
    cost_per_share = fill * fx * (1 + fee)
    net_stop = stop * fx * (1 - slip) * (1 - fee)
    risk_per_share = cost_per_share - net_stop
    if fee >= 1 or risk_per_share <= 0:
        raise ValueError("invalid round-trip cost")
    if fractional:
        limit = min(cash / cost_per_share, equity * exposure / cost_per_share,
                    equity * risk / risk_per_share)
        qty = limit.quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)
        return qty if money(qty * fill * fx * fee) > 0 or fee == 0 else 0
    by_risk = int((equity * risk / risk_per_share).to_integral_value(rounding=ROUND_FLOOR))
    by_exposure = int((equity * exposure / cost_per_share).to_integral_value(rounding=ROUND_FLOOR))
    by_cash = int((cash / cost_per_share).to_integral_value(rounding=ROUND_FLOOR))
    return max(0, min(by_risk, by_exposure, by_cash))


def simulate_long_cycle(*, signal_at, bars, stop_price, exit_signal_dates=(),
                        fee_rate=FEE_RATE, slippage_rate=SLIPPAGE_RATE):
    """Deterministic one-position scenario; entries/exits fill on the next bar.

    The signal bar can never be used as a fill. Exit rules are evaluated at a close
    and fill at the first subsequent bar. If no exit occurs, the position stays open.
    """
    signal = _instant(signal_at, "signal_at")
    parsed = []
    for row in bars:
        day = date.fromisoformat(row["date"])
        close = _decimal(row["close"], "close")
        if close <= 0 or (parsed and day <= parsed[-1][0]):
            raise ValueError("bars must be positive and strictly chronological")
        parsed.append((day, close))
    entry_index = next((i for i, (day, _) in enumerate(parsed)
                        if day > signal.date()), None)
    if entry_index is None:
        return {"status": "NO_POST_SIGNAL_PRICE", "trades": []}
    entry_day, reference = parsed[entry_index]
    stop = _decimal(stop_price, "stop_price")
    if stop <= 0 or stop >= reference:
        return {"status": "NO_VALID_RISK_SIZE", "trades": []}
    fee, slip = _decimal(fee_rate, "fee_rate"), _decimal(slippage_rate, "slippage_rate")
    entry = reference * (1 + slip)
    exit_index, reason = None, None
    explicit = {date.fromisoformat(day) for day in exit_signal_dates}
    for i in range(entry_index, len(parsed) - 1):
        day, close = parsed[i]
        if close <= stop:
            exit_index, reason = i + 1, "STOP"
            break
        if day.isoformat() in explicit:
            exit_index, reason = i + 1, "THESIS_INVALIDATION"
            break
    if exit_index is None:
        return {"status": "OPEN", "entry_date": entry_day.isoformat(),
                "entry_price": str(entry), "trades": [
                    {"side": "BUY", "date": entry_day.isoformat(), "price": str(entry)}]}
    exit_day, exit_reference = parsed[exit_index]
    exit_price = exit_reference * (1 - slip)
    net_return = (exit_price * (1 - fee) - entry * (1 + fee)) / (entry * (1 + fee))
    return {"status": "CLOSED", "entry_date": entry_day.isoformat(),
            "exit_date": exit_day.isoformat(), "exit_reason": reason,
            "return_fraction": str(net_return), "trades": [
                {"side": "BUY", "date": entry_day.isoformat(), "price": str(entry)},
                {"side": "SELL", "date": exit_day.isoformat(), "price": str(exit_price),
                 "reason": reason}]}


class PostgresPaperLedger:
    """LynchGrowth PostgreSQL ledger. Supply a configured psycopg connection."""

    DDL = (
        """CREATE TABLE IF NOT EXISTS lg_paper_account (
          account_id TEXT PRIMARY KEY, currency TEXT NOT NULL CHECK(currency='EUR'),
          initial_cash NUMERIC(18,2) NOT NULL CHECK(initial_cash=500),
          cash NUMERIC(24,8) NOT NULL CHECK(cash>=0), created_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
        """CREATE TABLE IF NOT EXISTS lg_paper_position (
          account_id TEXT NOT NULL REFERENCES lg_paper_account(account_id),
          instrument_id UUID NOT NULL, currency TEXT NOT NULL CHECK(currency IN ('EUR','USD')),
          quantity NUMERIC(25,6) NOT NULL CHECK(quantity>0), entry_price NUMERIC(24,8) NOT NULL,
          stop_price NUMERIC(24,8) NOT NULL, eur_per_unit NUMERIC(24,12) NOT NULL,
          opened_at TIMESTAMPTZ NOT NULL, PRIMARY KEY(account_id,instrument_id))""",
        """CREATE TABLE IF NOT EXISTS lg_paper_trade (
          id BIGSERIAL PRIMARY KEY, account_id TEXT NOT NULL REFERENCES lg_paper_account(account_id),
          instrument_id UUID NOT NULL, side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
          quantity NUMERIC(25,6) NOT NULL CHECK(quantity>0), price NUMERIC(24,8) NOT NULL,
          fee_eur NUMERIC(18,8) NOT NULL, currency TEXT NOT NULL CHECK(currency IN ('EUR','USD')),
          idempotency_key TEXT NOT NULL UNIQUE, signal_at TIMESTAMPTZ NOT NULL,
          executed_at TIMESTAMPTZ NOT NULL, evidence JSONB NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS lg_paper_valuation (
          account_id TEXT NOT NULL REFERENCES lg_paper_account(account_id),
          valuation_date DATE NOT NULL, cash_eur NUMERIC(24,8) NOT NULL,
          equity_eur NUMERIC(24,8) NOT NULL, evidence JSONB NOT NULL,
          PRIMARY KEY(account_id,valuation_date))""",
    )

    def __init__(self, connection):
        self.connection = connection

    def initialize(self):
        with self.connection.transaction():
            with self.connection.cursor() as cur:
                for statement in self.DDL:
                    cur.execute(statement)

    def ensure_account(self, account_id):
        with self.connection.transaction():
            with self.connection.cursor() as cur:
                cur.execute("""INSERT INTO lg_paper_account(account_id,currency,initial_cash,cash)
                    VALUES (%s,'EUR',500,500) ON CONFLICT(account_id) DO NOTHING""", (account_id,))
                cur.execute("SELECT currency,initial_cash,cash FROM lg_paper_account WHERE account_id=%s FOR UPDATE",
                            (account_id,))
                row = cur.fetchone()
                if not row or row[0] != "EUR" or Decimal(row[1]) != INITIAL_CASH_EUR:
                    raise ValueError("paper account invariant failed")
                return {"currency": row[0], "initial_cash_eur": str(row[1]), "cash_eur": str(row[2])}

    def apply_fill(self, *, account_id, instrument_id, side, quantity, price, currency,
                   idempotency_key, signal_at, executed_at, stop_price, evidence,
                   strategy_evidence=None, exit_reason=None):
        if side not in ("BUY", "SELL") or not valid_quantity(quantity):
            raise ValueError("only positive six-decimal long-only fills are supported")
        px = _decimal(price, "price")
        if px <= 0 or not idempotency_key:
            raise ValueError("price and idempotency key required")
        unit, fx = qualify_evidence(evidence, signal_at=signal_at, execution_at=executed_at)
        if currency != unit:
            raise ValueError("fill and evidence currency mismatch")
        if str(evidence.get("instrument_id", instrument_id)) != str(instrument_id):
            raise ValueError("fill and evidence instrument mismatch")
        if px != _decimal(evidence["market_price"], "market_price"):
            raise ValueError("fill reference price does not match MKD evidence")
        if side == "BUY":
            if stop_price is None or not 0 < _decimal(stop_price, "stop_price") < px:
                raise ValueError("BUY requires a stop below its reference price")
            if not isinstance(strategy_evidence, dict):
                raise ValueError("BUY requires a Lynch category simulation signal")
            score = _decimal(strategy_evidence.get("score"), "strategy score")
            if (strategy_evidence.get("status") != "RESEARCH_RANKED"
                    or strategy_evidence.get("simulation_candidate") is not True
                    or strategy_evidence.get("category") not in
                       ("slow_grower","stalwart","fast_grower","cyclical","turnaround","asset_play")
                    or not 70 <= score <= 100):
                raise ValueError("BUY requires a category-rules score of at least 70")
        elif exit_reason not in ("STOP", "THESIS_INVALIDATION", "VALUATION_RISK"):
            raise ValueError("SELL requires a documented strategy exit reason")
        fill_price = px * (1 + SLIPPAGE_RATE if side == "BUY" else 1 - SLIPPAGE_RATE)
        notional_eur = fill_price * quantity * fx
        fee_eur = money(notional_eur * FEE_RATE)
        notional_eur = money(notional_eur)
        if notional_eur <= 0 or fee_eur <= 0:
            raise ValueError("amount below ledger fee precision")
        with self.connection.transaction():
            with self.connection.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (idempotency_key,))
                cur.execute("SELECT id FROM lg_paper_trade WHERE idempotency_key=%s", (idempotency_key,))
                if cur.fetchone():
                    return {"status": "DUPLICATE", "idempotency_key": idempotency_key}
                cur.execute("SELECT cash FROM lg_paper_account WHERE account_id=%s FOR UPDATE", (account_id,))
                account = cur.fetchone()
                if not account:
                    raise ValueError("paper account does not exist")
                cash = Decimal(account[0])
                cur.execute("SELECT quantity,currency,opened_at FROM lg_paper_position WHERE account_id=%s AND instrument_id=%s FOR UPDATE",
                            (account_id, instrument_id))
                position = cur.fetchone()
                if side == "BUY":
                    if position:
                        raise ValueError("position already open; pyramiding is disabled")
                    cur.execute("SELECT count(*) FROM lg_paper_position WHERE account_id=%s", (account_id,))
                    if int(cur.fetchone()[0]) >= MAX_POSITIONS:
                        raise ValueError("position limit reached")
                    if notional_eur + fee_eur > cash:
                        raise ValueError("insufficient EUR cash")
                    cur.execute("""SELECT COALESCE(sum(quantity*entry_price*eur_per_unit),0)
                        FROM lg_paper_position WHERE account_id=%s""", (account_id,))
                    invested = Decimal(cur.fetchone()[0])
                    equity = cash + invested
                    risk_per_share = (fill_price * (1+FEE_RATE) - _decimal(stop_price, "stop_price") * (1-SLIPPAGE_RATE) * (1-FEE_RATE)) * fx
                    if risk_per_share * quantity > equity * MAX_TRADE_RISK_FRACTION:
                        raise ValueError("position exceeds the 2% stop-risk limit")
                    if notional_eur + fee_eur > equity * MAX_POSITION_EQUITY_FRACTION:
                        raise ValueError("position exceeds the 20% exposure limit")
                    new_cash = cash - notional_eur - fee_eur
                    cur.execute("""INSERT INTO lg_paper_position
                        (account_id,instrument_id,currency,quantity,entry_price,stop_price,eur_per_unit,opened_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (account_id,instrument_id,currency,quantity,fill_price,stop_price,fx,executed_at))
                else:
                    if not position or position[0] < quantity:
                        raise ValueError("SELL exceeds existing long position")
                    if position[1] != currency or position[2] >= _instant(executed_at, "executed_at"):
                        raise ValueError("SELL currency or time conflicts with held position")
                    new_cash = cash + notional_eur - fee_eur
                    if quantity == position[0]:
                        cur.execute("DELETE FROM lg_paper_position WHERE account_id=%s AND instrument_id=%s",
                                    (account_id,instrument_id))
                    else:
                        cur.execute("UPDATE lg_paper_position SET quantity=quantity-%s WHERE account_id=%s AND instrument_id=%s",
                                    (quantity,account_id,instrument_id))
                cur.execute("UPDATE lg_paper_account SET cash=%s WHERE account_id=%s", (new_cash,account_id))
                cur.execute("""INSERT INTO lg_paper_trade
                    (account_id,instrument_id,side,quantity,price,fee_eur,currency,idempotency_key,
                     signal_at,executed_at,evidence)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                    (account_id,instrument_id,side,quantity,fill_price,fee_eur,currency,idempotency_key,
                     signal_at,executed_at,json.dumps({
                         "market": evidence, "strategy": strategy_evidence,
                         "exit_reason": exit_reason,
                     },allow_nan=False)))
        return {"status": "RECORDED", "cash_eur": str(new_cash), "fee_eur": str(fee_eur)}

    def mark_to_market(self, *, account_id, valuation_date, valuation_at, marks):
        """Value only the persisted open positions from same-session MKD evidence."""
        day = date.fromisoformat(valuation_date)
        instant = _instant(valuation_at, "valuation_at")
        if instant.date() != day or not isinstance(marks, list):
            raise ValueError("valuation date/time and mark list are required")
        with self.connection.transaction():
            with self.connection.cursor() as cur:
                cur.execute("SELECT cash FROM lg_paper_account WHERE account_id=%s FOR UPDATE",
                            (account_id,))
                row = cur.fetchone()
                if not row:
                    raise ValueError("paper account does not exist")
                cash = Decimal(row[0])
                cur.execute("""SELECT instrument_id,currency,quantity FROM lg_paper_position
                    WHERE account_id=%s ORDER BY instrument_id FOR UPDATE""", (account_id,))
                positions = {str(r[0]): (r[1], Decimal(r[2])) for r in cur.fetchall()}
                mark_map = {}
                total = cash
                stored_marks = []
                for mark in marks:
                    if not isinstance(mark, dict):
                        raise ValueError("each mark must be an object")
                    instrument = str(mark.get("instrument_id", ""))
                    if instrument in mark_map or instrument not in positions:
                        raise ValueError("duplicate or unexpected instrument mark")
                    currency, quantity = positions[instrument]
                    if mark.get("currency") != currency:
                        raise ValueError("mark currency does not match open position")
                    evidence = mark.get("evidence")
                    if not isinstance(evidence, dict) or evidence.get("source") != "MKD_OBSERVED" or evidence.get("quality_status") != "staged_unverified":
                        raise ValueError("mark requires staged MKD provenance")
                    for key in ("provider","market_date","published_at","observed_at",
                                "expected_sessions_after_market"):
                        if key not in evidence or (key != "expected_sessions_after_market" and not evidence.get(key)):
                            raise ValueError("mark provenance is incomplete")
                    market_day = date.fromisoformat(evidence["market_date"])
                    published = _instant(evidence["published_at"], "published_at")
                    observed = _instant(evidence["observed_at"], "observed_at")
                    if market_day > day or published > observed or observed > instant or observed.date() < market_day:
                        raise ValueError("mark is future or temporally inconsistent")
                    sessions = evidence["expected_sessions_after_market"]
                    if not isinstance(sessions,list):
                        raise ValueError("expected exchange sessions must be a list")
                    scheduled = [date.fromisoformat(item) for item in sessions]
                    if any(item <= market_day or item > day for item in scheduled):
                        raise ValueError("invalid expected-session provenance")
                    if any(market_day < item <= day for item in scheduled):
                        raise ValueError("mark is stale by the instrument calendar")
                    price = _decimal(mark.get("price"), "mark price")
                    if price <= 0 or evidence.get("market_price") is None or price != _decimal(evidence["market_price"], "evidence market price"):
                        raise ValueError("mark price does not match MKD evidence")
                    fx = _decimal(mark.get("eur_per_unit",1),"eur_per_unit")
                    if fx <= 0 or (currency == "EUR" and fx != 1):
                        raise ValueError("invalid mark FX")
                    if (str(evidence.get("instrument_id", instrument)) != instrument
                            or evidence.get("currency") != currency
                            or _decimal(evidence.get("eur_per_unit", 1), "mark evidence FX") != fx):
                        raise ValueError("mark identity, currency or FX conflicts with evidence")
                    if currency == "USD":
                        if "eur_per_unit" not in evidence or "eur_per_unit" not in mark:
                            raise ValueError("missing USD mark conversion rate")
                        if evidence.get("fx_source") != "ECB" or not evidence.get("fx_date") or not evidence.get("fx_observed_at"):
                            raise ValueError("USD mark requires dated ECB FX provenance")
                        fx_day=date.fromisoformat(evidence["fx_date"])
                        fx_observed=_instant(evidence["fx_observed_at"],"fx_observed_at")
                        if fx_day>day or fx_observed>instant:
                            raise ValueError("FX mark is future")
                    mark_map[instrument] = True
                    total += price * quantity * fx
                    stored_marks.append({
                        "instrument_id": instrument, "currency": currency,
                        "quantity": str(quantity), "price": str(price),
                        "eur_per_unit": str(fx), "evidence": evidence,
                    })
                if set(mark_map) != set(positions):
                    raise ValueError("every open position requires exactly one MKD mark")
                total = money(total)
                cur.execute("""INSERT INTO lg_paper_valuation(account_id,valuation_date,cash_eur,equity_eur,evidence)
                    VALUES (%s,%s,%s,%s,%s::jsonb)
                    ON CONFLICT(account_id,valuation_date) DO NOTHING""",
                    (account_id,day,cash,total,json.dumps(stored_marks,allow_nan=False)))
                cur.execute("""SELECT cash_eur,equity_eur FROM lg_paper_valuation
                    WHERE account_id=%s AND valuation_date=%s""",(account_id,day))
                stored=cur.fetchone()
                if Decimal(stored[0]) != cash or Decimal(stored[1]) != total:
                    raise ValueError("valuation date already recorded with different values")
                return {"cash_eur":str(cash),"equity_eur":str(total),
                        "valuation_date":day.isoformat(),"marks":stored_marks}


    def read_status(self, account_id):
        """Read persisted PAPER status under a transaction PostgreSQL enforces as read-only."""
        with self.connection.transaction():
            with self.connection.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("""SELECT currency,initial_cash,cash,created_at
                    FROM lg_paper_account WHERE account_id=%s""", (account_id,))
                account = cur.fetchone()
                if not account:
                    return {"status": "ACCOUNT_UNINITIALIZED", "account_id": account_id,
                            "positions": [], "trade_count": 0, "last_trade_at": None,
                            "cash_eur": None, "equity_eur": None, "last_valuation": None,
                            "paper_enabled": False, "paper_eligible": False}
                cur.execute("""SELECT instrument_id,currency,quantity,entry_price,stop_price,opened_at
                    FROM lg_paper_position WHERE account_id=%s ORDER BY instrument_id""", (account_id,))
                positions = [{"instrument_id": str(row[0]), "currency": row[1],
                              "quantity": str(row[2]), "entry_price": str(row[3]),
                              "stop_price": str(row[4]), "opened_at": row[5].isoformat()}
                             for row in cur.fetchall()]
                cur.execute("""SELECT valuation_date,cash_eur,equity_eur
                    FROM lg_paper_valuation WHERE account_id=%s
                    ORDER BY valuation_date DESC LIMIT 1""", (account_id,))
                valuation = cur.fetchone()
                cur.execute("""SELECT count(*),max(executed_at) FROM lg_paper_trade
                    WHERE account_id=%s""", (account_id,))
                trade_count, last_trade_at = cur.fetchone()
                return {
                    "status": "AVAILABLE", "account_id": account_id,
                    "currency": account[0], "initial_cash_eur": str(account[1]),
                    "cash_eur": str(account[2]), "equity_eur": str(valuation[2]) if valuation else None,
                    "last_valuation": ({"date": valuation[0].isoformat(),
                                        "cash_eur": str(valuation[1]),
                                        "equity_eur": str(valuation[2])} if valuation else None),
                    "positions": positions, "trade_count": int(trade_count),
                    "last_trade_at": last_trade_at.isoformat() if last_trade_at else None,
                    "created_at": account[3].isoformat(),
                    "paper_enabled": False, "paper_eligible": False,
                }

    def has_idempotency_key(self, key):
        """Read-only duplicate check; apply_fill still enforces uniqueness atomically."""
        if not isinstance(key, str) or not key:
            raise ValueError("idempotency key is required")
        with self.connection.transaction():
            with self.connection.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("SELECT 1 FROM lg_paper_trade WHERE idempotency_key=%s", (key,))
                return cur.fetchone() is not None


def read_status_from_dsn(dsn, account_id="lynchgrowth-paper-500-eur"):
    """Read-only optional status probe; never initializes schema or creates an account."""
    if not isinstance(dsn, str) or not dsn.strip():
        return {"status": "UNCONFIGURED", "paper_enabled": False,
                "paper_eligible": False, "positions": [], "trade_count": 0,
                "reason": "LYNCH_PAPER_DSN is not configured"}
    try:
        import psycopg
    except ImportError:
        return {"status": "DRIVER_UNAVAILABLE", "paper_enabled": False,
                "paper_eligible": False, "positions": [], "trade_count": 0,
                "reason": "PostgreSQL driver is unavailable"}
    try:
        with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as connection:
            return PostgresPaperLedger(connection).read_status(account_id)
    except psycopg.errors.UndefinedTable:
        return {"status": "SCHEMA_UNINITIALIZED", "paper_enabled": False,
                "paper_eligible": False, "positions": [], "trade_count": 0,
                "reason": "PAPER ledger schema is not initialized"}
    except psycopg.Error:
        return {"status": "UNAVAILABLE", "paper_enabled": False,
                "paper_eligible": False, "positions": [], "trade_count": 0,
                "reason": "PAPER ledger read failed"}

def valid_quantity(q):
    return (type(q) in (int, Decimal) and Decimal(q).is_finite()
            and 0 < q < 10**19 and Decimal(q).as_tuple().exponent >= -6)

def money(value):
    from decimal import ROUND_HALF_UP
    return value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
