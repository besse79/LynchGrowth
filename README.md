# LynchGrowth

LynchGrowth runs a read-only daily PEG/research scan. The default scheduled path
discovers current identities from MarketDataHub (MKD) and joins them to SEC's
free `company_tickers.json` mapping. An instrument is auto-confirmed only when
its active MKD Yahoo symbol and issuer name exactly match one unambiguous SEC
mapping. Name or ticker mismatches, unsupported currencies/assets, stale
identities and ambiguous mappings remain excluded with explicit reasons.
Existing `LYNCHGROWTH_UNIVERSE` entries are optional operator-confirmed
supplements, and are rechecked against the current MKD UUID, symbol, MIC, dates
and currency every run. No manual daily universe editing is needed.

Market observations remain `staged_unverified`; the report preserves source,
revision, dates, currency, calendar and provenance warnings. This discovery path
does not certify prices, infer unsupported identities, generate BUY signals,
create a ledger, or authorize live trading. The existing PAPER orchestrator
only consumes a future explicit strategy signal with a later fill and continues
to default to disabled/dry-run settings.

## SEC contact

SEC requests require `SEC_USER_AGENT` with the authorized application contact.
The systemd release template loads the protected optional
`~/.config/lynchgrowth/sec.env`; keep that file mode 0600 and out of Git. The
service fails closed before SEC access if the value is missing or malformed.
Check only its configured path with `systemctl --user show ...
-p EnvironmentFiles`; never print environment values. The UI status endpoint
`/api/paper/status` reports whether a valid contact is configured.

## Run and interface

Run `python3 server.py` and open `http://127.0.0.1:8000`. The home page is a
read-only daily research dashboard: it displays the latest persisted ranking,
exclusions, data warning, runtime blockers, and portfolio status. Refreshing the
dashboard sends GET requests only. It never starts a scan, creates a ledger, or
submits an order. If no `latest.json` exists, the page says that the report is
unavailable instead of showing invented values.

For the Trading Factory endpoint, install the release-scoped
`deploy/systemd/lynchgrowth-web@.service` template and enable exactly the chosen
release instance, for example `lynchgrowth-web@<release-sha>.service`. It binds
to loopback port 3014 for WSL localhost forwarding. The unit reads the SEC
contact file optionally, keeps system/home protections enabled, and can write
only the SEC cache and research state directories. It exposes research routes
only; no PAPER enable flag, order route, or account creation is configured by
the web service. Automatic daily MKD/SEC scanning uses the paginated exact-match
discovery below and does not require a hand-maintained ticker list.

The optional “Analyse ponctuelle complémentaire” panel remains available for a
single descriptive screen. A user may provide local SEC Company Facts JSON, or
request a free SEC lookup with a ticker/CIK and an explicit MKD UUID. Automatic
SEC lookup requires the operator's real `SEC_USER_AGENT`; the server fails
closed if it is missing. The ticker/CIK and MKD UUID are not automatically
assumed to identify the same company. The form only returns descriptive
research and has no trading or ledger endpoint.

## Actualisation quotidienne de recherche

`python3 -m daily_pipeline` lit en pagination le référentiel d’identités actif
MKD puis le ticker-map gratuit SEC avec le contact approuvé. La jointure
automatique exige symbole Yahoo exact, nom d’émetteur normalisé identique et CIK
non ambigu; l’UUID/MIC/devise/dates proviennent de l’identité MKD courante. Une
liste `~/.config/lynchgrowth/universe.json` configurée explicitement est seulement
un supplément de mappings opérateur confirmés, et son identité est revalidée
chaque cycle. Sans SEC_USER_AGENT valide, aucune requête n'est envoyée. Seuls
les titres en EUR/USD sont admissibles au scan.

