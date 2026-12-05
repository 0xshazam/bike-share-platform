"""Yassine's Bronze -> Silver transformations, adapted for incremental, replay-safe loads."""
import json
import logging
import pandas as pd

from src.config import NYC_REGION_IDS, NYC_LAT_MIN, NYC_LAT_MAX, NYC_LON_MIN, NYC_LON_MAX
from src.db import batch_insert, get_conn
from src.bronze.loader import weather_instants
from src.silver.validation import validate_and_clean_trips, validate_gbfs_status

logger = logging.getLogger(__name__)


def raw_json(record):
    clean = {k: None if pd.api.types.is_scalar(v) and pd.isna(v) else v for k, v in record.items()}
    return json.dumps(clean, default=str, allow_nan=False)


def transform_stations():
    mapping = {}
    with get_conn() as conn:
        row = conn.execute("""SELECT payload FROM bronze.gbfs_snapshots_raw
                              WHERE feed_name='station_information'
                              ORDER BY fetched_at_utc DESC LIMIT 1""").fetchone()
        if not row:
            return mapping
        rows = []
        seen_codes = set()
        excluded = 0
        for station in row[0]["data"]["stations"]:
            region = str(station.get("region_id"))
            code = str(station.get("short_name") or "").strip()
            try:
                lat, lon = float(station["lat"]), float(station["lon"])
            except (KeyError, TypeError, ValueError):
                excluded += 1
                continue
            if region not in NYC_REGION_IDS or not code or not (NYC_LAT_MIN <= lat <= NYC_LAT_MAX and NYC_LON_MIN <= lon <= NYC_LON_MAX):
                excluded += 1
                continue
            if code in seen_codes:
                raise ValueError(f"Ambiguous live station short_name: {code}")
            seen_codes.add(code)
            uuid = str(station["station_id"])
            mapping[uuid] = code
            rows.append((code, uuid, station.get("name", "Unknown"), lat, lon,
                         station.get("capacity"), region, True))
        # Stations absent from the newest feed remain available for historical joins.
        conn.execute("UPDATE silver.stations SET is_active_gbfs=FALSE, gbfs_station_id=NULL")
        batch_insert(conn, "silver.stations",
                     ["station_code", "gbfs_station_id", "name", "lat", "lon", "capacity", "region_id", "is_active_gbfs"],
                     rows, """ON CONFLICT (station_code) DO UPDATE SET
                     gbfs_station_id=EXCLUDED.gbfs_station_id, name=EXCLUDED.name,
                     lat=EXCLUDED.lat, lon=EXCLUDED.lon, capacity=EXCLUDED.capacity,
                     region_id=EXCLUDED.region_id, is_active_gbfs=TRUE, updated_at_utc=NOW()""")
    logger.info("Live station mapping: %s accepted, %s excluded by scope/missing metadata (raw retained)", len(rows), excluded)
    return mapping


def transform_station_status(mapping):
    if not mapping:
        logger.warning("Waiting for station information; status snapshots remain unprocessed")
        return
    processed = valid_total = quarantined = excluded = 0
    while True:
        with get_conn() as conn:
            snapshot = conn.execute("""
                SELECT id, fetched_at_utc, payload FROM bronze.gbfs_snapshots_raw
                WHERE feed_name='station_status' AND silver_processed_at IS NULL
                ORDER BY fetched_at_utc, id LIMIT 1
                """).fetchone()
            if not snapshot:
                break
            snapshot_id, fetched_at, payload = snapshot
            records = []
            for station in payload["data"]["stations"]:
                code = mapping.get(str(station.get("station_id")))
                if not code:
                    excluded += 1
                    continue
                records.append({**station, "station_code": code})
            if records:
                valid, quarantine = validate_gbfs_status(pd.DataFrame(records))
                rows = []
                for record in valid.itertuples(index=False):
                    reported = None if pd.isna(record.last_reported_utc) else record.last_reported_utc.to_pydatetime()
                    rows.append((record.station_code, reported, fetched_at,
                                 int(record.num_bikes_available), int(record.num_ebikes_available),
                                 int(record.num_classic_available), int(record.num_docks_available),
                                 int(record.num_bikes_disabled), int(record.num_docks_disabled),
                                 bool(record.is_installed), bool(record.is_renting), bool(record.is_returning)))
                valid_total += batch_insert(conn, "silver.station_status",
                    ["station_code", "last_reported_utc", "fetched_at_utc", "num_bikes_available",
                     "num_ebikes_available", "num_classic_available", "num_docks_available",
                     "num_bikes_disabled", "num_docks_disabled", "is_installed", "is_renting", "is_returning"],
                    rows, "ON CONFLICT (station_code, fetched_at_utc) DO NOTHING")
                q_rows = [(snapshot_id, str(r["station_id"]), r["quarantine_reason"], raw_json(r))
                          for r in quarantine.to_dict("records")]
                quarantined += batch_insert(conn, "silver.quarantine_station_status",
                    ["source_snapshot_id", "source_station_id", "quarantine_reason", "raw_record"],
                    q_rows, "ON CONFLICT (source_snapshot_id, source_station_id) DO NOTHING")
            # The checkpoint commits with both valid and quarantined records.
            conn.execute("UPDATE bronze.gbfs_snapshots_raw SET silver_processed_at=NOW() WHERE id=%s", (snapshot_id,))
            processed += 1
    logger.info("Status: %s new snapshots, %s observations, %s quarantined, %s excluded/unmapped", processed, valid_total, quarantined, excluded)


