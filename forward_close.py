"""Forward-only companion for the validated daily scan. No broker or schema setup."""
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg
from market_calendar import expected_sessions
from observed_fx import observed_rate
from paper_orchestration import ACCOUNT_ID, _validate_signal
from paper_portfolio import PostgresPaperLedger, size_long_position

RULE = 'PEG_CROSS_1_CATEGORY_70_STOP_10_V1'


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError('missing timestamp zone')
    return dt


def ready(row):
    if row['status'] != 'RESEARCH_RANKED':
        return False
    p = row['category_policy']
    return (p['status'] == 'RESEARCH_RANKED' and p.get('simulation_candidate') is True
            and 70 <= p['score'] <= 100 and row['profile']['provenance_complete'] is True
            and row['profile']['latest']['accession']
            and 0 < row['metrics']['peg'] <= 1)


def evidence(row, now):
    m = row['market']
    day = date.fromisoformat(m['date'])
    sessions = expected_sessions(row['mic'], day, now.date(), as_of=now)
    if (sessions != [day] or row['status'] not in ('RESEARCH_RANKED', 'MARK_ONLY')
            or m['source'] != 'MKD_OBSERVED' or m['quality_status'] != 'staged_unverified'
            or m['provider'] != 'yahoo' or m['revision'] < 1
            or not instant(m['published_at']) <= instant(m['observed_at']) ==
            instant(m['first_available_at']) <= instant(m['ingested_at']) <= now
            or not row['identity_valid_from'] <= m['date']
            or (row['identity_valid_to'] and row['identity_valid_to'] <= now.date().isoformat())):
        raise ValueError('identity, calendar or MKD evidence unavailable')
    filing = row['profile']['latest']
    if not filing['accession'] or filing['filed'] >= m['date']:
        raise ValueError('SEC filing cutoff unavailable')
    fx = observed_rate(day, now) if row['currency'] == 'USD' else {'eur_per_unit': '1'}
    return {**m, **fx, 'instrument_id': row['instrument_id'], 'market_date': m['date'],
            'market_price': m['close'], 'expected_sessions_after_market': [],
            'currency': row['currency'], 'fundamentals_filed_at': filing['filed'],
            'accession': filing['accession'], 'mic': row['mic'], 'cik': row['cik'],
            'warning': 'staged_unverified / PAPER only'}


def consecutive(earlier, row, now):
    if any(earlier[k] != row[k] for k in ('instrument_id','symbol','mic','currency','cik',
                                          'identity_valid_from','identity_valid_to')):
        return False
    start, end = [date.fromisoformat(r['market']['date']) for r in (earlier, row)]
    return start < end and expected_sessions(row['mic'], start, end, as_of=now) == [start, end]


def entry(previous, row, now):
    return (previous is not None and previous['status'] == 'RESEARCH_RANKED' and consecutive(previous, row, now)
            and previous['profile']['latest']['accession'] == row['profile']['latest']['accession']
            and previous['metrics']['peg'] > 1 and ready(row))


def after_signal(at, row):
    import exchange_calendars as xcals
    close = xcals.get_calendar(row["mic"]).session_close(row["market"]["date"])
    return instant(at) < close.to_pydatetime() <= instant(row["market"]["published_at"])


def held_observation(previous, now):
    """Maintain stops and marks if the research screen no longer ranks a holding."""
    from mkd_observations import observed_history
    end = now.date() - timedelta(days=1)
    start = date.fromisoformat(previous['market']['date'])
    history = observed_history(previous['instrument_id'], currency=previous['currency'],
        mic=previous['mic'], start=start, end=end, as_of=now)
    ident = history['instrument_identity']
    if (ident['symbol'] != previous['symbol'] or ident['provider'] != 'yahoo'
            or ident['valid_from'][:10] != previous['identity_valid_from']
            or (ident.get('valid_to') or '')[:10] != (previous.get('identity_valid_to') or '')):
        raise ValueError('holding identity changed')
    actual = [date.fromisoformat(item['date']) for item in history['items']]
    if not actual or actual != expected_sessions(previous['mic'], start, end, as_of=now):
        raise ValueError('missing held instrument session')
    return {**previous, 'status': 'MARK_ONLY', 'metrics': {'peg': None},
            'market': {**history['items'][-1], 'source': 'MKD_OBSERVED'}}


