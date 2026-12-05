"""Load completed local archives into Bronze. Each file/CSV part commits atomically."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import logging
import zipfile
from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from src.config import BRONZE_GBFS_DIR, BRONZE_WEATHER_DIR, RAW_DIR, ROOT_DIR, SQL_DIR
from src.db import batch_insert, get_conn, run_sql_file

logger = logging.getLogger(__name__)
TRIP_COLS = ["source_file", "source_row", "ride_id", "rideable_type", "started_at", "ended_at",
             "start_station_name", "start_station_id", "end_station_name", "end_station_id",
             "start_lat", "start_lng", "end_lat", "end_lng", "member_casual"]


def file_hash(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def identity(path):
    return path.resolve().relative_to(ROOT_DIR).as_posix()


def was_loaded(conn, source_file, checksum):
    row = conn.execute("SELECT sha256 FROM bronze.loaded_files WHERE source_file = %s",
                       (source_file,)).fetchone()
    if row and row[0] != checksum:
        raise ValueError(f"Previously loaded file changed: {source_file}; preserve both versions with different names")
    return row is not None


def mark_loaded(conn, source_file, checksum, source_type, rows):
    conn.execute("""INSERT INTO bronze.loaded_files(source_file, sha256, source_type, row_count)
                    VALUES (%s, %s, %s, %s)""", (source_file, checksum, source_type, rows))


def load_gbfs_files():
    count = 0
    for feed in ("station_information", "station_status", "system_regions"):
        for path in sorted((BRONZE_GBFS_DIR / feed).rglob("*.json.gz")):
            metadata_path = path.with_name(path.name.replace(".json.gz", ".metadata.json"))
            if not metadata_path.exists():
                logger.warning("Skipping incomplete snapshot: %s", path)
                continue
            metadata = json.loads(metadata_path.read_bytes())
            source_file = identity(path)
            with get_conn() as conn:
                if was_loaded(conn, source_file, metadata["sha256"]):
                    continue
                body = gzip.decompress(path.read_bytes())
                checksum = hashlib.sha256(body).hexdigest()
                if checksum != metadata["sha256"] or len(body) != metadata["body_bytes"]:
                    raise ValueError(f"Snapshot integrity check failed: {path}")
                payload = json.loads(body)
                fetched_at = datetime.fromisoformat(metadata["fetched_at_utc"])
                if fetched_at.tzinfo is None:
                    raise ValueError(f"Missing UTC offset in metadata: {metadata_path}")
                conn.execute("""
                    INSERT INTO bronze.gbfs_snapshots_raw
                        (feed_name, source_file, sha256, fetched_at_utc, last_updated, ttl, payload)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (feed, source_file, checksum, fetched_at, payload.get("last_updated"),
                          payload.get("ttl"), Jsonb(payload)))
                mark_loaded(conn, source_file, checksum, "gbfs", len(payload["data"].get("stations", payload["data"].get("regions", []))))
            count += 1
    logger.info("New GBFS snapshots committed: %s", count)
    return count


def weather_instants(payload):
    hourly = payload.get("hourly", {})
    times = hourly.get("time", [])
    if not times:
        raise ValueError("Weather response has no hourly data")
    # Fetcher requests UTC Unix seconds; accept explicit UTC ISO output as well.
    if isinstance(times[0], (int, float)):
        return [datetime.fromtimestamp(t, timezone.utc) for t in times]
    if payload.get("utc_offset_seconds", 0) != 0:
        raise ValueError("Weather must be requested in UTC; refetch with timezone=GMT")
    return [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in times]


def load_weather_files():
    count = 0
    for path in sorted(BRONZE_WEATHER_DIR.glob("*.json")):
        metadata_path = path.with_name(path.stem + ".metadata.json")
        if path.name.endswith(".metadata.json") or not metadata_path.exists():
            continue
        metadata = json.loads(metadata_path.read_bytes())
        source_file = identity(path)
        checksum = file_hash(path)
        if checksum != metadata["sha256"]:
            raise ValueError(f"Weather integrity check failed: {path}")
        with get_conn() as conn:
            if was_loaded(conn, source_file, checksum):
                continue
            payload = json.loads(path.read_bytes())
            instants = weather_instants(payload)
            conn.execute("""
                INSERT INTO bronze.weather_raw
                    (source_file, source_type, fetched_at_utc, start_date, end_date, payload)
                VALUES (%s, %s, %s, %s, %s, %s)
                """, (source_file, metadata["source_type"], datetime.fromisoformat(metadata["fetched_at_utc"]),
                      instants[0].date(), instants[-1].date(), Jsonb(payload)))
            mark_loaded(conn, source_file, checksum, "weather", len(instants))
        count += 1
    logger.info("New weather payloads committed: %s", count)
    return count


def load_trip_zips(limit_parts=None):
    total = 0
    for zip_path in sorted((RAW_DIR / "trips").rglob("*.zip")):
        zip_checksum = file_hash(zip_path)
        with zipfile.ZipFile(zip_path) as archive:
            names = sorted(n for n in archive.namelist()
                           if n.lower().endswith(".csv") and not n.startswith("__MACOSX"))
            if limit_parts is not None:
                logger.info("Smoke load selects first %s of %s parts in %s", limit_parts, len(names), zip_path.name)
                names = names[:limit_parts]
            for name in names:
                source_file = identity(zip_path) + "!/" + name
                checksum = hashlib.sha256((zip_checksum + ":" + name).encode()).hexdigest()
                with get_conn() as conn:
                    if was_loaded(conn, source_file, checksum):
                        continue
                    logger.info("Loading CSV part %s", source_file)
                    inserted = 0
                    batch = []
                    with archive.open(name) as handle:
                        reader = csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig"))
                        missing = set(TRIP_COLS[2:]) - set(reader.fieldnames or [])
                        if missing:
                            raise ValueError(f"{source_file}: missing CSV columns {sorted(missing)}")
                        for number, row in enumerate(reader, start=1):
                            batch.append((source_file, number, *(row.get(col) for col in TRIP_COLS[2:])))
                            if len(batch) >= 10000:
                                inserted += batch_insert(conn, "bronze.trips_raw", TRIP_COLS, batch)
                                batch.clear()
                                if inserted % 100000 == 0:
                                    logger.info("Staged %s rows from %s (commit occurs after the whole part)", inserted, name)
                        inserted += batch_insert(conn, "bronze.trips_raw", TRIP_COLS, batch)
                    mark_loaded(conn, source_file, checksum, "trips", inserted)
                total += inserted
                logger.info("Committed part %s: %s rows", source_file, inserted)
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit-parts", type=int, help="First N CSV parts per ZIP; replay selects the same parts")
    parser.add_argument("--source", choices=["all", "live", "weather", "trips"], default="all")
    args = parser.parse_args()
    if args.limit_parts is not None and args.limit_parts < 1:
        parser.error("--limit-parts must be positive")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.source in ("all", "live"):
        load_gbfs_files()
    if args.source in ("all", "weather"):
        load_weather_files()
    if args.source in ("all", "trips"):
        load_trip_zips(args.limit_parts)


if __name__ == "__main__":
    main()
