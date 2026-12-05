# Bike Share Platform

Python + PostgreSQL 15 + SQL. Two Docker services: **db** (PostgreSQL) and
**app** (Python setup/SQL commands).

## Who fetches what?

| Source | Owner | Current implementation |
|---|---|---|
| Live station data: Citi Bike GBFS API | Yasser | collect_live.py works |
| Trip history: GCS monthly zip files | Teammate | Not implemented; access unverified |
| Weather: Open-Meteo | Teammate | Not implemented |
| Transformations and metrics | Teammate | SQL workspace ready; calculations not implemented |

**collect_live.py handles ONLY the first source.** It does not fetch historical
trips or weather, and it does not load PostgreSQL.

## Setup (Git Bash)

Start Docker Desktop. From the repository root:

```bash
cp .env.example .env
```

Only copy if .env does not already exist. Set DB_PASSWORD in .env; keep it private.

```bash
docker compose up -d --build
docker compose ps -a
docker compose logs app
```

Expected: db is healthy; app prints "Committed create_tables.sql" and exits with
code 0. That is normal: app runs a command, not a web server.
Setup currently creates only the empty staging and analytics schemas.

To work with Python on your laptop:

```bash
python -m venv .venv
source .venv/Scripts/activate
python -m pip install -r requirements.txt
```

On Linux/macOS, use `source .venv/bin/activate`. In Windows PowerShell use
`Copy-Item .env.example .env` for the copy and
`.\.venv\Scripts\python.exe` instead of activating Python.

## Yasser: collect live data

```bash
python collect_live.py --once
python collect_live.py
```

The first command fetches one set. The second repeats until Ctrl+C; keep its
terminal open. No separate collector container is needed.

What the script does:

1. Read the GBFS index: a directory of live feed URLs.
2. Fetch station_status (bikes/free docks), station_information (names/locations),
   and system_regions (geographic regions). These are all from ONE live source.
3. Save original responses as gzip plus metadata in data/raw/gbfs/.
4. Wait until each feed is due, then repeat. A failed request is retried.

Read its functions in this order: main -> run_cycle -> fetch -> archive.
discover reads the directory; polling_delay respects the source refresh interval;
atomic_write uses .partial files so a loader cannot mistake an unfinished write
for a completed snapshot. Metadata includes the URL, UTC fetch time and checksum.

The collector uses built-in defaults and optional GBFS_* environment variables.
When run directly, it does not automatically read .env.

## Teammate: fetch trip history

Install the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install).
Put the organizer's service-account JSON key in secrets/gcs-key.json (ignored by
Git). Then, from Git Bash:

```bash
gcloud auth activate-service-account --key-file=secrets/gcs-key.json
gcloud storage ls gs://dbtaquila_bikeshare_history/
mkdir -p data/raw/trips
```

Access is verified only when listing succeeds. If it fails, check the supplied
key/bucket permissions with the organizer. Pick one zip URI from the listing:

```bash
gcloud storage cp "PASTE_ONE_ZIP_URI_FROM_LISTING" data/raw/trips/
```

Replace the placeholder with the real URI. Start with one file. Each zip can
contain multiple CSV parts: process every part in chunks when building the loader.
Keep original files unchanged. Agree table names, columns, types and unique keys
before loading.

Commands: [authenticate](https://cloud.google.com/sdk/gcloud/reference/auth/activate-service-account),
[list](https://cloud.google.com/sdk/gcloud/reference/storage/ls),
[download](https://cloud.google.com/sdk/gcloud/reference/storage/cp).

## Teammate: fetch weather

Use Open-Meteo's historical endpoint for trip dates and forecast endpoint for
today. These are example requests for one NYC coordinate, using UTC Unix times:

```bash
mkdir -p data/raw/weather
curl --fail --show-error --location "https://archive-api.open-meteo.com/v1/archive?latitude=40.7128&longitude=-74.0060&start_date=2026-01-01&end_date=2026-01-02&hourly=temperature_2m,precipitation&timezone=GMT&timeformat=unixtime" -o data/raw/weather/history_sample.json
curl --fail --show-error --location "https://api.open-meteo.com/v1/forecast?latitude=40.7128&longitude=-74.0060&hourly=temperature_2m,precipitation&timezone=GMT&timeformat=unixtime&forecast_days=1" -o data/raw/weather/today.json
```

The historical dates are only a small example: change them to match the trip
period being loaded. Save the responses, inspect hourly.time and matching arrays,
then implement the weather loader. One NYC coordinate is a spatial approximation.

Documentation: [historical weather](https://open-meteo.com/en/docs/historical-weather-api),
[forecast](https://open-meteo.com/en/docs). These download commands have not been
run for this project yet.

## Run setup and your teammate's SQL

```bash
docker compose run --rm app python main.py init-db
docker compose run --rm app python main.py transform
```

Or, with the virtual environment active:

```bash
python main.py init-db
python main.py transform
```

main.py chooses create_tables.sql or transformations.sql, reads it, and executes
it using db.py. Success commits the file; an error rolls it back.
SQL files are mounted into app: edit them without rebuilding the image.

## Shared architecture and files

```text
Sources -> original files in data/raw/ -> Python loaders -> PostgreSQL
                                                        -> teammate's SQL -> answers
```

Your teammate's Bronze/Silver/Gold diagram means source / cleaned / answer-ready
tables. All can live in ONE PostgreSQL database. Our starter currently uses
staging and analytics: agree final schema names with his SQL before adding tables.
Source tables, loaders, metrics and a dashboard have not been implemented yet.

- docker-compose.yml: db and app, network connection and persistent DB storage.
- db.py: shared PostgreSQL connection; reads .env.
- main.py: runs the selected SQL file.
- collect_live.py: live GBFS files only.
- sql/create_tables.sql: source-table setup.
- sql/transformations.sql: teammate's transformations.
- docs/DATA_CONTRACT.md: table decisions and data pitfalls.

Yasser owns infrastructure, live collection and the first live load. The teammate
owns history/weather fetching and loading, transformations and metrics.
Both agree table grains and keys before dependent code. Each runs PostgreSQL
locally; data and credentials are not shared through Git.

## Checks and storage

```bash
python -m unittest discover -s tests -v
docker compose config --quiet
docker compose stop
```

Six offline tests pass. One real GBFS fetch was verified, with 2,520 station records
in each station feed (including stations outside NYC). No data has been loaded
into PostgreSQL, and continuous collection has not been started.

PostgreSQL reuses the existing postgres:15 image. Its pgdata volume persists data.
Do not delete it to stop the project. Changing .env does not automatically change
credentials in an initialized database. Host Python uses localhost:DB_PORT;
containers use db:5432. Change DB_PORT if the host port is occupied.

All of data/, .env, .venv/, secrets/ and logs are ignored by Git. Next milestone:
load one real snapshot, replay it, and verify stable row counts.
