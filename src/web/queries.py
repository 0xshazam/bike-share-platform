"""Whitelisted read-only dashboard queries. Mission results come from Gold."""
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from psycopg.rows import dict_row
from db import connect
from src.config import RAW_DIR, ROOT_DIR

_cache = {}
_cache_lock = threading.Lock()


def cached(key, seconds, build):
    with _cache_lock:
        entry = _cache.get(key)
        if entry and entry[0] > time.monotonic():
            return entry[1]
    result = build()
    result["generated_at"] = datetime.now(timezone.utc).isoformat()
    with _cache_lock:
        if len(_cache) > 100:
            _cache.clear()
        _cache[key] = (time.monotonic() + seconds, result)
    return result


def rows(statement, params=None):
    with connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '15s'")
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(statement, params)
            return cur.fetchall()


def history():
    def build():
        monthly = rows("SELECT * FROM gold.mart_usage_monthly ORDER BY year,month")
        period = rows("""SELECT MIN(started_at_ny) AS starts, MAX(started_at_ny) AS ends
                         FROM gold.fact_trips""")[0]
        parts = rows("SELECT source_file,row_count FROM bronze.loaded_files WHERE source_type='trips'")
        pending = rows("SELECT COUNT(*) AS count FROM bronze.trips_raw WHERE silver_processed_at IS NULL")[0]["count"]
        total_parts = 0
        archives = []
        for path in (RAW_DIR / "trips").rglob("*.zip"):
            try:
                with zipfile.ZipFile(path) as archive:
                    count = sum(name.lower().endswith(".csv") and not name.startswith("__MACOSX")
                                for name in archive.namelist())
                total_parts += count
                prefix = path.resolve().relative_to(ROOT_DIR).as_posix() + "!/"
                loaded = sum(part["source_file"].startswith(prefix) for part in parts)
                archives.append({"name": path.name, "loaded": loaded, "available": count})
            except (ValueError, OSError, zipfile.BadZipFile):
                continue
        accepted = sum(row["total_trips"] for row in monthly)
        ebikes = sum(row["ebike_trips"] for row in monthly)
        return {
            "monthly": monthly, "period": period, "accepted": accepted, "ebikes": ebikes,
            "ebike_share": 100 * ebikes / accepted if accepted else None,
            "parts_loaded": len(parts), "parts_available": total_parts, "archives": archives,
            "pending_rows": pending,
            "complete": total_parts > 0 and len(parts) == total_parts and pending == 0,
        }
    return cached(("history",), 90, build)


def overview():
    def build():
        states = rows("SELECT state,COUNT(*) AS count FROM gold.mart_live_board GROUP BY state")
        live = rows("""SELECT COUNT(*) AS stations, SUM(num_bikes_available) AS bikes,
            SUM(num_docks_available) AS docks, MAX(fetched_at_utc) AS last_collected
            FROM gold.mart_live_board""")[0]
        sources = rows("""SELECT feed_name,MAX(fetched_at_utc) AS last_collected,
            MAX(last_updated) AS source_updated,COUNT(*) AS snapshots
            FROM bronze.gbfs_snapshots_raw GROUP BY feed_name""")
        weather = rows("""SELECT COUNT(*) AS hours,MAX(source_fetched_at) AS last_collected
                          FROM silver.weather_hourly""")[0]
        quarantine = rows("""SELECT quarantine_reason,COUNT(*) AS count
                             FROM silver.quarantine_trips GROUP BY 1 ORDER BY 2 DESC""")
        observations = rows("SELECT COUNT(*) AS count FROM silver.station_status")[0]["count"]
        return {"live": live, "states": states, "sources": sources, "weather": weather,
                "history": history(), "quarantine": quarantine, "observations": observations}
    return cached(("overview",), 15, build)


def live_board(state="", search="", page=0):
    def build():
        records = rows("""
            SELECT station_code,station_name,state,num_bikes_available,num_docks_available,
                   minutes_in_state,fetched_at_utc,last_reported_utc,source_age_seconds,
                   COUNT(*) OVER() AS filtered_count
            FROM gold.mart_live_board
            WHERE (%s='' OR state=%s)
              AND (%s='' OR station_name ILIKE %s OR station_code ILIKE %s)
            ORDER BY CASE state WHEN 'EMPTY' THEN 0 WHEN 'FULL' THEN 1 WHEN 'UNAVAILABLE' THEN 2
                     WHEN 'OFFLINE' THEN 3 WHEN 'STALE' THEN 4 ELSE 5 END, station_name
            LIMIT 50 OFFSET %s
            """, (state, state, search, "%"+search+"%", "%"+search+"%", page*50))
        return {"rows": records, "page": page, "total": records[0]["filtered_count"] if records else 0}
    return cached(("live", state, search, page), 10, build)


def demand(day, hour):
    def build():
        hourly = rows("""SELECT hour_of_day,COUNT(*) AS count FROM gold.fact_trips
                        WHERE day_of_week=%s GROUP BY 1 ORDER BY 1""", (day,))
        stations = rows("""SELECT station_code,station_name,avg_departures_per_hour,observed_days
            FROM gold.mart_demand_by_station_hour WHERE day_of_week=%s AND hour_of_day=%s
            ORDER BY avg_departures_per_hour DESC,station_code LIMIT 10""", (day, hour))
        routes = cached(("routes",), 120, lambda: {"rows": rows("""
            SELECT start_station_name,end_station_name,total_trips,avg_duration_min
            FROM gold.mart_busiest_routes ORDER BY total_trips DESC LIMIT 8""")})["rows"]
        rain = rows("""SELECT is_rain,avg_trips_per_hour,observed_hours
                     FROM gold.mart_weather_impact WHERE day_of_week=%s AND hour_of_day=%s
                     ORDER BY is_rain""", (day, hour))
        return {"hourly": hourly, "stations": stations, "routes": routes, "rain": rain,
                "day": day, "hour": hour, "history": history()}
    return cached(("demand", day, hour), 90, build)


def losses():
    def build():
        summary = rows("""SELECT SUM(estimated_lost_trips) AS estimated,
            COALESCE(SUM(empty_minutes),0) AS empty_minutes,
            COUNT(*) FILTER(WHERE expected_hourly_demand IS NULL) AS missing_baseline_hours,
            COUNT(DISTINCT station_code) AS stations
            FROM gold.mart_lost_trips_today""")[0]
        ranking = rows("""SELECT station_code,station_name,SUM(empty_minutes) AS empty_minutes,
            SUM(estimated_lost_trips) AS estimated,
            COUNT(*) FILTER(WHERE expected_hourly_demand IS NULL) AS missing_baseline_hours
            FROM gold.mart_lost_trips_today GROUP BY 1,2
            ORDER BY estimated DESC NULLS LAST,empty_minutes DESC LIMIT 30""")
        return {"summary": summary, "rows": ranking, "history": history()}
    return cached(("loss",), 30, build)


def usage():
    return cached(("usage",), 90, lambda: {"history": history()})


def invalidate(live_only=False):
    with _cache_lock:
        if live_only:
            for key in list(_cache):
                if key[0] in ("overview", "live", "loss"):
                    del _cache[key]
        else:
            _cache.clear()