def add_historical_stations(conn, valid):
    rows = {}
    for record in valid.to_dict("records"):
        for side in ("start", "end"):
            code = record[side + "_station_code"]
            name = record.get(side + "_station_name")
            if not isinstance(name, str) or not name.strip():
                name = "Historical Station " + code
            rows[code] = (code, name, float(record[side + "_lat"]), float(record[side + "_lng"]), False)
    batch_insert(conn, "silver.stations", ["station_code", "name", "lat", "lon", "is_active_gbfs"],
                 list(rows.values()), "ON CONFLICT (station_code) DO NOTHING")


def transform_trips(chunk_size=25000):
    accepted = quarantined = 0
    while True:
        with get_conn() as conn:
            cur = conn.execute("""SELECT id AS bronze_id, source_file, ride_id, rideable_type,
                  started_at, ended_at, start_station_id, end_station_id,
                  start_station_name, end_station_name, start_lat, start_lng, end_lat, end_lng, member_casual
                  FROM bronze.trips_raw WHERE silver_processed_at IS NULL ORDER BY id LIMIT %s""", (chunk_size,))
            records = cur.fetchall()
            if not records:
                break
            frame = pd.DataFrame(records, columns=[col.name for col in cur.description])
            valid, quarantine = validate_and_clean_trips(frame)
            if not valid.empty:
                existing = {row[0] for row in conn.execute("SELECT ride_id FROM silver.trips WHERE ride_id=ANY(%s)",
                            (valid["ride_id"].tolist(),)).fetchall()}
                duplicates = valid["ride_id"].isin(existing)
                duplicate_rows = valid.loc[duplicates, frame.columns].copy()
                duplicate_rows["quarantine_reason"] = "duplicate_ride_id"
                quarantine = pd.concat([quarantine, duplicate_rows], ignore_index=True)
                valid = valid.loc[~duplicates]
                rows = [(r.ride_id, r.rideable_type, r.started_at_utc.to_pydatetime(),
                         r.ended_at_utc.to_pydatetime(), r.started_at_ny.to_pydatetime(),
                         r.start_hour_utc.to_pydatetime(), r.start_hour_ny.to_pydatetime(),
                         int(r.duration_sec), r.start_station_code, r.end_station_code, r.member_casual)
                        for r in valid.itertuples(index=False)]
                accepted += batch_insert(conn, "silver.trips",
                    ["ride_id", "rideable_type", "started_at_utc", "ended_at_utc", "started_at_ny",
                     "start_hour_utc", "start_hour_ny", "duration_sec", "start_station_code",
                     "end_station_code", "member_casual"], rows, "ON CONFLICT (ride_id) DO NOTHING")
                if not valid.empty:
                    add_historical_stations(conn, valid)
            q_rows = [(int(r["bronze_id"]), r["quarantine_reason"], r["source_file"], r.get("ride_id"), raw_json(r))
                      for r in quarantine.to_dict("records")]
            quarantined += batch_insert(conn, "silver.quarantine_trips",
                ["source_row_id", "quarantine_reason", "source_file", "ride_id", "raw_record"],
                q_rows, "ON CONFLICT (source_row_id) DO NOTHING")
            conn.execute("UPDATE bronze.trips_raw SET silver_processed_at=NOW() WHERE id=ANY(%s)",
                         (frame["bronze_id"].tolist(),))
    logger.info("Trips: %s inserted, %s quarantined", accepted, quarantined)


def transform_weather():
    total = 0
    while True:
        with get_conn() as conn:
            raw = conn.execute("""SELECT id, source_type, fetched_at_utc, payload FROM bronze.weather_raw
                                  WHERE silver_processed_at IS NULL ORDER BY fetched_at_utc, id LIMIT 1""").fetchone()
            if not raw:
                break
            source_id, source_type, fetched_at, payload = raw
            instants = weather_instants(payload)
            if len(instants) != len(set(instants)):
                raise ValueError("Duplicate UTC weather hours")
            hourly = payload["hourly"]
            variables = ["temperature_2m", "precipitation", "rain", "wind_speed_10m", "weather_code"]
            arrays = [hourly.get(var, [None] * len(instants)) for var in variables]
            if any(len(values) != len(instants) for values in arrays):
                raise ValueError("Weather arrays have different lengths")
            rows = []
            for utc, temp, precip, rain, wind, code in zip(instants, *arrays):
                local = pd.Timestamp(utc).tz_convert("America/New_York").tz_localize(None).to_pydatetime()
                rows.append((local, utc, temp, precip, rain, wind, code,
                             (rain or 0) > 0 or (precip or 0) > 0, source_type, fetched_at))
            total += batch_insert(conn, "silver.weather_hourly",
                ["hour_ny", "hour_utc", "temperature_c", "precipitation_mm", "rain_mm",
                 "wind_speed_kmh", "weather_code", "is_rain", "source_type", "source_fetched_at"],
                rows, """ON CONFLICT (hour_utc, source_type) DO UPDATE SET
                 hour_ny=EXCLUDED.hour_ny, temperature_c=EXCLUDED.temperature_c,
                 precipitation_mm=EXCLUDED.precipitation_mm, rain_mm=EXCLUDED.rain_mm,
                 wind_speed_kmh=EXCLUDED.wind_speed_kmh, weather_code=EXCLUDED.weather_code,
                 is_rain=EXCLUDED.is_rain, source_fetched_at=EXCLUDED.source_fetched_at
                 WHERE EXCLUDED.source_fetched_at >= silver.weather_hourly.source_fetched_at""")
            conn.execute("UPDATE bronze.weather_raw SET silver_processed_at=NOW() WHERE id=%s", (source_id,))
    logger.info("Weather: %s UTC-hour/product rows upserted", total)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    mapping = transform_stations()
    transform_station_status(mapping)
    transform_weather()
    transform_trips()


if __name__ == "__main__":
    main()
