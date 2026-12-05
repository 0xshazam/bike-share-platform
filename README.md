# Bike Share Platform — terminal MVP

A two-person Citi Bike data platform using Python, PostgreSQL 15 and SQL.
Yassine's data model is integrated with Yasser's existing infrastructure and live archive.
There are still only **two Docker services: db and app**. No dashboard framework.

Verified locally on December 5, 2026:
- Authenticated GCS download, real GBFS snapshots and real Open-Meteo responses.
- One April CSV part: 965,093 raw trips -> 964,143 accepted + 950 quarantined.
- Quarantine: 939 missing station IDs; 11 outside the duration inclusion policy.
- 24,020 live observations and 864 UTC-hour/product weather rows at verification.
- All six Gold marts returned results; Docker build/setup/query succeeded.
- 11 tests passed, including the temporary-database integration test.
- Exact source replay left trip, quarantine, live and weather counts unchanged.

The accepted trip sample spans April 1–15. About 96.8% of its departures match
stations active in the current live feed; historical-only station IDs are retained.
These are sample measurements, not coverage claims for the whole bucket.

## Read this first: what we built

```text
GBFS live API ---- collect_live.py --------> data/raw/gbfs/
GCS trip ZIPs ---- gcs_downloader.py ------> data/raw/trips/
Open-Meteo ------ weather_fetcher.py ------> data/raw/weather/
                                               |
                                       Bronze loader
                                               v
                                       bronze.* source records
                                               |
                                       Silver transformation
                                               v
                                silver.* typed rows + quarantine
                                               |
                                         SQL views
                                               v
                                     gold.mart_* answers
```

These are schemas in ONE PostgreSQL database, not separate database servers.
Original responses/ZIPs stay on disk. Bronze JSONB is a parsed copy, not the
byte-for-byte original. Trips are streamed from the ZIP in batches, without
extracting large CSVs onto disk.

## What changed from the starter

- sql/create_tables.sql now defines Yassine's Bronze and Silver tables.
- sql/transformations.sql now defines his Gold dimensions, facts and six marts.
- src/ contains the implemented download, loading and transformation code.
- All database work reuses root db.py and the existing Psycopg 3 driver.
- Existing collect_live.py remains the only live collector.
- A loaded-files ledger and transformation checkpoints make exact replay safe.
- Duplicate-safe quarantine, UTC weather keys, explicit DST handling and
  stale/offline/gap handling were added during integration.

Your local .env, PostgreSQL volume and original data are preserved.

## Setup on either teammate's machine

Git Bash, from the repository root. Start Docker Desktop first.

```bash
cp .env.example .env
```

Only copy if .env does not exist. Set DB_PASSWORD. Put the team GCS JSON key in
secrets/gcs-key.json, or set GOOGLE_APPLICATION_CREDENTIALS in .env to its local
path. Each machine needs its own .env and source files. Nothing in data/ is in Git.

```bash
python -m venv .venv
source .venv/Scripts/activate
python -m pip install -r requirements.txt
docker compose up -d --build
```

Linux/macOS: activate with `source .venv/bin/activate`.
Windows PowerShell: use `Copy-Item` for the copy and
`.\.venv\Scripts\python.exe` instead of activating.

Expected: db is healthy; app creates the schema/views and exits with code 0.
Check with `docker compose ps -a` and `docker compose logs app`.
To reapply SQL after editing it: `python main.py init-db`.
Host Python connects to 127.0.0.1:DB_PORT; app connects to db:5432.

## Keep live results fresh: two terminals

Terminal 1 downloads original live responses. Leave it open:

```bash
python collect_live.py
```

Terminal 2 loads new snapshots and transforms them every 60 seconds:

```bash
python main.py refresh-live --watch
```

Activate the virtual environment in each terminal. Ctrl+C stops that process.
Gold views read the latest Silver data automatically. Collecting files alone
does not refresh the database. If these processes stop, the board becomes STALE.

For one fetch/refresh instead:

```bash
python collect_live.py --once
python main.py refresh-live
python main.py live-board
```

## Fetch and load history/weather

Run downloads with host Python so the key path in your local .env is available.
The authenticated bucket is **dbtaquila-bikeshare-history** (hyphens).
The underscore spelling returned 404 during verification.

```bash
python -m src.ingestion.gcs_downloader --list
python -m src.ingestion.gcs_downloader --months 202604
python -m src.ingestion.weather_fetcher --start-date 2026-04-01 --end-date 2026-05-01
python -m src.bronze.loader --limit-parts 1
python main.py transform
```

