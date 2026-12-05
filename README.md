# Bike Share Platform — live dashboard MVP

**CitiScope** is the team's local operations dashboard: plain HTML/CSS/JavaScript,
a Python backend, and PostgreSQL 15. Yasser owns platform integration and the
interface; Yassine owns the data model and analytical interpretation.

## Start everything with one command

Requires Docker Desktop with Linux containers. No local Python or Node installation
is needed for normal dashboard use.

First-time preparation, from the cloned repository:

```bash
cp .env.example .env
```

Only copy if .env does not exist. Set DB_PASSWORD and supply the organizer's team
GCS JSON key. The default key path is secrets/gcs-key.json; alternatively set
GOOGLE_APPLICATION_CREDENTIALS in .env to its existing local path.
Keep existing database credentials when reusing an initialized pgdata volume.

```bash
docker compose up -d --build
```

Open **http://localhost:8000**. Both db and app stay running. The app initializes
the database, starts live collection/refresh, and prepares the configured history
and weather in the background. Cold initialization can take several minutes:
April's ZIP is about 165 MB and its first CSV part contains 965,093 rows.
The dashboard serves immediately and shows progress/errors instead of waiting
for the entire history load.

Stop with `docker compose stop`; restart with `docker compose up -d`.
Keep the pgdata volume and data/ directory to retain your work.

## What happens automatically

| Work | Behaviour |
|---|---|
| Schema setup | Apply sql/create_tables.sql and sql/transformations.sql |
| Live collector | Fetch GBFS feeds at their own source TTL / configured minimum |
| Live database worker | Load new files and transform live records about every 60 seconds |
| History bootstrap | Download configured month if missing; load first BOOTSTRAP_PARTS CSV parts |
| Weather bootstrap | Fetch matching historical weather and a recent forecast |
| Forecast refresh | Refresh approximately hourly |
| Browser updates | Pipeline status every 5 seconds; visible mission data every 15 seconds |

Live collection and refresh run independently of the batch worker, so a large CSV
load does not pause live updates. One batch job runs at a time.
Restarting skips completed source files and resumes pending transformations.

Defaults: BOOTSTRAP_MONTH=202604 and BOOTSTRAP_PARTS=1. The dashboard clearly labels
this as one of April's four CSV parts, not a complete month. Use **Load remaining
month** deliberately when you want the full local archive processed.

The actual authenticated bucket is **dbtaquila-bikeshare-history** (hyphens).
The underscore spelling returned 404 during verification.

## Use and test the dashboard together

1. Wait for **Pipeline activity → Ready**. If a step fails, inspect its log and use
   Retry initialization after resolving the source/configuration issue.
2. Open Live station board. Search by station name/code and filter EMPTY/FULL/etc.
3. Leave the page open: collected time, station report time, states and observed
   durations update without reloading the page.
4. Pause live collection, then start it again. Original data and database rows remain.
5. Explore each mission's KPIs and read its scope/method note.
6. Use Replay sample. Historical accepted/quarantine counts stay stable; new live
   observations can legitimately increase.
7. Open How it works to explain the frontend/backend connection to the jury.

Refresh now loads the most recently archived live files. It does not bypass the
source's polling interval. Refresh weather retrieves a new forecast.
Do not also run a manual collector/watch loop while the dashboard owns them.

Both the website and its API are published only on your machine's loopback address.
The team key is mounted read-only in app at /run/secrets/gcs_key and is never sent
to the browser or copied into the image.

## How the frontend connects to the backend

```text
Browser: web/index.html + style.css + app.js
    |
    | fetch GET /api/live (JSON)
    v
Python: dashboard.py + src/web/queries.py
    |
    | parameterized, read-only SELECT
    v
PostgreSQL: gold.mart_live_board
    |
    v
JSON response -> JavaScript renders the table and KPIs
```

