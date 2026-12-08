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

## Run

## Run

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
catégorielle (y compris les champs manquants). Un classement n'autorise jamais un
ordre. La politique de référence est `evidence/paper-data-policy-2026-12-08.md`
dans Trading Factory. Les unités systemd dans `deploy/systemd/lynchgrowth-daily-research@.*` sont
des modèles à installer après déploiement contrôlé; elles ne sont ni copiées ni
activées par ce changement. Le mode demeure `RESEARCH_ONLY`, sans création de
compte ni écriture de transactions.

Le scan exige le contrat MKD enrichi: identité courante explicite et, par barre,
fournisseur, révision, publication, première disponibilité, ingestion et qualité.
Il dérive les séances avec `exchange-calendars` selon le MIC et exclut une série
incomplète, une identité divergente, une révision dupliquée ou tout temps futur.
Le contrat actuellement servi peut ne pas contenir ces champs; dans ce cas la
ligne reste rejetée avec son motif et aucune donnée n'est déduite.

Requires Python 3. Run `python3 server.py` and open http://127.0.0.1:8000. Paste an SEC Company Facts JSON document, enter a positive price, select USD or EUR, and set an evaluation date. SEC Company Facts are available free from `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` (ten-digit CIK). Obtain the JSON separately according to the SEC's access policy; the application makes no external requests. Use a price in the same currency and appropriate for the evaluation date. No FX conversion is performed.

The API accepts `POST /api/screen` with JSON fields `price` (number), `currency` (`USD` or `EUR`), `as_of` (ISO date), and `companyfacts` (SEC JSON object). It returns the selected annual EPS facts, PEG, score and eligibility status. Errors return HTTP 400 with an `error` field. The service binds only to localhost.

## Method and limitations

The adapter selects `us-gaap` diluted EPS in the matching currency per share, from approximately annual 10-K or 10-K/A facts filed by the cutoff. For each period it uses the latest filing available by that date and rejects conflicting values on the same filing date. Four consecutive positive annual EPS values are required; growth is the three-year EPS compound annual growth rate in percent. PEG is price divided by latest EPS divided by that growth percentage. The screen passes when PEG is at most 1. The illustrative score is `max(0, min(100, round(100 * (1 - PEG / 2))))`; it is absent when PEG cannot be calculated.

SEC facts may be incomplete, inconsistent, restated, or affected by accounting changes and stock splits. The screen does not verify the supplied price, its date, currency, split adjustments, or the issuer identity. Annual filing dates do not establish when a price was available. Nonpositive growth is ineligible. There is no certification or trading authorization.

Run the local regression suite with `python3 -m unittest discover -v`.
