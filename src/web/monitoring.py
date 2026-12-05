"""Health evaluation and Prometheus text metrics, without extra services."""
from datetime import datetime, timezone
import json
import threading
import time
from psycopg.rows import dict_row
import psycopg
from db import connect
from src.config import RAW_DIR

_CACHE = None
_LOCK = threading.Lock()
LIMITS = {"live_age_seconds": 180, "loader_lag_seconds": 120,
          "forecast_age_seconds": 7200, "quarantine_warning_percent": 1.0}


def instant(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def seconds_since(value, now):
    value = instant(value)
    return max(0, int((now-value).total_seconds())) if value else None


def latest_archive():
    candidates = (RAW_DIR / "gbfs/station_status").rglob("*.metadata.json")
    path = max(candidates, default=None)
    if path is None:
        return None
    try:
        body = path.with_name(path.name.replace(".metadata.json", ".json.gz"))
        return json.loads(path.read_bytes()).get("fetched_at_utc") if body.exists() else None
    except (ValueError, OSError):
        return None


def readiness(initialized):
    """A fast, uncached DB check; historical bootstrap need not be finished."""
    result = {"database_up": False, "schema_ready": False, "ready": False}
    try:
        with connect(timeout=3) as conn:
            conn.execute("SET LOCAL statement_timeout='2s'")
            row = conn.execute("""SELECT to_regclass('bronze.loaded_files') IS NOT NULL
                                  AND to_regclass('silver.station_status') IS NOT NULL
                                  AND to_regclass('gold.mart_live_board') IS NOT NULL""").fetchone()
            result.update(database_up=True, schema_ready=bool(row[0]))
    except (psycopg.Error, KeyError, ValueError):
        pass
    result["ready"] = bool(initialized and result["database_up"] and result["schema_ready"])
    return result


def database_probe():
    global _CACHE
    with _LOCK:
        if _CACHE and _CACHE[0] > time.monotonic():
            return _CACHE[1].copy()
    result = {"up": False, "schema_ready": False}
    try:
        with connect(timeout=3) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout='3s'")
            exists = conn.execute("""SELECT to_regclass('bronze.loaded_files') IS NOT NULL
                AND to_regclass('silver.station_status') IS NOT NULL
                AND to_regclass('silver.trips') IS NOT NULL""").fetchone()[0]
            result.update(up=True, schema_ready=bool(exists))
            if exists:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("""SELECT
                        (SELECT MAX(fetched_at_utc) FROM bronze.gbfs_snapshots_raw WHERE feed_name='station_status') AS bronze_at,
                        (SELECT MAX(fetched_at_utc) FROM silver.station_status) AS live_at,
                        (SELECT MAX(fetched_at_utc) FROM bronze.weather_raw WHERE source_type='forecast'
                         AND silver_processed_at IS NOT NULL) AS forecast_at,
                        (SELECT COUNT(*) FROM silver.trips) AS accepted,
                        (SELECT COUNT(*) FROM silver.quarantine_trips) AS quarantined,
                        (SELECT COUNT(*) FROM bronze.trips_raw WHERE silver_processed_at IS NULL) AS pending,
                        (SELECT COALESCE(SUM(row_count),0) FROM bronze.loaded_files WHERE source_type='trips') AS raw_trips""")
                    result.update(cur.fetchone())
    except (psycopg.Error, KeyError, ValueError):
        # Never expose a DSN, password, or raw database exception.
        result = {"up": False, "schema_ready": False}
    with _LOCK:
        _CACHE = (time.monotonic()+10, result.copy())
    return result


def evaluate(runtime, probe, archive_at, now=None):
    """Pure alert rules: operating the app is different from receiving fresh data."""
    now = now or datetime.now(timezone.utc)
    initialized = runtime.get("database_ready", False)
    uptime = seconds_since(runtime.get("started_at"), now) or 0
    starting = runtime.get("phase") in ("starting", "initializing") and not initialized
    ages = {name: seconds_since(value, now) for name, value in {
        "archive": archive_at, "bronze": probe.get("bronze_at"),
        "live": probe.get("live_at"), "forecast": probe.get("forecast_at")}.items()}
    processed = probe.get("accepted", 0)+probe.get("quarantined", 0)
    rejected_pct = 100*probe.get("quarantined", 0)/processed if processed else None
    lag = None
    if archive_at and probe.get("live_at"):
        lag = max(0, int((instant(archive_at)-instant(probe["live_at"])).total_seconds()))
    alerts = []

    def alert(code, severity, title, detail):
        alerts.append({"code": code, "severity": severity, "title": title, "detail": detail})

    if not probe.get("up"):
        alert("DATABASE_UNAVAILABLE", "critical", "PostgreSQL is unavailable",
              "The page can stay online while database queries fail. Check the db container.")
    elif not probe.get("schema_ready"):
        alert("SCHEMA_NOT_READY", "info" if starting else "critical", "Database schema is not ready",
              "Wait for initialization or retry it from Pipeline activity.")
    if initialized and probe.get("schema_ready"):
        enabled = runtime.get("collector_enabled", False)
        if not enabled:
            alert("COLLECTION_PAUSED", "info", "Live collection is paused",
                  "Start live collection to receive new snapshots; existing data remains available.")
        elif not runtime.get("collector_running") and uptime >= 30:
            alert("COLLECTOR_STOPPED", "critical", "Collector is not running",
                  "Collection is enabled but the child process is absent; automatic restart is attempted.")
        for name, title in [("archive", "Live source archive"), ("live", "Live database model")]:
            if ages[name] is None:
                alert("NO_"+name.upper(), "warning", title+" has no observations",
                      "Check collection, station information, and the live worker.")
            elif ages[name] > LIMITS["live_age_seconds"]:
                alert(name.upper()+"_STALE", "critical" if enabled else "warning", title+" is delayed",
                      str(ages[name])+" seconds old; target is at most 180 seconds.")
        if lag is not None and lag > LIMITS["loader_lag_seconds"]:
            alert("LOADER_LAG", "warning", "Files are ahead of the live model",
                  str(lag)+" seconds between latest archived and transformed observations.")
        if ages["forecast"] is None or ages["forecast"] > LIMITS["forecast_age_seconds"]:
            alert("FORECAST_LATE", "warning", "Forecast is missing or delayed",
                  "Forecast refresh is hourly; investigate when its processed response is over two hours old.")
        if runtime.get("live_error"):
            alert("LIVE_REFRESH_FAILED", "warning", "A live refresh failed",
                  "The worker retries automatically. Check Pipeline activity for the current error.")
        if probe.get("pending", 0):
            alert("PENDING_TRIPS", "info" if runtime.get("job") else "warning",
                  "Trip rows are waiting for transformation", str(probe["pending"])+" rows remain in Bronze.")
        if rejected_pct is not None and rejected_pct > LIMITS["quarantine_warning_percent"]:
            alert("QUARANTINE_SHARE", "warning", "Quarantine share needs review",
                  f"{rejected_pct:.2f}% of processed trips. These include analytical exclusions, not only corrupt records.")
    if (runtime.get("last_job") or {}).get("result") == "error":
        alert("LAST_JOB_FAILED", "warning", "The last batch job failed",
              "Inspect its failed step and retry after fixing the cause.")
    status = "critical" if any(a["severity"]=="critical" for a in alerts) else (
        "warning" if any(a["severity"]=="warning" for a in alerts) else (
        "initializing" if starting else "paused" if not runtime.get("collector_enabled") else "healthy"))
    return {"status": status, "alerts": alerts, "ages": ages, "loader_lag_seconds": lag,
            "quarantine_percent": rejected_pct, "database": probe, "limits": LIMITS,
            "collector_running": runtime.get("collector_running", False),
            "collector_enabled": runtime.get("collector_enabled", False),
            "counters": runtime.get("counters", {}), "uptime_seconds": uptime,
            "checked_at": now.isoformat()}


def snapshot(runtime):
    return evaluate(runtime.snapshot(), database_probe(), latest_archive())


def metrics(report):
    """Prometheus 0.0.4 text; only fixed metric/label names, no credentials or logs."""
    lines = []
    def metric(name, help_text, value, kind="gauge", labels=""):
        if value is None:
            return
        lines.extend(["# HELP "+name+" "+help_text, "# TYPE "+name+" "+kind,
                      name+labels+" "+str(float(value))])
    db = report["database"]
    metric("bikeshare_app_up", "Dashboard HTTP process is responding.", 1)
    metric("bikeshare_database_up", "PostgreSQL monitoring query succeeded.", bool(db.get("up")))
    metric("bikeshare_schema_ready", "Required source and model tables exist.", bool(db.get("schema_ready")))
    metric("bikeshare_collector_running", "Collector child process is running.", report["collector_running"])
    metric("bikeshare_collector_enabled", "Collection is enabled by the operator.", report["collector_enabled"])
    metric("bikeshare_uptime_seconds", "Current app process uptime.", report["uptime_seconds"])
    for source in ("archive", "bronze", "live", "forecast"):
        metric("bikeshare_"+source+"_age_seconds", "Age of the latest "+source+" observation.", report["ages"][source])
    metric("bikeshare_loader_lag_seconds", "Latest archived minus transformed live observation.", report["loader_lag_seconds"])
    metric("bikeshare_trip_rows_accepted", "Accepted historical trip rows.", db.get("accepted"))
    metric("bikeshare_trip_rows_quarantined", "Historical rows retained for quality or policy review.", db.get("quarantined"))
    metric("bikeshare_trip_rows_pending", "Bronze trip rows not yet transformed.", db.get("pending"))
    metric("bikeshare_quarantine_percent", "Quarantine share of processed trip rows.", report["quarantine_percent"])
    for key, name in [("jobs_completed","batch_jobs_completed"),("jobs_failed","batch_jobs_failed"),
                      ("live_refresh_failures","live_refresh_failures"),("collector_starts","collector_starts")]:
        metric("bikeshare_"+name+"_total", "Events since the current app process started.",
               report["counters"].get(key,0), "counter")
    for severity in ("critical","warning","info"):
        name="bikeshare_active_alerts"
        if severity=="critical":
            lines.extend(["# HELP "+name+" Currently active evaluated alerts.", "# TYPE "+name+" gauge"])
        lines.append(name+'{severity="'+severity+'"} '+str(sum(a["severity"]==severity for a in report["alerts"])))
    return "\n".join(lines)+"\n"
