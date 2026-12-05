"""Unit tests for Silver layer validation and quarantine rules."""

import pandas as pd

from src.silver.validation import validate_and_clean_trips, validate_gbfs_status


def _base_trip(**overrides):
    row = {
        "ride_id": "R1",
        "rideable_type": "classic_bike",
        "started_at": "2026-04-06 18:55:38.804",
        "ended_at": "2026-04-06 19:04:03.989",
        "start_station_id": "7293.10",
        "end_station_id": "7456.03",
        "start_lat": "40.7814",
        "start_lng": "-73.9559",
        "end_lat": "40.7892",
        "end_lng": "-73.9395",
        "member_casual": "member",
    }
    row.update(overrides)
    return row


def test_trips_validation_and_quarantine():
    df = pd.DataFrame([
        _base_trip(ride_id="VALID_1"),
        _base_trip(ride_id="VALID_1"),  # duplicate
        _base_trip(ride_id=""),  # missing ride_id
        _base_trip(ride_id="NO_END_STATION", end_station_id=None),
        _base_trip(ride_id="BAD_TS", started_at="2026-04-06 19:10:00", ended_at="2026-04-06 19:05:00"),
        _base_trip(ride_id="TOO_SHORT", started_at="2026-04-06 19:00:00", ended_at="2026-04-06 19:00:30"),
        _base_trip(ride_id="BAD_COORDS", start_lat="0.0", start_lng="0.0"),
    ])

    valid_df, q_df = validate_and_clean_trips(df)

    assert list(valid_df["ride_id"]) == ["VALID_1"]
    assert valid_df["duration_sec"].iloc[0] == 505
    assert str(valid_df["started_at_utc"].dt.tz) == "UTC"

    reasons = set(q_df["quarantine_reason"])
    assert reasons == {
        "duplicate_ride_id",
        "missing_ride_id",
        "missing_station_id",
        "invalid_timestamps",
        "outlier_duration",
        "invalid_coordinates",
    }


def test_gbfs_status_validation_and_quarantine():
    df = pd.DataFrame([
        {
            "station_code": "6560.01",
            "is_installed": 1,
            "is_renting": 1,
            "is_returning": 1,
            "last_reported": 1796470106,
            "num_bikes_available": 10,
            "num_ebikes_available": 4,
            "num_docks_available": 20,
        },
        {
            "station_code": "4025.02",
            "is_installed": 0,
            "is_renting": 0,
            "is_returning": 0,
            "last_reported": 86400,
            "num_bikes_available": 0,
            "num_ebikes_available": 0,
            "num_docks_available": 0,
        },
        {
            "station_code": "9999.99",
            "is_installed": 1,
            "is_renting": 1,
            "is_returning": 1,
            "last_reported": 86400,
            "num_bikes_available": 5,
            "num_ebikes_available": 1,
            "num_docks_available": 5,
        },
    ])

    valid_df, q_df = validate_gbfs_status(df)
    assert list(valid_df["station_code"]) == ["6560.01", "4025.02"]
    assert valid_df["num_classic_available"].iloc[0] == 6
    assert pd.isna(valid_df.loc[valid_df["station_code"] == "4025.02", "last_reported_utc"]).all()
    assert set(q_df["quarantine_reason"]) == {"stale_or_invalid_epoch"}


def test_trip_dst_times_are_quarantined_instead_of_guessed():
    frame = pd.DataFrame([
        _base_trip(ride_id="FALL", started_at="2026-11-01 01:10:00", ended_at="2026-11-01 01:20:00"),
        _base_trip(ride_id="SPRING", started_at="2026-03-08 02:10:00", ended_at="2026-03-08 03:20:00"),
    ])
    valid, quarantine = validate_and_clean_trips(frame)
    assert valid.empty
    assert set(quarantine["quarantine_reason"]) == {"ambiguous_or_nonexistent_local_time"}


def test_optional_ebike_count_and_invalid_flags():
    frame = pd.DataFrame([
        {"station_code": "A", "is_installed": 1, "is_renting": 1, "is_returning": 1,
         "last_reported": 1796470106, "num_bikes_available": 3, "num_docks_available": 5},
        {"station_code": "B", "is_installed": "bad", "is_renting": 1, "is_returning": 1,
         "last_reported": 1796470106, "num_bikes_available": 3, "num_docks_available": 5},
    ])
    valid, quarantine = validate_gbfs_status(frame)
    assert valid.iloc[0]["num_ebikes_available"] == 0
    assert quarantine.iloc[0]["quarantine_reason"] == "invalid_operating_flag"
