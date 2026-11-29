# LynchGrowth

A local, research-only PEG screen. Results use uncertified, user-supplied data and are not investment advice or eligible for paper or real orders. No data is stored, no database is accessed, and there are no order endpoints.

## Run

Requires Python 3. Run `python3 server.py` and open http://127.0.0.1:8000. Paste an SEC Company Facts JSON document, enter a positive price, select USD or EUR, and set an evaluation date. SEC Company Facts are available free from `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` (ten-digit CIK). Obtain the JSON separately according to the SEC's access policy; the application makes no external requests. Use a price in the same currency and appropriate for the evaluation date. No FX conversion is performed.

The API accepts `POST /api/screen` with JSON fields `price` (number), `currency` (`USD` or `EUR`), `as_of` (ISO date), and `companyfacts` (SEC JSON object). It returns the selected annual EPS facts, PEG, score and eligibility status. Errors return HTTP 400 with an `error` field. The service binds only to localhost.

## Method and limitations

The adapter selects `us-gaap` diluted EPS in the matching currency per share, from approximately annual 10-K or 10-K/A facts filed by the cutoff. For each period it uses the latest filing available by that date and rejects conflicting values on the same filing date. Four consecutive positive annual EPS values are required; growth is the three-year EPS compound annual growth rate in percent. PEG is price divided by latest EPS divided by that growth percentage. The screen passes when PEG is at most 1. The illustrative score is `max(0, min(100, round(100 * (1 - PEG / 2))))`; it is absent when PEG cannot be calculated.

SEC facts may be incomplete, inconsistent, restated, or affected by accounting changes and stock splits. The screen does not verify the supplied price, its date, currency, split adjustments, or the issuer identity. Annual filing dates do not establish when a price was available. Nonpositive growth is ineligible. There is no certification or trading authorization.

Run the local regression suite with `python3 -m unittest discover -v`.
