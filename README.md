# LynchGrowth

A local, research-only PEG screen. SEC data collection is free and automatic only after
a real SEC contact is configured. The application remains research-only: market data and
issuer identity must be reviewed, no data is certified, and no PAPER or real order is enabled.

## Configure the SEC contact for systemd

The current LynchGrowth service has no SEC_USER_AGENT or EnvironmentFile configured.
Automatic SEC requests therefore fail closed with HTTP 503; no provider request is made.

After choosing your own contact, create ~/.config/lynchgrowth/sec.env and set
SEC_USER_AGENT to an application name plus your real contact email. The token
REPLACE_WITH_REAL_EMAIL is intentionally invalid and must not be used as-is.
Set file permissions to 0600 and keep it out of Git.

Install deploy/systemd/lynchgrowth-research.service.d/10-sec-contact.conf under
~/.config/systemd/user/lynchgrowth-research.service.d/, run
systemctl --user daemon-reload, then restart lynchgrowth-research.service.
Check only the file path with systemctl --user show lynchgrowth-research.service
-p EnvironmentFiles; never print environment values. The UI status endpoint
/api/paper/status reports whether the SEC contact is usable.

The drop-in reads the file optionally. Missing or malformed values keep the
service in RESEARCH_ONLY and return HTTP 503 before SEC or MKD access.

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
the web service. Run the independent daily research timer separately when its
SEC contact and explicitly confirmed universe are configured.

The optional “Analyse ponctuelle complémentaire” panel remains available for a
single descriptive screen. A user may provide local SEC Company Facts JSON, or
request a free SEC lookup with a ticker/CIK and an explicit MKD UUID. Automatic
SEC lookup requires the operator's real `SEC_USER_AGENT`; the server fails
closed if it is missing. The ticker/CIK and MKD UUID are not automatically
assumed to identify the same company. The form only returns descriptive
research and has no trading or ledger endpoint.

## Actualisation quotidienne de recherche

`python3 -m daily_pipeline` lit un univers externe configuré à
`~/.config/lynchgrowth/universe.json`, récupère la correspondance ticker/CIK depuis
le référentiel public SEC puis Company Facts et les observations MKD en lecture
seule. Chaque UUID MKD doit être fourni et confirmé explicitement avec
`identity_confirmed: true`; aucun identifiant MKD n'est deviné. Seules les devises
EUR/USD sont acceptées. Sans SEC_USER_AGENT valide, aucune requête n'est envoyée.

Chaque entrée d'univers doit aussi préciser symbole, MIC, dates de validité,
devise et l'UUID confirmé; les tickers ambiguës sont exclus. Les rapports horodatés et `latest.json` sont enregistrés dans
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
écritures. Les unités systemd dans `deploy/systemd/lynchgrowth-daily-research@.*`
sont des modèles à installer après déploiement contrôlé; elles ne sont ni copiées ni
activées par ce changement. Une configuration optionnelle
`~/.config/lynchgrowth/paper.env` peut fournir le DSN et ces deux commutateurs,
mais l'automatisation reste inactive par défaut. La politique de référence est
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