Chaque rejet de l’univers découverte est conservé avec son motif (ticker SEC
absent, nom divergent, ambiguïté, devise/type non pris en charge ou identité
inactive). Les identités sans correspondance ne sont pas envoyées au collecteur
fondamental. Les rapports horodatés et `latest.json` sont enregistrés dans
`~/.local/state/lynchgrowth/daily-research`. Le rapport montre le PEG descriptif,
le profil point-in-time, le classement de recherche et les rejets de la politique
catégorielle (y compris les champs manquants). Le profil expose séparément le nombre
d'années EPS consécutives positives; cette mesure ne remplace pas l'entrée stratégique
`stable_eps_years`. Le rendement du dividende n'est calculé que si le fait annuel par
action provient du même dépôt et de la même période que le profil EPS/revenus. Un
classement n'est pas un signal d'entrée. Le job persiste aussi le résultat de
l'orchestration PAPER; celle-ci
reste sans effet si le scanner n'émet pas de `paper_signal` explicite confirmé.
Elle ne crée ni compte ni schéma, vérifie les preuves et limites du ledger existant,
et utilise sa clé idempotente. Toute écriture requiert en plus
`LYNCH_PAPER_AUTOMATION_ENABLED=true`; `LYNCH_PAPER_DRY_RUN=true` interdit les
écritures. Après installation d’une release, exécutez
`scripts/install_daily_research.sh <release-sha>` pour copier les fichiers SEC,
ledger et univers confirmé existants en mode `0600`, installer les unités systemd et activer le timer
quotidien. Le script sauvegarde les configurations antérieures et les restaure si
le redémarrage ou l’activation du timer échoue. Il garde explicitement l’exécution
PAPER désactivée et le mode dry-run tant qu’aucun signal confirmé ni aucune recette
de passage à PAPER ne sont validés. La politique de référence est
`evidence/paper-data-policy-2026-12-08.md` dans Trading Factory.

Le scan exige le contrat MKD enrichi: identité courante explicite et, par barre,
fournisseur, révision, publication, première disponibilité, ingestion et qualité.
Il dérive les séances avec `exchange-calendars` selon le MIC et exclut une série
incomplète, une identité divergente, une révision dupliquée ou tout temps futur.
Le contrat actuellement servi peut ne pas contenir ces champs; dans ce cas la
ligne reste rejetée avec son motif et aucune donnée n'est déduite.

The point-in-time screen accepts `POST /api/screen` with JSON fields `price`
(number), `currency` (`USD` or `EUR`), `as_of` (ISO date), and `companyfacts`
(SEC JSON object). If a ticker or CIK is supplied instead, the service fetches
the public SEC ticker mapping and Company Facts only after validating the SEC
contact; an explicit `mkd_instrument_id` is required. SEC facts are available
free from `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`.
The screen returns the PEG, growth profile, source dates, and eligibility
reasons. It does not retrieve a price or perform FX conversion for a manually
provided price.

The API accepts `POST /api/screen` with JSON fields `price` (number), `currency` (`USD` or `EUR`), `as_of` (ISO date), and `companyfacts` (SEC JSON object). It returns the selected annual EPS facts, PEG, score and eligibility status. Errors return HTTP 400 with an `error` field. The service binds only to localhost.

## Method and limitations

The adapter selects `us-gaap` diluted EPS in the matching currency per share, from approximately annual 10-K or 10-K/A facts filed by the cutoff. For each period it uses the latest filing available by that date and rejects conflicting values on the same filing date. Four consecutive positive annual EPS values are required; growth is the three-year EPS compound annual growth rate in percent. PEG is price divided by latest EPS divided by that growth percentage. The screen passes when PEG is at most 1. The illustrative score is `max(0, min(100, round(100 * (1 - PEG / 2))))`; it is absent when PEG cannot be calculated.

SEC facts may be incomplete, inconsistent, restated, or affected by accounting changes and stock splits. The screen does not verify the supplied price, its date, currency, split adjustments, or the issuer identity. Annual filing dates do not establish when a price was available. Nonpositive growth is ineligible. There is no certification or trading authorization.

Run the local regression suite with `python3 -m unittest discover -v`.

## Prospective PAPER close

The daily scan produces research rows. The separate `forward_close.py` process
reads only a fresh completed report, requires the existing 500 EUR Lynch ledger
and refuses to process the same valuation date twice. An explicit PAPER switch,
dry run disabled and rule `PEG_CROSS_1_CATEGORY_70_STOP_10_V1` are all required
for simulated fills. No real execution route exists.

A candidate must cross from PEG above 1 to PEG at most 1 over consecutive sessions
with unchanged identity and SEC accession. The category threshold is 70 before
display rounding. Multiple simultaneous crossings do not select a winner. The
first subsequent session must reconfirm the entry with a valid quote and FX.
A 10% stop or PEG above 1 triggers a subsequent-session exit. Fractional sizes
round down to six decimals and include two-sided stop costs. The ledger supports
partial sales, while the automatic exit rule closes the entire position.

