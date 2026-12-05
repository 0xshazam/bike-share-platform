# Bike Share Platform

Two-person Citi Bike hackathon project. We will combine live station status, trip
history, and weather to help NYC operations identify stations that need attention.
The stack is Python + PostgreSQL 15 + SQL + Docker Compose. PostgreSQL 15 reuses
the image already available on Yasser's machine; Docker downloads it on machines
that do not have it yet.

## Current status

This is the starter environment, not the finished pipeline.

- Implemented: live GBFS collector, original-response archives with checksums,
  six offline collector tests, PostgreSQL Compose service, and SQL commands.
- Setup creates the `staging` and `analytics` schemas only. There are **no source
  tables, loaded records, transformations, or KPIs yet**.
- Next: inspect a real source sample, agree its table, load it, and verify replay.
- History bucket: `gs://dbtaquila_bikeshare_history/`. Access is unverified.
  History download/loading and weather ingestion are not implemented.
- No dashboard framework is included.
- Local verification: a one-time real fetch saved the index, station status,
  station information, and regions. Both station snapshots contained 2,520 records,
  including the live feed's full geographic scope. Checksums and six offline tests
  passed. Continuous collection has not been started, and no records are in SQL yet.

## Understand the architecture in two minutes

Your teammate's diagram is the proposed full data flow:

```text
GBFS / trip files / weather
          |
          v
Python collection -> original files in data/raw/
          |
          v
Python loading -> PostgreSQL source tables
          |
          v
Teammate's SQL -> cleaned data -> operational answers
```

Bronze means source data, Silver means cleaned/linked data, and Gold means tables
ready to answer business questions. They can all be schemas (folders for tables)
inside ONE PostgreSQL database. Quarantine tables retain invalid records for review.
They are not extra database containers. The dashboard in the diagram is a later
consumer of the results, not part of this starter.

Today, only collection code, database setup, and a SQL runner are implemented.
The starter calls its schemas `staging` and `analytics`; the diagram uses
`bronze`, `silver`, and `gold`. Agree the names with the teammate's actual SQL
before adding tables. No schema rename or layered model has been implemented yet.

Read the code in this order:

1. `docker-compose.yml`: what runs, how it connects, and where data persists.
2. `db.py`: how Python opens a database connection.
3. `main.py`: choose setup or transformation SQL, then execute it.
4. `collect_live.py`: start with `main`, then `run_cycle`, then `fetch` and `archive`.

The collector has one loop. `next_fetch` remembers when each feed may be downloaded
again, so a frequently changing status feed does not wait for station information.
`discover` reads feed URLs from the index; `fetch` downloads; `archive` saves the
body and provenance. `atomic_write` uses a temporary filename until writing finishes.
Checksums identify the original bytes; they do not prevent duplicate database rows.
Duplicate prevention belongs in the next loader and its database keys.

## Files

```text
docker-compose.yml       PostgreSQL, one-shot Python app, optional live collector
Dockerfile               Python runtime and dependencies
.env.example             Configuration template; .env stays private
requirements.txt         PostgreSQL driver and .env reader
collect_live.py          Existing live collector; independent of PostgreSQL
db.py                    Shared database connection
main.py                  Explicit init-db and transform commands
sql/create_tables.sql    Database setup; future staging table definitions
sql/transformations.sql  Teammate's analytical SQL
tests/                   Offline collector tests
docs/                    Next steps and data decisions
```

All of `data/` is ignored by Git. The collector creates directories when needed;
empty directories and `.gitkeep` files are unnecessary. Raw snapshots go in
`data/raw/gbfs/`; later exports can go in `data/processed/`.

## Setup with Docker (recommended)

Install Git and Docker Desktop with Linux containers, then start Docker Desktop.
From a terminal in the cloned repository:

```powershell
Copy-Item .env.example .env
```

Do this only if `.env` does not already exist. Edit it and change `DB_PASSWORD`.
Never commit this file. The example database/user name is `bikeshare`.

```powershell
docker compose -f docker-compose.yml up -d --build
docker compose -f docker-compose.yml ps -a
docker compose -f docker-compose.yml logs app
```

Expected: `db` is healthy, and `app` exits with code 0 after printing
`Committed create_tables.sql`. The app is a setup command, so it is supposed to
exit. The optional live collector does not start with this command.

Inspect the empty database (using the example user/database names):

