"""Opt-in database contract test in a temporary database on the existing server.
Run: RUN_DB_TESTS=1 python -m pytest tests/test_pipeline_integration.py -q
Synthetic records stay in the temporary test database, never in the project database.
"""
import csv
import hashlib
import io
import json
import os
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from psycopg import sql

from collect_live import archive
from db import connect
from src.bronze import loader
from src.silver import transform

pytestmark = pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="Opt-in PostgreSQL integration check")
PROJECT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_db(monkeypatch, tmp_path):
    name = "bikeshare_test_" + uuid.uuid4().hex[:12]
    with connect() as admin:
        admin.autocommit = True
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        monkeypatch.setenv("DB_NAME", name)
        try:
            with connect() as conn:
                conn.execute((PROJECT / "sql/create_tables.sql").read_text())
                conn.execute((PROJECT / "sql/transformations.sql").read_text())
            monkeypatch.setattr(loader, "ROOT_DIR", tmp_path)
            monkeypatch.setattr(loader, "RAW_DIR", tmp_path / "raw")
            monkeypatch.setattr(loader, "BRONZE_GBFS_DIR", tmp_path / "raw/gbfs")
            monkeypatch.setattr(loader, "BRONZE_WEATHER_DIR", tmp_path / "raw/weather")
            yield tmp_path
        finally:
            assert name.startswith("bikeshare_test_")
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def scalar(query, params=None):
    with connect() as conn:
        return conn.execute(query, params).fetchone()[0]


def save_gbfs(root, feed, payload, when):
    path = archive(root / "raw/gbfs", feed, json.dumps(payload).encode(), {})
    meta_path = path.with_name(path.name.replace(".json.gz", ".metadata.json"))
    meta = json.loads(meta_path.read_bytes())
    meta["fetched_at_utc"] = when.isoformat()
    meta_path.write_text(json.dumps(meta))
    return path


def save_weather(root, name, instants, source_type, when, temperature):
    path = root / "raw/weather" / (name + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"utc_offset_seconds": 0, "hourly": {
        "time": [int(t.timestamp()) for t in instants],
        "temperature_2m": [temperature] * len(instants), "precipitation": [0] * len(instants),
        "rain": [0] * len(instants), "wind_speed_10m": [1] * len(instants), "weather_code": [0] * len(instants),
    }}).encode()
    path.write_bytes(body)
    path.with_name(name + ".metadata.json").write_text(json.dumps({
        "source_type": source_type, "fetched_at_utc": when.isoformat(),
        "sha256": hashlib.sha256(body).hexdigest(),
    }))


def trip(ride_id, start, end, date):
    return {"ride_id": ride_id, "rideable_type": "classic_bike",
        "started_at": date + " 10:00:00", "ended_at": date + " 10:02:00",
        "start_station_id": start, "end_station_id": end,
        "start_station_name": start + " station", "end_station_name": end + " station",
        "start_lat": "40.7", "start_lng": "-74.0", "end_lat": "40.71", "end_lng": "-74.01",
        "member_casual": "member"}


def write_zip(path, parts):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive_file:
        for name, rows in parts:
            text = io.StringIO()
            writer = csv.DictWriter(text, fieldnames=loader.TRIP_COLS[2:])
            writer.writeheader()
            writer.writerows(rows)
            archive_file.writestr(name, text.getvalue())


def counts():
    tables = ["bronze.loaded_files", "bronze.gbfs_snapshots_raw", "bronze.trips_raw", "bronze.weather_raw",
              "silver.stations", "silver.station_status", "silver.trips",
              "silver.quarantine_station_status", "silver.quarantine_trips", "silver.weather_hourly"]
    return {table: scalar("SELECT COUNT(*) FROM " + table) for table in tables}