The same Python server serves HTML, CSS, JavaScript and /api/* on port 8000.
There is no separate frontend service or build system.

- GET /api/status: worker state, initialization steps and bounded activity log.
- GET /api/overview: KPIs, coverage and source freshness.
- GET /api/live: searchable/paged station board.
- GET /api/demand: weekday/hour demand, routes and rain comparisons.
- GET /api/loss: observed empty intervals and heuristic unmet-demand estimates.
- GET /api/usage: loaded monthly totals and rider/bike mix.
- POST /api/actions: fixed pipeline actions, protected by a same-origin action token.

Mission queries read Gold. Monitoring also reads file ledgers and quality counts.
Results have short server caches (10–90 seconds; route ranking up to 120 seconds).
Completed pipeline stages invalidate the relevant cache.
HTTP/app availability, collection freshness and station report freshness are separate
signals; an updating webpage can still correctly show STALE source records.

## Data flow and tables

```text
GBFS --------> data/raw/gbfs/ ----+
GCS ZIPs ----> data/raw/trips/ ---+--> Bronze --> Silver + quarantine --> Gold
Open-Meteo --> data/raw/weather/ -+
```

Original HTTP bodies/ZIPs stay on disk. Bronze JSONB is a parsed copy; it does not
replace the byte-for-byte archive. CSVs stream from compressed ZIPs in batches
without extracting large files onto disk.

| Table | Meaning of one row / key |
|---|---|
| bronze.loaded_files | One successfully committed source file or ZIP/CSV part |
| bronze.gbfs_snapshots_raw | One collected response, identified by source_file |
| bronze.trips_raw | One CSV row: source_file + source_row |
| bronze.weather_raw | One collected weather response |
| silver.stations | One station_code; GBFS short_name bridges live UUIDs to trip IDs |
| silver.station_status | One station at one fetched_at_utc; report time is separate |
| silver.trips | One accepted ride_id |
| silver.weather_hourly | One UTC hour + archive/forecast product |
| silver.quarantine_* | Rejected records with a stable source identity and reason |

A CSV part commits with its ledger record, or rolls back entirely. Silver
checkpoints commit with accepted/quarantined records. Exact replay does not append
duplicates. Status waits for station information before marking snapshots processed.

## Which missions are implemented?

| Mission | Result and honest scope |
|---|---|
| 1. Live board | Working live view with EMPTY/FULL/OK plus OFFLINE/STALE/UNKNOWN/UNAVAILABLE |
| 2. Demand/routes/rain | Working queries on loaded history; default dataset is a sample |
| 3. Lost trips | Heuristic estimate over usable observed intervals, not measured lost rides |
| 4. Usage over time | Loaded totals/shares; one partial month cannot establish monthly evolution |

Observed duration ends at the last observation, not an assumed continuous outage
since the source's report time. Gaps over 3 minutes break continuity; source reports
older than 5 minutes are stale. Missing demand remains NULL, not an invented zero.
April demand applied to December has a seasonal mismatch.

Demand includes zero-departure dates represented in the loaded network sample;
station operating exposure is approximated. Rain comparisons are associations
using one NYC weather coordinate. Trips shorter than 60 seconds or longer than
24 hours are quarantined under an analytical inclusion policy. Ambiguous/nonexistent
NYC local timestamps are quarantined instead of guessed.

Verified real sample: 965,093 raw trips -> 964,143 accepted + 950 quarantined
(939 missing station IDs, 11 duration-policy exclusions). Accepted rides span
April 1–15; about 96.8% of departures match currently active live stations.
Historical-only station identifiers are retained. Live/forecast counts keep changing.

## Platform health and Docker Hub delivery

Open **Platform health** in the dashboard. It separates HTTP availability,
database readiness, a running collector, and fresh data. Alerts appear in the
page; no external notification service or Prometheus/Grafana server is bundled.

| Endpoint / signal | Meaning |
|---|---|
| `/api/health` | HTTP process responds; this alone does not prove the database works |
| `/api/ready` | Uncached database/schema check; HTTP 503 when not ready; Compose health check |
| `/api/monitoring` | Freshness, worker counters, quality counts and evaluated alerts |
| `/metrics` | Prometheus-compatible text for a future external scraper |
| Live freshness | Warn about delayed collection/model observations after 180 seconds |
| Loading lag | Warn when the latest archived file leads the live model by over 120 seconds |
| Forecast freshness | Warn after two hours without a processed forecast |
| Quarantine share | Review above 1%; includes analytical exclusions, not only corrupt data |

Database monitoring is cached for 10 seconds. Worker counters reset when the app
restarts. App Docker logs rotate at 10 MB per file, with three files retained.
Try pausing/starting collection and watch its intentional paused state. Automated
tests cover stale data and unavailable databases without interrupting your real DB.

**One workflow, `.github/workflows/ci.yml` (CI/CD):** pushes to main and pull requests run Python tests against a fresh
PostgreSQL 15 service, check JavaScript syntax and Compose configuration, build the
image, and check that local data/credentials are absent. The test report is kept
as a GitHub Actions artifact for seven days. CI uses fixtures, not the team GCS key.

**Docker Hub release setup (once):**

1. Create the Docker Hub repository `iamyasser/bike-share-platform` if needed.
2. Create a Docker Hub access token with write permission. Store it directly in
   GitHub repository **Settings → Secrets and variables → Actions → New repository
   secret**, named `DOCKERHUB_TOKEN`. Keep the token out of files and chat.
3. Push the code to main. CI automatically publishes after all checks pass.
   Pull requests test/build without publishing. There is no manual workflow trigger.

Automatic releases run the checks, then tag and push that exact built
image with two tags in `iamyasser/bike-share-platform`:

| Tag | Purpose |
|---|---|
| `app` | Combined HTML frontend, Python API and pipeline workers; used by Compose |
| `latest` | Alias for the most recently published release |

Both tags reference the same image and share its layers. Earlier `sha-...` tags
are historical releases; CI no longer creates them. The image revision label
still records the source commit, but a separate version tag is no longer retained.
PostgreSQL uses the official `postgres:15` image. The frontend and backend share
one process, so there are no separate frontend/backend images.

To use the published image after the first-time .env/key setup:

```bash
docker compose pull app
docker compose up -d --no-build
```

On another PC, clone this repository, copy `.env.example` to `.env`, set a database
password, and put the authorized team key at `secrets/gcs-key.json` before running
those commands. Docker Desktop must use Linux containers. A public Docker Hub
image is downloadable software, not a hosted website: each PC starts its own
database and dashboard at `http://localhost:8000`. Raw history and database data
are not included in the image; initialization downloads/loads them on first start.
Other PCs cannot reach your running dashboard through this Docker Hub URL.

For local code changes use `docker compose up -d --build`. CI does not rebuild
after validation. This is continuous delivery to Docker Hub; no remote deployment is
configured. The workflow must run on GitHub before claiming CI or publication
succeeded there. Local startup remains `docker compose up -d --build`.

## Six-minute presentation and demo

1. **Problem / missions (30 seconds):** explain station availability, demand and
   weather, potential lost trips, and usage. Overview shows their results and scope.
2. **Architecture — Yasser (one minute):** browser fetches JSON from the Python
   server; it queries Gold views in PostgreSQL. Separate background workers collect
   live files and load/transform data. Two containers, persistent DB volume,
   read-only team-key mount, one Compose startup command.
3. **Data — Yassine (one minute):** three sources, Bronze/Silver/Gold, station-code
   mapping, NYC timezone, quarantine and replay protection. Show the sample counts.
4. **Missions — together (two minutes):** demonstrate Live board, Demand & weather,
   Loss estimate, and Usage. Explain the partial April dataset, heuristic loss
   estimate, and why one partial month does not establish a trend.
5. **Operations — Yasser (one minute):** show Platform health, live freshness and
   loading lag; pause/start collection. Explain health versus readiness. Show CI
   results and Docker Hub image only after those remote runs have actually passed.
6. **Limits / next steps (30 seconds):** complete history, validate analytical
   assumptions, add external alerting and remote deployment if required.

Read this walkthrough, then use **How it works** to follow one browser request
through Python to a Gold view. You do not need to defend every transformation line;
you should explain startup, persistence, worker execution, API flow and failures.

## Implementation files

- docker-compose.yml: only db + app; persistence, health checks, key mount and ports.
- Dockerfile: packages code and starts dashboard.py.
- dashboard.py: HTTP routes, static files, JSON serialization and action validation.
- src/web/runtime.py: automatic startup, separate live worker and batch job queue.
- src/web/queries.py: fixed dashboard queries and cache.
- src/web/monitoring.py: database probes, freshness rules and metrics.
- .github/workflows/ci.yml: automatic checks → build → publish to Docker Hub on main.
- web/app.js: fetch JSON, render the current mission, poll automatically.
- collect_live.py: original live HTTP responses and provenance.
- src/bronze/loader.py: transaction-safe loading of completed files.
- src/silver/: validation, station mapping, typing and quarantine.
- sql/create_tables.sql and sql/transformations.sql: table/view contracts.

## Optional developer commands

Normal operation needs only Compose. For editing/testing with host Python:

```bash
python -m venv .venv
source .venv/Scripts/activate
python -m pip install -r requirements.txt
python -m pytest -q
RUN_DB_TESTS=1 python -m pytest -q
```

Linux/macOS: use source .venv/bin/activate. In PowerShell, use
.\.venv\Scripts\python.exe and set $env:RUN_DB_TESTS='1' before pytest.

Database tests create/remove their own temporary databases on the same server.
Fixtures never enter the project database. Tests cover source replay, quarantine,
DST, zero-demand dates/hours, rollback, automatic initialization from an empty
database, and the HTTP API/controls.

CLI tools remain available for debugging; avoid running a second live worker:

```bash
docker compose logs -f app
docker compose run --rm app python main.py live-board
docker compose run --rm app python main.py init-db
```

All of data/, .env, .venv/, secrets/, gcs-key.json and logs stay out of Git.
Changing .env alone does not update credentials in an initialized PostgreSQL database.
