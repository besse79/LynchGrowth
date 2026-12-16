"""Offline, non-authorizing panel backtest. One observation per asset/session.

Two distinct information sets are supported. The publication study measures
survivorship-biased historical sensitivity to SEC dates. The local study also
requires the actual data receipts to precede each decision. Both remain research.
"""
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from math import sqrt
from statistics import mean, stdev
from lynchgrowth import evaluate
from benchmark import Benchmark
from score_evidence import ScoreAudit
from lynch_strategy import score_category
from paper_portfolio import FEE_RATE, SLIPPAGE_RATE, INITIAL_CASH_EUR, money, size_long_position

ZERO = Decimal(0)
ONE = Decimal(1)


def _instant(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone required")
    return t.astimezone(timezone.utc)


def _positive(value):
    n = Decimal(str(value))
    if not n.is_finite() or n <= 0:
        raise ValueError("positive price or FX required")
    return n


def _evaluate(row, day, cutoff, local):
    if row["day"] != day.isoformat():
        raise ValueError("quote date differs from session")
    if row["currency"] not in ("EUR", "USD") or not row["accession"]:
        raise ValueError("unsupported currency or unidentified filing")
    if _instant(row["accepted_at"]).date() >= day:
        raise ValueError("SEC filing must precede the market date")
    if local and (max(_instant(row[key]) for key in
                      ("observed_at", "facts_observed_at", "membership_observed_at")) > cutoff
                  or row.get("membership_verified") is not True):
        return None
    ratio = evaluate(row["close"], row["eps"], row["eps_growth_pct"])
    if ratio["peg"] is None:
        return None
    metrics = dict(row["metrics"], eps_growth_pct=row["eps_growth_pct"], peg=ratio["peg"])
    policy = score_category(row["category"].lower(), metrics)
    return dict(identity=(row["symbol"], row["cik"], row["mic"], row["currency"]),
                accession=row["accession"], peg=ratio["peg"], score=policy["score"],
                valid=policy["simulation_candidate"], policy=policy, row=row)


def _mark(observation, day, cutoff, local):
    row = observation["row"]
    if row.get("actions_reconciled") is not True:
        raise ValueError("unreconciled corporate actions on holding or fill")
    if row["currency"] == "EUR":
        rate = ONE
    else:
        fx = row["fx"]
        if (fx["provider"] != "ecb" or not 0 <= (day - date.fromisoformat(fx["day"])).days <= 4
                or (local and _instant(fx["observed_at"]) > cutoff)):
            raise ValueError("missing timely ECB conversion")
        rate = _positive(fx["eur_per_usd"])
    return _positive(row["close"]), rate


def backtest(sessions, *, local=True, fractional=False):
    """Process a strictly ordered panel including empty exchange sessions.

    Price gaps reset a crossing. Missing marks on open holdings abort valuation.
    Each session carries an exchange date, a decision timestamp and a list of
    rows. Corporate action handling must be reconciled upstream. This engine
    supports only event-free holding intervals and refuses unverified ones.
    """
    if type(local) is not bool or type(fractional) is not bool:
        raise ValueError("explicit policy booleans required")
    previous, positions, pending = {}, {}, {}
    balance = INITIAL_CASH_EUR
    peak = balance
    values, exposure, trades, closed = [], [], [], []
    fees = turnover = slippage = max_drawdown = ZERO
    counts = Counter()
    benchmark = Benchmark()
    all_scores, crossing_scores = ScoreAudit(), ScoreAudit()
    confirmed_scores = ScoreAudit()
    outcomes = Counter()
    audit_dates = []
    exchanges = set()
    best = None
    last_day = last_cutoff = first_day = None
    for i, session in enumerate(sessions):
        day = date.fromisoformat(session["day"])
        cutoff = _instant(session["cutoff"])
        if (day > cutoff.date() or (last_day and (last_day >= day or last_cutoff >= cutoff
                                                  or last_cutoff >= _instant(session["close_at"])))
                or _instant(session["close_at"]) > cutoff
                or _instant(session["close_at"]).date() != day):
            raise ValueError("sessions must be chronological decisions after the close")
        if not local:
            benchmark.add(day, session.get("benchmark"))
        audit_dates.append(day)
        last_day, last_cutoff = day, cutoff
        first_day = first_day or day
        current, seen, issuers = {}, set(), set()
        for row in session["rows"]:
            key = row["instrument_id"]
            if not key or key in seen or row["cik"] in issuers:
                raise ValueError("ambiguous instrument or issuer")
            exchanges.add(row["mic"])
            seen.add(key)
            issuers.add(row["cik"])
            if local and _instant(row["observed_at"]) < _instant(session["close_at"]):
                raise ValueError("quote precedes the close")
            if local:
                counts["unverified_membership"] += int(row.get("membership_verified") is not True)
                for label in ("observed_at", "facts_observed_at", "membership_observed_at"):
                    counts["late_" + label] += int(_instant(row[label]) > cutoff)
            observation = _evaluate(row, day, cutoff, local)
            if observation is None:
                counts["unavailable"] += 1
                continue
            current[key] = observation
            counts["peg"] += 1
            all_scores.add(row["category"].lower(), observation["policy"],
                           profitability=row.get("profitability"))
            counts["scored"] += int(observation["score"] is not None)
        if positions.keys() - current.keys():
            raise ValueError("missing holding observation")
        marks = {}
        for key in positions:
            if current[key]["identity"] != positions[key]["identity"]:
                raise ValueError("holding identity changed")
            marks[key] = _mark(current[key], day, cutoff, local)
        # Attribute each crossing exactly once, including right-censored
        # observations and missing next-session identities. No fill inference.
        for key, prior in previous.items():
            if not prior.get("crossing"):
                continue
            obs = current.get(key)
            if obs is None:
                outcomes["unavailable"] += 1
            elif obs["identity"] != prior["identity"]:
                outcomes["identity_changed"] += 1
            elif obs["accession"] != prior["accession"]:
                outcomes["filing_changed"] += 1
            elif obs["peg"] > 1:
                outcomes["rebound"] += 1
            else:
                outcomes["maintained"] += 1
                confirmed_scores.add(obs["row"]["category"].lower(), obs["policy"],
                                     profitability=obs["row"].get("profitability"))
        candidates = []
        for key, obs in current.items():
            prior = previous.get(key)
            if not prior or any(obs[k] != prior[k] for k in ("identity", "accession")):
                continue
            if prior.get("crossing") and obs["peg"] <= 1:
                counts["confirmed_peg"] += 1
            if prior["peg"] > 1 >= obs["peg"]:
                obs["crossing"] = True
                counts["crossings"] += 1
                crossing_scores.add(obs["row"]["category"].lower(), obs["policy"],
                                    profitability=obs["row"].get("profitability"))
                if obs["score"] is not None:
                    counts["scored_crossings"] += 1
                    best = max(best or 0, obs["score"])
                if obs["valid"] and key not in positions:
                    candidates.append(key)
                    counts["qualified_crossings"] += 1
        for key, side in sorted(pending.items(), key=lambda p: p[1] == "BUY"):
            obs = current.get(key)
            if side == "BUY":
                if (not obs or not obs["valid"] or obs["peg"] > 1
                        or any(obs[k] != previous[key][k] for k in ("identity", "accession"))):
                    continue
                price, fx = _mark(obs, day, cutoff, local)
                equity = balance + sum(p["qty"] * marks[j][0] * marks[j][1]
                                       for j, p in positions.items())
                stop = price * Decimal("0.90")
                qty = size_long_position(cash_eur=balance, equity_eur=equity, price=price,
                                         eur_per_unit=fx, stop_price=stop,
                                         open_positions=len(positions), fractional=fractional)
                if not qty:
                    continue
                marks[key] = price, fx
                fill = price * (ONE + SLIPPAGE_RATE)
            else:
                price, fx = marks[key]
                qty = positions[key]["qty"]
                fill = price * (ONE - SLIPPAGE_RATE)
            amount = money(fill * qty * fx)
            fee = money(fill * qty * fx * FEE_RATE)
            if fee <= ZERO:
                raise ValueError("below ledger precision")
            fees += fee
            turnover += amount
            # Compare two ledger-rounded notionals on the same quantity and FX.
            slippage += abs(amount - money(price * qty * fx))
            if side == "BUY":
                balance -= amount + fee
                if balance < ZERO:
                    raise ValueError("cash overrun")
                positions[key] = dict(qty=qty, stop=stop, paid=amount + fee,
                                      identity=obs["identity"], opened=i)
            else:
                balance += amount - fee
                old = positions.pop(key)
                closed.append((amount - fee - old["paid"], i - old["opened"]))
            trades.append(dict(session=str(day), instrument_id=key, side=side,
                               quantity=str(qty), fee_eur=str(fee), amount_eur=str(amount)))
        pending = {}
        for key, position in positions.items():
            if marks[key][0] <= position["stop"] or current[key]["peg"] > 1:
                pending[key] = "SELL"
        if len(candidates) == 1:
            pending[candidates[0]] = "BUY"
        elif candidates:
            counts["ambiguous_entries"] += len(candidates)
        previous = current
        invested = sum((p["qty"] * marks[j][0] * marks[j][1] for j, p in positions.items()), ZERO)
        value = money(balance + invested)
        peak = max(peak, value)
        max_drawdown = max(max_drawdown, ONE - value / peak)
        exposure.append(float(invested / value))
        values.append(value)
    if not values:
        raise ValueError("empty session panel")
    if benchmark.count or exchanges:
        from market_calendar import expected_sessions
        if benchmark.count and expected_sessions("XNYS", first_day, last_day, as_of=last_cutoff) != audit_dates:
            raise ValueError("benchmark must cover every US exchange session")
        for mic in exchanges:
            if expected_sessions(mic, first_day, last_day, as_of=last_cutoff) != audit_dates:
                raise ValueError("incomplete or incompatible exchange session panel")
    if not counts["peg"]:
        return dict(status="NO_OBSERVATIONS", certified=False, paper_eligible=False,
                    information_set="LOCAL" if local else "PUBLICATION_SENSITIVITY",
                    fractional=fractional, sessions=len(values), first=str(first_day),
                    last=str(last_day), counts=dict(counts), trades=[], net_return=None)
    outcomes["right_censored"] = sum(bool(obs.get("crossing")) for obs in previous.values())
    if sum(outcomes.values()) != counts["crossings"] or outcomes["maintained"] != counts["confirmed_peg"]:
        raise ValueError("unreconciled crossing outcomes")
    returns = [float(b / a - ONE) for a, b in zip(values, values[1:])]
    volatility = stdev(returns) if len(returns) >= 2 else None
    downside = sqrt(mean(min(r, 0) ** 2 for r in returns)) if returns else None
    wins = [p for p, _ in closed if p > 0]
    losses = [-p for p, _ in closed if p < 0]
    elapsed = (last_day - first_day).days
    net_return = float(values[-1] / INITIAL_CASH_EUR - ONE)
    return dict(status="EXPLORATORY",
                benchmark=benchmark.summary(len(values), net_return),
                next_session=dict(outcomes=outcomes, maintained_scores=confirmed_scores.summary()),
                all_scores=all_scores.summary(), crossing_scores=crossing_scores.summary(),
                information_set="LOCAL" if local else "PUBLICATION_SENSITIVITY",
                certified=False, paper_eligible=False, fractional=fractional,
                sessions=len(values), first=str(first_day), last=str(last_day),
                counts=dict(counts), max_crossing_score=best, trades=trades,
                positions=len(positions), pending=len(pending), equity_eur=str(values[-1]),
                fees_eur=str(fees), slippage_eur=str(slippage),
                turnover=float(turnover / mean(values)), exposure=mean(exposure),
                net_return=net_return,
                gross_return=float((values[-1] + fees + slippage) / INITIAL_CASH_EUR - ONE),
                annualized_return=float(values[-1] / INITIAL_CASH_EUR) ** (365 / elapsed) - 1
                if elapsed >= 365 else None, max_drawdown=float(max_drawdown),
                sharpe=mean(returns)*sqrt(252)/volatility if volatility else None,
                sortino=mean(returns)*sqrt(252)/downside if downside else None,
                profit_factor=float(sum(wins)/sum(losses)) if losses else None,
                win_rate=len(wins)/len(closed) if closed else None,
                mean_holding_sessions=mean(t for _, t in closed) if closed else None)


def run_file(path, digest, *, local=True, fractional=False):
    """Stream dated JSON Lines and publish results only for the expected input."""
    import hashlib
    import json
    sha = hashlib.sha256()

    def rows():
        with open(path, "rb") as stream:
            for line in stream:
                sha.update(line)
                yield json.loads(line)

    result = backtest(rows(), local=local, fractional=fractional)
    if sha.hexdigest() != digest:
        raise ValueError("input digest mismatch")
    return dict(result, panel_sha256=digest)


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel")
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--publication-sensitivity", action="store_true")
    parser.add_argument("--fractional", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_file(args.panel, args.sha256, local=not args.publication_sensitivity,
                              fractional=args.fractional), allow_nan=False, sort_keys=True))