The ranking score measures PEG alone. The separate category score discloses
weighted contributions or named rejections. For fast growers the PEG contribution
is 60 × (1 − PEG), with at most 40 further points for growth and stability.
A PEG above 0.5 therefore cannot pass even with maximum other contributions.
Growth and yield use percentage points. Debt to equity uses a ratio. When no
complete debt total exists, a single disclosed component above half the equity
may rule out a stalwart. It never substitutes for the total or grants points.
Historical local availability, index membership and adjustment bases still
require independent verification.

The legacy integer ledger migration in `migrations/lg.up.sql` is for existing
integer installations only. Back up the ledger and configuration, test a restore
on a private PostgreSQL socket and validate balances before changing releases.
Skip migration on six-decimal installations. The reverse script refuses fractional
history or sub-cent balances. Retain the decimal schema and repair forward in
that case. Before deploying the recovery-enabled close, apply the additive
`migrations/close_state.sql` in a transaction on the LynchGrowth ledger.
The first close validates the previous state against the independent valuation
and positions. Each new close commits the complete state and its SHA-256 with
the ledger writes. A later invocation restores a missing or corrupted cache
only from a reconciled, committed state. A same-day retry never executes another
cycle. Conflicting valuation or legacy state requires manual reconciliation.
Roll back code with the additive table retained. Never drop populated history.
After any further close on an older release, reconcile the latest state before
returning to this version.

## Chronological research

Use `python3 -m chronological panel.jsonl --sha256 <expected-digest>` on a
prevalidated common exchange calendar. Include one JSON object per session,
even on sessions without valid assets. Each object carries an ISO date in
`day`, timezone-aware `close_at` and `cutoff`, and `rows`. See
`test_chronological.py` for the complete input contract. Each instrument must
be unique by UUID and issuer. Supply actual SEC acceptance, publication and
receipt evidence, exchange session closes, identity validity, as-of index
membership, prices and category metrics. Supply reviewed, event-free intervals
for holdings and dated ECB EUR-per-USD rates for dollar assets. The caller must
verify calendar completeness and data provenance before supplying the panel.

The default mode requires local receipts and verified membership at decision
time. No available observations produce a null return. Use
`--publication-sensitivity` only for an explicitly exploratory filing-date
study on a retrospective universe. The isolated engine starts with EUR 500,
uses whole shares by default and supports `--fractional`. It applies the
same score policy, 10% stop, position sizing, fees and slippage as PAPER.
It rejects missing marks, unreconciled corporate actions, identity changes
on holdings and invalid currencies. It cannot certify history or write to the
ledger. An index return is intentionally absent without an independently
qualified, FX-consistent benchmark series. Turnover is gross notional over
mean equity. Exposure is the mean invested fraction. Sharpe and Sortino use
252 sessions and a zero hurdle. Undefined ratios are reported as null.

The dashboard reads a separate study bundle from the existing report directory.
Save the JSON object as `backtest.json` with its bare SHA-256 in
`backtest.sha256`. Include the local whole-share study in `local` and the
publication sensitivity windows in `1m_integer`, `1m_fractional`, etc. for
1, 3, 6, 12 and optionally 24 months plus `full`. Each object is a result
of `chronological.backtest`. The read-only endpoint
`GET /api/research/backtest/latest` verifies the digest and consistency,
then returns only selected aggregate values. An absent, inconsistent or
unauthorized result cannot produce a performance display.

## Issuer alias review

Run `python3 -m issuer_proof evidence.json --sha256 <expected-digest>` offline.
The evidence object contains an identity cutoff in `as_of` and an array of
`rows`. See `test_issuer_proof.py` for the normalized input contract.
The upstream archive reader must validate the original SEC submission,
Nasdaq Trader directory and third-party constituent file hashes, then retain
their hashes and receipt times in the input. The reviewer checks identity
validity at each receipt, unambiguous ticker and CIK, common stock listing,
MIC, legal designators, and descriptive name. Multiple issuer listings,
class ambiguity and changed names remain excluded. A third-party constituent
row corroborates an alias but cannot establish historical index membership.

The optional quote and annual SEC profile measure retrospective sensitivity
only. A split review, unchanged identifier and SEC acceptance before the
price session are required. Receipt times are preserved separately. The
result has no scanner ranking, confirmation or execution contract. Never use
this file as a confirmed universe or as a daily report.

