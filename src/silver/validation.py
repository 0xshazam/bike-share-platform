"""Pure validation inherited from Yassine, with explicit DST and offline-state rules."""
import pandas as pd
from src.config import NYC_LAT_MAX, NYC_LAT_MIN, NYC_LON_MAX, NYC_LON_MIN, NYC_TIMEZONE

MIN_TRIP_SEC = 60
MAX_TRIP_SEC = 86400
MIN_VALID_EPOCH = 1767225600


def validate_and_clean_trips(df):
    if df.empty:
        return df.copy(), df.copy()
    work = df.copy()
    reasons = pd.Series("", index=work.index, dtype="object")

    def reject(mask, reason):
        reasons.loc[mask & reasons.eq("")] = reason

    missing = work["ride_id"].isna() | work["ride_id"].astype(str).str.strip().eq("")
    reject(missing, "missing_ride_id")
    reject(~missing & work.duplicated("ride_id"), "duplicate_ride_id")
    reject(work["start_station_id"].isna() | work["end_station_id"].isna()
           | work["start_station_id"].astype(str).str.strip().eq("")
           | work["end_station_id"].astype(str).str.strip().eq(""), "missing_station_id")

    started_ny = pd.to_datetime(work["started_at"], format="mixed", errors="coerce")
    ended_ny = pd.to_datetime(work["ended_at"], format="mixed", errors="coerce")
    # CSV has no offset. Do not guess the repeated autumn hour or shift spring times.
    started_utc = started_ny.dt.tz_localize(NYC_TIMEZONE, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    ended_utc = ended_ny.dt.tz_localize(NYC_TIMEZONE, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    reject(started_ny.isna() | ended_ny.isna(), "invalid_timestamps")
    reject(started_utc.isna() | ended_utc.isna(), "ambiguous_or_nonexistent_local_time")
    duration = (ended_utc - started_utc).dt.total_seconds()
    reject(duration <= 0, "invalid_timestamps")
    # Analytical inclusion policy, not a claim that every short/long ride is corrupt.
    reject((duration < MIN_TRIP_SEC) | (duration > MAX_TRIP_SEC), "outlier_duration")

    for name, low, high in (("start_lat", NYC_LAT_MIN, NYC_LAT_MAX),
                            ("end_lat", NYC_LAT_MIN, NYC_LAT_MAX),
                            ("start_lng", NYC_LON_MIN, NYC_LON_MAX),
                            ("end_lng", NYC_LON_MIN, NYC_LON_MAX)):
        reject(~pd.to_numeric(work[name], errors="coerce").between(low, high), "invalid_coordinates")
    reject(~work["rideable_type"].isin(["classic_bike", "electric_bike"]), "unknown_rideable_type")
    reject(~work["member_casual"].isin(["member", "casual"]), "unknown_rider_type")

    valid = work.loc[reasons.eq("")].copy()
    quarantine = work.loc[reasons.ne("")].copy()
    quarantine["quarantine_reason"] = reasons.loc[quarantine.index]
    if not valid.empty:
        valid["started_at_ny"] = started_ny.loc[valid.index]
        valid["start_hour_ny"] = started_ny.loc[valid.index].dt.floor("h")
        valid["started_at_utc"] = started_utc.loc[valid.index]
        valid["ended_at_utc"] = ended_utc.loc[valid.index]
        valid["start_hour_utc"] = started_utc.loc[valid.index].dt.floor("h")
        valid["duration_sec"] = duration.loc[valid.index].astype(int)
        valid["start_station_code"] = valid["start_station_id"].astype(str).str.strip()
        valid["end_station_code"] = valid["end_station_id"].astype(str).str.strip()
    return valid, quarantine


def validate_gbfs_status(df):
    if df.empty:
        return df.copy(), df.copy()
    work = df.copy()
    reasons = pd.Series("", index=work.index, dtype="object")

    def reject(mask, reason):
        reasons.loc[mask & reasons.eq("")] = reason

    for name in ("is_installed", "is_renting", "is_returning"):
        work[name] = pd.to_numeric(work[name], errors="coerce")
        reject(~work[name].isin([0, 1]), "invalid_operating_flag")
    for name in ("num_bikes_available", "num_docks_available", "num_ebikes_available",
                 "num_bikes_disabled", "num_docks_disabled"):
        if name not in work:
            work[name] = 0
        work[name] = pd.to_numeric(work[name], errors="coerce")
        reject(work[name].isna() | (work[name] < 0) | (work[name] % 1 != 0), "negative_or_invalid_counts")
    reject(work["num_ebikes_available"] > work["num_bikes_available"], "inconsistent_bike_counts")
    epoch = pd.to_numeric(work["last_reported"], errors="coerce")
    reported = pd.to_datetime(epoch, unit="s", utc=True, errors="coerce")
    bad_epoch = reported.isna() | (epoch < MIN_VALID_EPOCH)
    # Uninstalled stations are real operational states; their sentinel epoch can be null.
    reject(bad_epoch & work["is_installed"].eq(1), "stale_or_invalid_epoch")
    work["last_reported_utc"] = reported.mask(bad_epoch)
    valid = work.loc[reasons.eq("")].copy()
    quarantine = df.loc[reasons.ne("")].copy()
    quarantine["quarantine_reason"] = reasons.loc[quarantine.index]
    if not valid.empty:
        valid["num_classic_available"] = valid["num_bikes_available"] - valid["num_ebikes_available"]
    return valid, quarantine
