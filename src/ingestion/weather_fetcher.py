"""Fetch original Open-Meteo bodies in UTC; loading is a separate command."""
import argparse
import hashlib
import json
import logging
from datetime import datetime, timezone
from uuid import uuid4

import requests
from collect_live import atomic_write
from src.config import BRONZE_WEATHER_DIR, NYC_LAT, NYC_LON

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY_VARS = "temperature_2m,precipitation,rain,wind_speed_10m,weather_code"
logger = logging.getLogger(__name__)


def fetch_weather(source_type, extra):
    url = ARCHIVE_URL if source_type == "archive" else FORECAST_URL
    response = requests.get(url, params={
        "latitude": NYC_LAT, "longitude": NYC_LON, "hourly": HOURLY_VARS,
        "timezone": "GMT", "timeformat": "unixtime", **extra,
    }, timeout=60)
    response.raise_for_status()
    fetched_at = datetime.now(timezone.utc)
    name = source_type + "_" + fetched_at.strftime("%Y%m%dT%H%M%S.%fZ") + "_" + uuid4().hex[:8]
    path = BRONZE_WEATHER_DIR / (name + ".json")
    atomic_write(path, response.content)
    atomic_write(path.with_name(name + ".metadata.json"), json.dumps({
        "source_type": source_type, "fetched_at_utc": fetched_at.isoformat(),
        "source_url": response.url, "sha256": hashlib.sha256(response.content).hexdigest(),
    }).encode())
    payload = json.loads(response.content)
    logger.info("Saved %s weather: %s hours -> %s", source_type, len(payload["hourly"]["time"]), path)
    return path


def fetch_archive(start_date, end_date):
    return fetch_weather("archive", {"start_date": start_date, "end_date": end_date})


def fetch_forecast(days=2):
    return fetch_weather("forecast", {"past_days": 1, "forecast_days": days})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", default="2026-01-01")
    parser.add_argument("--end-date", default="2026-10-31")
    parser.add_argument("--forecast-only", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not args.forecast_only:
        fetch_archive(args.start_date, args.end_date)
    fetch_forecast()


if __name__ == "__main__":
    main()