### Review observations at a later receipt cutoff

Use a private report directory on Linux. Keep the original scan, issuer proof
archive and MKD capture outside Git. Verify their expected SHA-256 digests
against the archive manifest before running the review.

```sh
python3 -m issuer_coverage --archive "$ARCHIVE" --archive-sha256 "$ARCHIVE_SHA" \
  --report "$SCAN" --report-sha256 "$SCAN_SHA" --collect --output-dir "$REPORT_DIR"
```

The archive must cover every name mismatch in that exact scan. Collection reads
MKD identities and staged observations sequentially. Run before the next US
close, since the archive must still match the latest completed session. Reuse
an existing capture offline by replacing `--collect` with
`--capture "$CAPTURE" --capture-sha256 "$CAPTURE_SHA"`. The calendar dependency
is required. A newer price day requires a fresh proof archive.

The review checks the identity at both cutoffs, excludes existing scan entries,
requires a complete recent session window and checks the SEC acceptance date
and actual local receipt time separately. The resulting observations describe
what can be computed by the review cutoff using the dated close. They do not
establish availability on the price day, historical membership or eligibility.
No previous scan is rewritten. No signals, ranking, orders or ledger writes
are produced.

The CLI atomically publishes a checksum and result in `issuer-coverage.json`
and rejects stale or conflicting updates. Configure the application to read
the same directory using `LYNCHGROWTH_REPORT_DIR`. The read-only route
`/api/research/issuer-coverage/latest` shows dates, coverage, exclusions and
display fields without embedded source documents. It reports an absent or
damaged snapshot as unavailable or invalid.

### Scheduled issuer review

The daily runner can launch a separate local review after a successful new
close. It waits until the PostgreSQL connection has closed. A duplicate
close, a failed close and a restored cache do not start a review. The worker
receives no database credentials or SEC contact. It uses local files only,
rejects Python socket and process creation and has limits of 12 CPU seconds,
384 MiB of address space and 20 seconds of elapsed time. Failure does not
cause another close.

Enable the review in the existing private report directory on Linux.

```sh
umask 077
mkdir -p -m 700 "$REPORT_DIR/issuer-inbox"
printf 'RESEARCH_ONLY\n' > "$REPORT_DIR/issuer-inbox/enabled"
```

The upstream source must provide a fresh issuer archive and a saved MKD
capture before the next scan. The job never downloads, retimestamps or
repairs the sources. Supply SHA-256 digests verified against the source
manifest. Staging stores immutable copies and records when both were received.

```sh
python3 -B -m issuer_job stage "$REPORT_DIR" \
  --archive "$ARCHIVE" --archive-sha256 "$ARCHIVE_SHA" \
  --capture "$CAPTURE" --capture-sha256 "$CAPTURE_SHA"
```

Use the same normalized evidence contract as the manual review. For the
automated path the archive cutoff may precede the scan. Every name mismatch
must still match the resulting daily scan exactly, including the CIK candidates
and identity validity range. The archive cutoff, capture, package receipt,
scan and close must occur in that order on the same UTC day. The listing,
constituent, SEC submission and latest version of the fundamentals must have
been checked that day. This conservative cadence prevents a previous cycle
from silently supplying inputs to a new review. The original filing may be
older. The close must be the latest completed exchange session, with observed
market history at the actual capture cutoff. The SEC ticker map must have a
verified receipt that day. Both ticker readers now preserve its digest and
receipt time in a separate file. Legacy cache entries without a matching
receipt have a null fetch time until a normal download occurs.

The existing read-only coverage endpoint includes the last automated attempt.
An absent package, late receipt, incomplete observation window or changed
source leaves the dated study intact. Successful replacement preserves the
previous study under its digest. Attempt receipts are also retained. Turning
off the review only requires removing the opt-in marker. Keep evidence,
receipts and all reports private. Never restart a close to regenerate a study.

### Interpreting scores and study results

The PEG-only rank and the category score answer different questions. EPS
growth is a three-interval compound rate over four consecutive fiscal years.
The profile stores a fraction. The scoring inputs and PEG denominator use
percentage points. Category boundaries are compared to the exact compounded
endpoints at 5%, 15% and 30%. A category score requires complete inputs and
all of its rules. Only the unrounded score can clear the unchanged threshold
of 70. There is no automatic conversion from a descriptive rank to a signal.