def execute(ledger, state, rows, status, now, approved):
    held = {p['instrument_id']: p for p in status['positions']}
    previous = state.get('rows', {})
    pending = {}
    proof = {}
    fills = []
    marks = {}
    cash = Decimal(status['cash_eur'])
    equity = cash
    for iid, pos in held.items():
        if iid not in rows:
            rows[iid] = held_observation(previous[iid], now)
        ev = evidence(rows[iid], now)
        if pos['currency'] != ev['currency']:
            raise ValueError('held currency changed')
        equity += Decimal(str(ev['market_price'])) * Decimal(ev['eur_per_unit']) * Decimal(str(pos['quantity']))
        marks[iid] = ev
    if approved and state.get('rule') == RULE:
        for iid, side in state['pending'].items():
            old, row = previous[iid], rows.get(iid)
            if row and row['market']['date'] == old['market']['date']:
                pending[iid] = side
                if side == 'BUY':
                    proof[iid] = state['crossing_evidence'][iid]
                continue
            if not row or not consecutive(old, row, now):
                if side == 'SELL':
                    raise ValueError('exit missing first subsequent session')
                continue
            at = state['at']
            ev = marks.get(iid) or evidence(row, now)
            if (instant(at) >= instant(ev['observed_at'])
                    or not after_signal(at, row)):
                raise ValueError('fill must be on a new session after signal')
            price = Decimal(str(ev['market_price']))
            params = dict(account_id=ACCOUNT_ID, instrument_id=iid, side=side,
                          price=price, currency=row['currency'], signal_at=at,
                          executed_at=now.isoformat(), evidence=ev)
            if side == 'SELL':
                pos = held[iid]
                reason = exit_rule(old, pos)
                if not reason:
                    raise ValueError('exit trigger not confirmed')
                ledger.apply_fill(**params, quantity=Decimal(str(pos['quantity'])), stop_price=None,
                                  exit_reason=reason, idempotency_key=f'lg-exit-{iid}-{at}')
                del marks[iid]
            elif side == 'BUY' and iid not in held and ready(old) and ready(row):
                if old['profile']['latest']['accession'] != ev['accession']:
                    continue
                baseline = state['crossing_evidence'][iid]
                if not entry(baseline, old, instant(at)):
                    raise ValueError('unverified PEG crossing')
                ev['entry_rule'] = RULE
                ev['prior_peg'] = baseline['metrics']['peg']
                ev['signal_peg'] = old['metrics']['peg']
                ev['prior_market'] = baseline['market']
                ev['signal_market'] = old['market']
                stop = price * Decimal('0.90')
                signal = dict(status='CONFIRMED', side='BUY', source='LYNCH_STRATEGY',
                              rule_id=RULE, signal_id=f'{RULE}-{iid}-{at}', instrument_id=iid,
                              currency=row['currency'], signal_at=at, execution_at=now.isoformat(),
                              evidence=ev, strategy_evidence=old['category_policy'], stop_price=str(stop))
                key = _validate_signal(signal, old)[-1]
                qty = size_long_position(fractional=True, cash_eur=cash, equity_eur=equity, price=price,
                                         eur_per_unit=ev['eur_per_unit'], stop_price=stop,
                                         open_positions=len(held))
                if not qty:
                    continue
                ledger.apply_fill(**params, quantity=qty, stop_price=stop, idempotency_key=key,
                                  strategy_evidence=old['category_policy'])
                marks[iid] = ev
            else:
                continue
            fills.append([iid, side])
    if approved:
        for row in rows.values():
            if ready(row):
                evidence(row, now)
        for iid, pos in held.items():
            if iid in marks and exit_rule(rows[iid], pos):
                pending[iid] = 'SELL'
        candidates = [i for i in rows if i not in marks and i not in held
                      and entry(previous.get(i), rows[i], now)]
        if len(candidates) == 1 and 'BUY' not in pending.values():
            iid = candidates[0]
            pending[iid] = 'BUY'
            proof[iid] = previous[iid]
    valuation = ledger.mark_to_market(account_id=ACCOUNT_ID,
        valuation_date=now.date().isoformat(), valuation_at=now.isoformat(),
        marks=[dict(instrument_id=i, currency=e['currency'], price=e['market_price'],
                    eur_per_unit=e['eur_per_unit'], evidence=e) for i,e in marks.items()])
    return dict(at=now.isoformat(), rows=rows, pending=pending, fills=fills, crossing_evidence=proof,
                rule=RULE if approved else None, valuation=valuation, real_orders=0)


def exit_rule(row, pos):
    if Decimal(str(row['market']['close'])) <= Decimal(pos['stop_price']):
        return 'STOP'
    if row['metrics']['peg'] is not None and row['metrics']['peg'] > 1:
        return 'THESIS_INVALIDATION'


def _publish(target, payload):
    """The file is a cache. PostgreSQL already committed this exact payload."""
    with NamedTemporaryFile('wb', dir=target.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
            os.replace(temporary, target)
            fd = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)