April's ZIP is about 165 MB and contains four CSV parts. --limit-parts 1 always
selects the first part of each ZIP, including on replay. This is a smoke test,
not the full month. To load the remaining local parts deliberately:

```bash
python -m src.bronze.loader
python main.py transform
```

That can take minutes and more database storage. Progress reports staged rows;
a CSV part is marked complete only after its full transaction commits. A failed
part rolls back, and rerunning resumes from completed files. The archive stays
compressed on disk. Downloads validate checksums and use a generation marker.

Weather is requested as UTC Unix hours. Forecast values can be refreshed.
The archive request ends May 1 to cover the last April NYC-local hours.

Docker can load the already downloaded files through the data bind mount:

```bash
docker compose run --rm app python -m src.bronze.loader --limit-parts 1
docker compose run --rm app python main.py transform
docker compose run --rm app python main.py live-board
```

## Tables you should understand

| Table | Meaning of one row / key |
|---|---|
| bronze.loaded_files | One successfully committed source file or ZIP/CSV part |
| bronze.gbfs_snapshots_raw | One collected response, identified by source_file |
| bronze.trips_raw | One source CSV row: source_file + source_row |
| bronze.weather_raw | One collected weather response |
| silver.stations | One station_code, matching GBFS short_name and trip station IDs |
| silver.station_status | One station at one fetched_at_utc; report time is separate |
| silver.trips | One accepted ride_id |
| silver.weather_hourly | One UTC hour + archive/forecast product |
| silver.quarantine_* | Rejected rows with source identity and reason; replay does not append copies |

Region 71/185 plus the documented NYC bounding box define the initial live scope.
Unknown regions remain in Bronze and are counted as excluded. Historical-only
stations from accepted trips retain their identifiers, including end-only stations.
Measured linkage coverage must still be reviewed with Yassine.

## Test it yourselves

Run `python -m pytest -q`: offline tests pass; the database test is skipped by default.
The opt-in test creates and removes its own temporary database on the same server:

```bash
RUN_DB_TESTS=1 python -m pytest -q
```

It checks duplicate replay, quarantine replay, missing optional fields, ambiguous
DST times, weather refresh, zero-demand dates/hours, and rollback after an
interrupted 10,000-row insert. Synthetic rows never enter the project database.

For real-data checks, enter SQL (example user/database names):

```bash
docker compose exec db psql -U bikeshare -d bikeshare
```

Then run:

```sql
SELECT COUNT(*) FROM bronze.trips_raw;
SELECT COUNT(*) FROM silver.trips;
SELECT quarantine_reason, COUNT(*) FROM silver.quarantine_trips GROUP BY 1;
SELECT state, COUNT(*) FROM gold.mart_live_board GROUP BY 1;
SELECT * FROM gold.mart_busiest_routes ORDER BY total_trips DESC LIMIT 5;
SELECT * FROM gold.mart_weather_impact LIMIT 5;
SELECT * FROM gold.mart_usage_monthly;
```

Exit with `\q`. Repeat the smoke loader and transform commands: trip and trip
quarantine counts should stay unchanged. New live snapshots legitimately add
observations. Stop a loader and rerun to check recovery.

## MVP limits to explain honestly

- The smoke dataset is ONE of four April CSV parts; three parts remain unloaded.
  Monthly totals, routes and demand describe the loaded sample.
- Empty/full duration is observed since collection, ending at the last observation;
  gaps over 3 minutes break continuity. Source reports older than 5 minutes are stale.
- OFFLINE, STALE, UNKNOWN and UNAVAILABLE are exposed separately from EMPTY/FULL/OK.
- Lost trips are an estimate between usable observations, split at hour boundaries.
  Missing historical demand produces NULL, not an invented zero. April demand
  applied to December has a seasonal mismatch.
- Demand includes zero-departure dates represented in the loaded network sample.
  Station activation/exposure is an approximation, not verified operating history.
- Trips shorter than 60 seconds or longer than 24 hours are quarantined under an
  analytical inclusion policy; such trips are not necessarily corrupted.
- Ambiguous/nonexistent NYC local timestamps are quarantined rather than guessed.
- Weather is one NYC coordinate and rain comparisons are associations, not causation.
- Gold historical views may become slow as data grows; materialization is a later choice.

Keep .env, keys, data/, logs and .venv out of Git. `docker compose stop` preserves
the database; do not delete its volume to stop work. Changing .env alone does not
change credentials in an initialized database.

Official source references:
[GBFS](https://gbfs.org/documentation/reference/),
[GCS Python client](https://cloud.google.com/python/docs/reference/storage/latest),
[Open-Meteo](https://open-meteo.com/en/docs).
