"""Exploratory SPY buy-and-hold in EUR. Unadjusted closes plus ex-date cash."""
from datetime import date, datetime, timezone
from decimal import Decimal
from math import isfinite


class Benchmark:
    def __init__(self):
        self.count = 0
        self.identity = None
        self.initial = self.last = None
        self.dividends = Decimal(0)
        self.latest_receipt = None

    def add(self, day, row):
        if row is None:
            return
        identity = row["instrument_id"]
        fx_day = date.fromisoformat(row["fx_day"])
        if (not identity or self.identity not in (None, identity)
                or row["symbol"] != "SPY" or row["mic"] != "ARCX"
                or row["currency"] != "USD" or row["provider"] != "yahoo"
                or row["day"] != day.isoformat() or row["price_basis"] != "unadjusted"
                or row["split"] is not False or row["fx_source"] != "EXR.D.USD.EUR.SP00.A"
                or not 1 <= (day - fx_day).days <= 5):
            raise ValueError("invalid benchmark identity or basis")
        for key in ("observed_at", "fx_observed_at"):
            t = datetime.fromisoformat(row[key])
            if (t.utcoffset() is None or t > datetime.now(timezone.utc)
                    or t.date() < (day if key == "observed_at" else fx_day)):
                raise ValueError("invalid benchmark receipt")
            self.latest_receipt = max(t, self.latest_receipt or t)
        price, distribution, fx = [Decimal(str(row[k])) for k in ("close", "dividend", "usd_per_eur")]
        if (not all(x.is_finite() for x in (price, distribution, fx))
                or distribution < 0 or min(price, fx) <= 0):
            raise ValueError("invalid benchmark value")
        self.identity = identity
        self.last = price / fx
        if not self.count:
            self.initial = self.last
        else:
            self.dividends += distribution / fx
        self.count += 1

    def summary(self, sessions, net_return):
        if not self.count:
            return None
        if self.count != sessions:
            raise ValueError("incomplete benchmark")
        total = float((self.last + self.dividends) / self.initial - 1)
        if not isfinite(total):
            raise ValueError("nonfinite benchmark")
        return dict(symbol="SPY", currency="EUR", sessions=self.count,
                    basis="YAHOO_CLOSE_PLUS_EX_CASH_PREVIOUS_ECB",
                    latest_receipt=self.latest_receipt.isoformat(),
                    total_return=total, excess_return=net_return-total)
