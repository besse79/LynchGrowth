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