def verify_snapshot(state, status):
    """Refuse to display or execute a cache which contradicts the ledger."""
    last = status["last_valuation"]
    if not last:
        raise ValueError("missing valuation")
    valuation = state['valuation']
    if (instant(state['at']).date().isoformat() != last['date']
            or valuation['valuation_date'] != last['date']
            or Decimal(valuation['cash_eur']) != Decimal(last['cash_eur'])
            or Decimal(valuation['equity_eur']) != Decimal(last['equity_eur'])
            or Decimal(last['cash_eur']) != Decimal(status['cash_eur'])
            or {m['instrument_id']: Decimal(m['quantity']) for m in valuation['marks']}
            != {p['instrument_id']: Decimal(p['quantity']) for p in status['positions']}):
        raise ValueError('state and portfolio disagree')
    if len(valuation["marks"]) != len(status["positions"]):
        raise ValueError("duplicate or missing mark")


def _reconcile(db, target, status):
    persisted = db.execute(
        """SELECT valuation_date,state_text,state_sha256 FROM lg_paper_close
           WHERE account_id=%s ORDER BY valuation_date DESC LIMIT 1""",
        (ACCOUNT_ID,)).fetchone()
    last = status['last_valuation']
    cached = target.read_bytes() if target.exists() else None
    if persisted:
        day, text, digest = persisted
        payload = text.encode('utf-8')
        if (not last or day.isoformat() != last['date']
                or hashlib.sha256(payload).hexdigest() != digest):
            raise ValueError('inconsistent committed close')
    elif not last and cached is None:
        if status['positions'] or status['trade_count']:
            raise ValueError('missing close history for existing exposure')
        return {}
    elif not last or cached is None:
        raise ValueError('missing pre-migration close or valuation')
    else:
        # Legacy deployments have a file and an independently stored valuation.
        # Never backfill trades or invent missing state.
        payload = cached
    state = json.loads(payload)
    verify_snapshot(state, status)
    if persisted and cached != payload:
        _publish(target, payload)
    return state


def close(db, directory, now, approved=False):
    if db.info.dbname != 'lynchgrowth_paper':
        raise ValueError('unexpected ledger')
    if not db.autocommit or now.utcoffset() is None:
        raise ValueError('standalone session and timezone required')
    if not db.execute("SELECT pg_try_advisory_lock(30142026)").fetchone()[0]:
        raise RuntimeError("concurrent daily close")
    try:
        return _close_locked(db, directory, now, approved)
    finally:
        db.execute("SELECT pg_advisory_unlock(30142026)")


def _close_locked(db, directory, now, approved):
    ledger = PostgresPaperLedger(db)
    status = ledger.read_status(ACCOUNT_ID)
    if status['status'] != 'AVAILABLE' or Decimal(status['initial_cash_eur']) != 500:
        raise ValueError('existing isolated account required')
    target = directory / 'forward.json'
    state = _reconcile(db, target, status)
    if state:
        previous = instant(state['at'])
        if previous > now:
            raise ValueError('future close state')
        if previous.date() == now.date():
            return 'already closed'
    report = json.loads((directory/'latest.json').read_text())
    cutoff = instant(report['as_of'])
    if (report['source_policy'] != 'SEC_COMPANYFACTS_PLUS_READ_ONLY_MKD'
            or report['status'] != 'OK' or report['paper_execution']['status'] != 'NO_SIGNAL'
            or not now - timedelta(hours=2) <= cutoff <= now or cutoff.date() != now.date()):
        raise ValueError('fresh completed scan with no competing execution required')
    rows = {r['instrument_id']: r for r in report['ranking']}
    if len(rows) != len(report['ranking']):
        raise ValueError('ambiguous scanner rows')
    with db.transaction():
        result = execute(ledger, state, rows, status, now, approved)
        payload = json.dumps(result, allow_nan=False).encode('utf-8')
        db.execute("""INSERT INTO lg_paper_close
             (account_id,valuation_date,state_text,state_sha256) VALUES (%s,%s,%s,%s)""",
             (ACCOUNT_ID, now.date(), payload.decode('utf-8'), hashlib.sha256(payload).hexdigest()))
    _publish(target, payload)
    return result['valuation']


def _review_after_commit(directory, result):
    if result == 'already closed':
        return
    try:
        from issuer_job import after_close
        after_close(directory)
    except Exception:
        # A separate research export cannot change a committed close or
        # cause the scheduler to repeat it. No data or credentials in logs.
        import sys
        print('LynchGrowth issuer review unavailable after close', file=sys.stderr)


def main():
    approved = (os.getenv('LYNCH_ENTRY_RULE') == RULE
                and os.getenv('LYNCH_PAPER_AUTOMATION_ENABLED') == 'true'
                and os.getenv('LYNCH_PAPER_DRY_RUN') == 'false')
    directory = Path(os.environ['LYNCHGROWTH_REPORT_DIR'])
    with psycopg.connect(os.environ['LYNCH_PAPER_DSN'], autocommit=True) as db:
        result = close(db, directory, datetime.now(timezone.utc), approved)
    _review_after_commit(directory, result)


if __name__ == '__main__':
    main()