Operating margin, net margin, operating cash flow divided by positive net
income and return on average positive book equity are descriptive fields.
Each numerator, denominator and opening equity must match the selected filing,
period, currency and accession. Ambiguity leaves the affected ratio unavailable.
None of these additional fields changes the category weights.

`chronological.backtest` requires all exchange sessions in order. Separate
incompatible calendars before running a panel. A missing row on an included
session resets the crossing. A missing session invalidates the study.
Score distributions distinguish missing inputs, failed rules, computed scores
and scores clearing 70. One observation can have several failed rules. Mean
point shortfalls refer only to scored observations. Turnaround components
have interacting caps and no independent shortfall is reported for them.

Gross return uses the same quantities and fills at the unslipped price. Net
return deducts rounded execution slippage and fees exactly once. Annualized
Sharpe and Sortino use daily returns, zero hurdle and 252 sessions. Profit
factor and holding time refer to closed positions only. Undefined statistics
remain null. An empty local information set has no performance.

A publication-sensitivity session may supply a dated `benchmark` object.
See `test_score_evidence.py` for the normalized SPY contract. Use an unadjusted
Yahoo ETF close plus gross ex-date cash distributions without reinvestment.
Translate each cash flow at the previous available ECB USD per EUR rate
within five calendar days. Never combine adjusted closes and separate cash
credits. The benchmark is a comparison proxy with no transaction costs.
Its archived receipt dates are retained and cannot establish historical
availability. The optional 24-month subset is shown separately to avoid
confusing its selected instruments with the principal universe. Each
chronological segment starts with 500 EUR and no holdings or inherited
signals. No exploratory window or segment grants certification.

### Collect fresh evidence before an issuer review

After the daily Trading Factory SEC submissions and Yahoo archives are complete
and MKD has the previous market close, run the following once between 11:10 and
15:20 Europe/Paris. Allow time for several hundred serialized requests.

```sh
python3 -B -m issuer_producer --date "$(date -u +%F)" \
  --reports "$REPORT_DIR" --evidence "$TRADING_FACTORY_EVENT_ROOT" \
  --sec-env "$PRIVATE_SEC_ENV"
```

The event root contains one UTC date folder per collection. A private environment
file provides SEC_USER_AGENT. The process downloads Nasdaq and the independent
datasets/s-and-p-500-companies list separately, then the SEC ticker map and
company facts for corroborated, split-screened listings. SEC requests are
spaced by at least 600 ms. Redirects and cached local receipts are rejected.
Raw downloads and receipts remain private in a new issuer-inbox build folder.
The tool checks SEC submission identities and filing acceptance, archived
Yahoo event requests and responses, and reconciles the last close with MKD.
A missing split flag does not certify corporate action coverage. A repository
list does not establish historical membership.

Only STAGED_FOR_RESEARCH indicates a staged package. A failed build leaves
the prior manifest in place. Investigate upstream availability before retrying,
and never reuse a previous day's receipts. A same-day manifest permits a
refresh of yesterday's ticker cache during the scheduled scan. A failed refresh
retains the original receipt and the review rejects the stale mapping.
Only the scheduled review after a successful close may publish the results.
The producer cannot run the daily scan, alter the ranking or trade.

### Independent annual and next-session diagnostics

For a private normalized SEC archive, run
`python3 -B annual_diagnostics.py index.json --sha256 DIGEST --decision YYYY-MM-DD`
and direct stdout to a private file. The index binds CIKs to compressed
chunks and SHA-256 digests of the decompressed bytes. Each chunk must contain
the SEC receipts, submission timeline and normalized GAAP observations.
The decision date is exclusive for filing and acceptance. A later receipt
is marked separately. The output is publication sensitivity only.

The latest unamended annual report supports stand-alone profitability,
leverage and operating cash less PP&E purchases even when the EPS growth
series is incomplete. Unknown capex stays missing. A corrected or ambiguous
observation is excluded from the affected metric. These diagnostics do not
supply any score, fill or trade. Compare coverage by issuer and accession,
without pooling years or mixing denominators.

The chronological CLI reports `next_session.outcomes` for every PEG
crossing. The next session may be unavailable, use a different identity or
filing, rebound above one or maintain the ratio. A last-session signal is
right-censored. The maintained score distribution is evaluated on the next
session and does not imply qualification on the crossing date.