```powershell
docker compose -f docker-compose.yml exec db psql -U bikeshare -d bikeshare -c "\dn"
docker compose -f docker-compose.yml exec db psql -U bikeshare -d bikeshare
```

In the SQL shell, `\dn` lists schemas, `\dt staging.*` lists staging tables once
ingestion is added, and `\q` exits. If you changed `DB_USER` or `DB_NAME`, use
those values in the psql commands.

If host port 5432 is busy, change `DB_PORT` in `.env` (for example to 5433).
Containers always connect to `db:5432`; local Python uses `localhost:DB_PORT`.
The published database port accepts connections only from your own machine.

## Teammate: start working on SQL

1. Run the Docker setup above.
2. Read [the data contract](docs/DATA_CONTRACT.md). Agree the first source table
   together before writing queries that depend on its columns.
3. Edit `sql/transformations.sql`. It is mounted into the app, so SQL changes
   do not need an image rebuild.
4. Execute it explicitly:

```powershell
docker compose -f docker-compose.yml run --rm app python main.py transform
```

The starter transformation file only sets a local SQL search path; it calculates
nothing. Future SQL should read `staging.*` and write `analytics.*`. Each execution
commits the whole file or rolls it back on an error. Write the SQL so a successful
rerun does not duplicate results.

If `sql/create_tables.sql` changes, apply it explicitly:

```powershell
docker compose -f docker-compose.yml run --rm app python main.py init-db
```

There is no automatic transformation loop. Rebuild after Python/dependency
changes: `docker compose -f docker-compose.yml build`.

## Optional: start live collection early

Fetch one set of snapshots first:

```powershell
docker compose -f docker-compose.yml run --rm collector python collect_live.py --once
```

If it succeeds, run continuously:

```powershell
docker compose -f docker-compose.yml up -d collector
docker compose -f docker-compose.yml logs -f collector
```

Ctrl+C leaves the log view; the container keeps collecting. Stop it with
`docker compose -f docker-compose.yml stop collector`. Do not also run the native
collector against the same directory at the same time.

Each response is saved as gzip plus metadata with the URL, UTC fetch time, byte
count, and SHA-256. Decompression recovers the original received bytes. Polling
respects feed TTL. Files ending in `.partial` and snapshots without completed
metadata must not be loaded. Collection does not load PostgreSQL. Source access
needs a successful real fetch before it can be called verified.

## Run Python locally (database still in Docker)

Requires Python 3.11+ and the same `.env` setup. PowerShell, from the repo:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose -f docker-compose.yml up -d --wait db
.\.venv\Scripts\python.exe main.py init-db
.\.venv\Scripts\python.exe main.py transform
```

`db.py` reads the repository's `.env`; existing environment variables take priority.
The collector itself needs only the Python standard library:

```powershell
python collect_live.py --once
python collect_live.py
```

Native collection reads environment variables and built-in defaults, not `.env`.
Docker Compose passes the configured collector variables automatically.

## Checks and stopping

```powershell
python -m unittest discover -s tests -v
docker compose -f docker-compose.yml config --quiet
docker compose -f docker-compose.yml stop
```

The named `pgdata` volume keeps PostgreSQL data across restarts; `./data` keeps raw
files on the host. Do not delete the volume when stopping. Changing credentials
in `.env` does not update an already initialized database; agree them at setup.

## Two-person split

| Owner | Work |
|---|---|
| Yasser | Compose, configuration, collection, ingestion, DB setup, load/replay checks |
| Teammate | Transformation SQL, station mapping, analytical checks, KPIs and interpretation |
| Both | Agree table grains/keys, review results, explain assumptions in the demo |

Work against one agreed table interface: schema/table name, columns, types, what
one row represents, and unique key. Yasser owns the loader and source-table DDL;
the teammate owns transformation SQL. Do not independently create competing source
tables. Each teammate runs PostgreSQL locally; raw files and credentials are not
shared through Git. Exchange a small sanitized sample/schema when needed.

Next milestone: **one real source loaded and replayed with stable row counts**.
Then add history/weather and transformations. See [the build plan](docs/BUILD_PLAN.md).
GitHub publication stays manual.

Keep `.env`, service-account keys, `secrets/`, raw data, and logs out of Git.
Bucket credentials are not required for this boilerplate. When provided, mount
the key read-only; do not put it in the image or repository.