def test_archive_to_marts_replay_and_atomic_rollback(isolated_db, monkeypatch):
    root = isolated_db
    now = datetime.now(timezone.utc)
    report = int((now - timedelta(seconds=120)).timestamp())
    stations = [{"station_id": code, "short_name": code, "name": code, "lat": 40.7,
                 "lon": -74.0, "capacity": 10, "region_id": "71"} for code in ("A", "B", "C")]
    save_gbfs(root, "station_information", {"data": {"stations": stations}, "last_updated": report}, now-timedelta(seconds=150))
    status = [
        {"station_id": "A", "last_reported": report, "num_bikes_available": 0,
         "num_docks_available": 10, "is_installed": 1, "is_renting": 1, "is_returning": 1},
        {"station_id": "B", "last_reported": 86400, "num_bikes_available": 0,
         "num_docks_available": 0, "is_installed": 0, "is_renting": 0, "is_returning": 0},
        {"station_id": "C", "last_reported": report, "num_bikes_available": -1,
         "num_docks_available": 0, "is_installed": 1, "is_renting": 1, "is_returning": 1},
    ]
    for seconds in (120, 60):
        save_gbfs(root, "station_status", {"data": {"stations": status}, "last_updated": report},
                  now-timedelta(seconds=seconds))
    assert loader.load_gbfs_files() == 3  # Same last_updated does not discard the second observation.
    transform.transform_station_status({})
    assert scalar("SELECT COUNT(*) FROM bronze.gbfs_snapshots_raw WHERE feed_name='station_status' AND silver_processed_at IS NULL") == 2
    transform.main()
    assert scalar("SELECT COUNT(*) FROM silver.station_status") == 4
    assert scalar("SELECT COUNT(*) FROM silver.quarantine_station_status") == 2
    assert scalar("SELECT state FROM gold.mart_live_board WHERE station_code='A'") == "EMPTY"
    assert scalar("SELECT minutes_in_state FROM gold.mart_live_board WHERE station_code='A'") == 1
    assert scalar("SELECT state FROM gold.mart_live_board WHERE station_code='B'") == "OFFLINE"
    assert scalar("SELECT state FROM gold.mart_live_board WHERE station_code='C'") == "UNKNOWN"
    # No baseline is different from estimated zero lost trips.
    assert scalar("SELECT COUNT(*) FROM gold.mart_lost_trips_today WHERE estimated_lost_trips IS NOT NULL") == 0

    # Two CSV parts; a duplicate across parts; one rejected row; an end-only historical station.
    zpath = root / "raw/trips/month.zip"
    write_zip(zpath, [("part1.csv", [trip("R1", "A", "B", "2026-01-05")]),
                     ("part2.csv", [trip("R2", "B", "H", "2026-01-12"),
                                    trip("R1", "A", "B", "2026-01-05"),
                                    trip("BAD", "", "A", "2026-01-12")])])
    assert loader.load_trip_zips(limit_parts=1) == 1
    assert loader.load_trip_zips(limit_parts=1) == 0
    assert loader.load_trip_zips() == 3
    from src.web import queries as dashboard_queries
    monkeypatch.setattr(dashboard_queries, "RAW_DIR", root / "raw")
    monkeypatch.setattr(dashboard_queries, "ROOT_DIR", root)
    dashboard_queries.invalidate()
    assert dashboard_queries.history()["pending_rows"] == 4
    assert not dashboard_queries.history()["complete"]
    transform.main()
    dashboard_queries.invalidate()
    assert dashboard_queries.history()["complete"]
    assert scalar("SELECT COUNT(*) FROM silver.trips") == 2
    assert scalar("SELECT COUNT(*) FROM silver.quarantine_trips") == 2
    assert scalar("SELECT NOT is_active_gbfs AND gbfs_station_id IS NULL FROM silver.stations WHERE station_code='H'")
    assert scalar("""SELECT avg_departures_per_hour FROM gold.mart_demand_by_station_hour
                     WHERE station_code='A' AND day_of_week=1 AND hour_of_day=10""") == 0.5

    # DST repeated NYC hour is TWO distinct UTC hours. Forecast refresh really updates.
    utc = lambda value: datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    hours = [utc("2026-01-05T15:00:00"), utc("2026-01-05T16:00:00"),
             utc("2026-01-12T15:00:00"), utc("2026-11-01T05:00:00"), utc("2026-11-01T06:00:00")]
    save_weather(root, "archive", hours, "archive", now, 10)
    save_weather(root, "forecast1", [hours[0]], "forecast", now, 1)
    assert loader.load_weather_files() == 2
    transform.main()
    assert scalar("SELECT COUNT(*) FROM silver.weather_hourly WHERE hour_ny='2026-11-01 01:00:00'") == 2
    assert scalar("SELECT temperature_c FROM gold.dim_weather_hour WHERE hour_utc=%s", (hours[0],)) == 10
    assert scalar("SELECT COUNT(*) FROM gold.mart_weather_impact WHERE total_trips=0") >= 1
    save_weather(root, "forecast2", [hours[0]], "forecast", now+timedelta(seconds=1), 2)
    assert loader.load_weather_files() == 1
    transform.main()
    assert scalar("SELECT temperature_c FROM silver.weather_hourly WHERE hour_utc=%s AND source_type='forecast'", (hours[0],)) == 2

    before = counts()
    assert loader.load_gbfs_files() == 0
    assert loader.load_weather_files() == 0
    assert loader.load_trip_zips() == 0
    transform.main()
    assert counts() == before

    # Fail AFTER the first 10,000-row insert; the whole CSV part and ledger must roll back.
    broken = root / "raw/trips/broken.zip"
    write_zip(broken, [("broken.csv", [trip("BULK"+str(i), "A", "B", "2026-01-05") for i in range(10001)])])
    real_insert = loader.batch_insert
    calls = 0
    def interrupt(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated interruption")
        return real_insert(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(loader, "batch_insert", interrupt)
        with pytest.raises(RuntimeError, match="simulated interruption"):
            loader.load_trip_zips()
    assert counts() == before


def test_automatic_bootstrap_from_empty_database(isolated_db, monkeypatch):
    from src.web.runtime import PipelineRuntime
    root = isolated_db
    with connect() as conn:
        assert conn.info.dbname.startswith("bikeshare_test_")
        conn.execute("DROP SCHEMA gold CASCADE; DROP SCHEMA silver CASCADE; DROP SCHEMA bronze CASCADE")
    now = datetime.now(timezone.utc)
    station = {"station_id":"A", "short_name":"A", "name":"A station", "region_id":"71",
               "lat":40.7, "lon":-74.0, "capacity":10}
    save_gbfs(root, "station_information", {"data":{"stations":[station]},"last_updated":int(now.timestamp())}, now)
    save_gbfs(root, "station_status", {"data":{"stations":[{"station_id":"A", "last_reported":int(now.timestamp()),
        "is_installed":1,"is_renting":1,"is_returning":1,"num_bikes_available":3,"num_docks_available":7}]},
        "last_updated":int(now.timestamp())}, now)
    write_zip(root/"raw/trips/month.zip", [("part1.csv", [trip("BOOT","A","B","2026-04-01")])])
    save_weather(root, "boot_weather", [datetime(2026,4,1,14,tzinfo=timezone.utc)], "archive", now, 12)
    monkeypatch.setenv("AUTO_COLLECT", "1")
    runtime = PipelineRuntime()
    # Use small local fixtures; the real download functions are exercised separately.
    monkeypatch.setattr(runtime, "_history", lambda: loader.load_trip_zips(limit_parts=1))
    monkeypatch.setattr(runtime, "_weather", lambda: loader.load_weather_files())
    real_run = runtime.run
    def run(args, source="pipeline"):
        if args == ["main.py", "refresh-live"]:
            loader.load_gbfs_files()
            transform.transform_station_status(transform.transform_stations())
            runtime.stop_event.set()
        else:
            real_run(args, source)
    monkeypatch.setattr(runtime, "run", run)
    monkeypatch.setattr(runtime, "_start_collector", lambda: None)
    assert runtime._bootstrap()
    assert runtime.ready.is_set()
    assert all(step["state"] == "done" for step in runtime.state["steps"].values())
    runtime._live_loop()
    assert scalar("SELECT COUNT(*) FROM gold.mart_live_board") == 1
    assert scalar("SELECT SUM(total_trips) FROM gold.mart_usage_monthly") == 1
    assert scalar("SELECT COUNT(*) FROM silver.weather_hourly") == 1
