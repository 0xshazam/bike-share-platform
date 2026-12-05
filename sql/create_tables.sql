-- Adapted from Yassine's Bronze and Silver definitions.
-- Bronze preserves parsed source records; byte-for-byte originals remain in data/raw/.

CREATE SCHEMA IF NOT EXISTS bronze;

-- A file is recorded only in the same transaction as its complete successful load.
CREATE TABLE IF NOT EXISTS bronze.loaded_files (
    source_file TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    source_type TEXT NOT NULL,
    row_count BIGINT NOT NULL,
    loaded_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 1. GBFS raw JSON snapshots (grain: 1 row per API fetch)
CREATE TABLE IF NOT EXISTS bronze.gbfs_snapshots_raw (
    id              BIGSERIAL PRIMARY KEY,
    feed_name       TEXT NOT NULL,          -- 'station_information' | 'station_status' | 'system_regions'
    source_file     TEXT NOT NULL UNIQUE,
    sha256          TEXT NOT NULL,
    fetched_at_utc  TIMESTAMPTZ NOT NULL,
    last_updated    BIGINT,
    ttl             INTEGER,
    payload         JSONB NOT NULL,
    silver_processed_at TIMESTAMPTZ
);

-- 2. Historical trips raw CSV rows (grain: 1 row per CSV line, all TEXT)
CREATE TABLE IF NOT EXISTS bronze.trips_raw (
    id                  BIGSERIAL PRIMARY KEY,
    source_file         TEXT NOT NULL,
    source_row          BIGINT NOT NULL,
    ingested_at_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ride_id             TEXT,
    rideable_type       TEXT,
    started_at          TEXT,
    ended_at            TEXT,
    start_station_name  TEXT,
    start_station_id    TEXT,
    end_station_name    TEXT,
    end_station_id      TEXT,
    start_lat           TEXT,
    start_lng           TEXT,
    end_lat             TEXT,
    end_lng             TEXT,
    member_casual       TEXT,
    silver_processed_at TIMESTAMPTZ,
    UNIQUE (source_file, source_row)
);

CREATE INDEX IF NOT EXISTS idx_bronze_trips_source_file
    ON bronze.trips_raw (source_file);

-- 3. Open-Meteo weather raw JSON payloads (grain: 1 row per API fetch)
CREATE TABLE IF NOT EXISTS bronze.weather_raw (
    id              BIGSERIAL PRIMARY KEY,
    source_file     TEXT NOT NULL UNIQUE,
    source_type     TEXT NOT NULL,          -- 'archive' | 'forecast'
    fetched_at_utc  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    start_date      DATE,
    end_date        DATE,
    payload         JSONB NOT NULL,
    silver_processed_at TIMESTAMPTZ
);

-- Silver layer: cleaned, typed, deduplicated, timezone-harmonized + quarantine tables.

CREATE SCHEMA IF NOT EXISTS silver;

-- 1. Stations master (grain: 1 row per station_code / GBFS short_name)
-- Combines active GBFS stations (NYC) and historical-only stations (marked is_active_gbfs = FALSE).
CREATE TABLE IF NOT EXISTS silver.stations (
    station_code        TEXT PRIMARY KEY,       -- matches CSV start/end_station_id & GBFS short_name
    gbfs_station_id     TEXT UNIQUE,            -- UUID from GBFS (NULL for closed historical stations)
    name                TEXT NOT NULL,
    lat                 DOUBLE PRECISION,
    lon                 DOUBLE PRECISION,
    capacity            INTEGER,
    region_id           TEXT,
    is_active_gbfs      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at_utc      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. One station per collected snapshot, even when its report has not changed.
CREATE TABLE IF NOT EXISTS silver.station_status (
    station_code            TEXT NOT NULL,
    last_reported_utc       TIMESTAMPTZ,
    fetched_at_utc          TIMESTAMPTZ NOT NULL,
    num_bikes_available     INTEGER NOT NULL,
    num_ebikes_available    INTEGER NOT NULL DEFAULT 0,
    num_classic_available   INTEGER NOT NULL DEFAULT 0,
    num_docks_available     INTEGER NOT NULL,
    num_bikes_disabled      INTEGER NOT NULL DEFAULT 0,
    num_docks_disabled      INTEGER NOT NULL DEFAULT 0,
    is_installed            BOOLEAN NOT NULL,
    is_renting              BOOLEAN NOT NULL,
    is_returning            BOOLEAN NOT NULL,
    PRIMARY KEY (station_code, fetched_at_utc)
);

-- Quarantine for invalid GBFS status rows
CREATE TABLE IF NOT EXISTS silver.quarantine_station_status (
    id                  BIGSERIAL PRIMARY KEY,
    source_snapshot_id  BIGINT NOT NULL,
    source_station_id   TEXT NOT NULL,
    quarantined_at_utc  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    quarantine_reason   TEXT NOT NULL,
    raw_record          JSONB NOT NULL,
    UNIQUE (source_snapshot_id, source_station_id)
);

-- 3. Cleaned historical trips (grain: 1 row per unique valid ride_id)
CREATE TABLE IF NOT EXISTS silver.trips (
    ride_id             TEXT PRIMARY KEY,
    rideable_type       TEXT NOT NULL,
    started_at_utc      TIMESTAMPTZ NOT NULL,
    ended_at_utc        TIMESTAMPTZ NOT NULL,
    started_at_ny       TIMESTAMP NOT NULL,
    start_hour_utc      TIMESTAMPTZ NOT NULL,
    start_hour_ny       TIMESTAMP NOT NULL,     -- truncated to hour in America/New_York
    duration_sec        INTEGER NOT NULL,
    start_station_code  TEXT NOT NULL,
    end_station_code    TEXT NOT NULL,
    member_casual       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_silver_trips_start_hour
    ON silver.trips (start_hour_ny);
CREATE INDEX IF NOT EXISTS idx_silver_trips_start_station
    ON silver.trips (start_station_code);

-- Quarantine for invalid / corrupted trip rows
CREATE TABLE IF NOT EXISTS silver.quarantine_trips (
    id                  BIGSERIAL PRIMARY KEY,
    source_row_id       BIGINT NOT NULL UNIQUE,
    quarantined_at_utc  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    quarantine_reason   TEXT NOT NULL,
    source_file         TEXT,
    ride_id             TEXT,
    raw_record          JSONB NOT NULL
);

-- 4. UTC hour + product: repeated local DST hours remain distinct.
CREATE TABLE IF NOT EXISTS silver.weather_hourly (
    hour_ny             TIMESTAMP NOT NULL,
    hour_utc            TIMESTAMPTZ NOT NULL,
    temperature_c       DOUBLE PRECISION,
    precipitation_mm    DOUBLE PRECISION,
    rain_mm             DOUBLE PRECISION,
    wind_speed_kmh      DOUBLE PRECISION,
    weather_code        INTEGER,
    is_rain             BOOLEAN NOT NULL DEFAULT FALSE,
    source_type         TEXT NOT NULL,
    source_fetched_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (hour_utc, source_type)
);

CREATE INDEX IF NOT EXISTS idx_status_fetched ON silver.station_status (fetched_at_utc);
CREATE INDEX IF NOT EXISTS idx_pending_trips ON bronze.trips_raw (id) WHERE silver_processed_at IS NULL;
