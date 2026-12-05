"""Centralized configuration loaded from environment variables."""

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env", override=False)
DATA_DIR = ROOT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
BRONZE_GBFS_DIR = RAW_DIR / "gbfs"
BRONZE_WEATHER_DIR = RAW_DIR / "weather"
SQL_DIR = ROOT_DIR / "sql"

GCS_BUCKET_NAME = os.getenv("GCS_BUCKET_NAME", os.getenv("GCS_HISTORY_BUCKET", "gs://dbtaquila-bikeshare-history/")).removeprefix("gs://").rstrip("/")
GOOGLE_APPLICATION_CREDENTIALS = os.getenv(
    "GOOGLE_APPLICATION_CREDENTIALS", str(ROOT_DIR / "secrets" / "gcs-key.json")
)

GBFS_INDEX_URL = os.getenv(
    "GBFS_INDEX_URL", "https://gbfs.citibikenyc.com/gbfs/gbfs.json"
)
NYC_LAT = float(os.getenv("NYC_LAT", "40.7128"))
NYC_LON = float(os.getenv("NYC_LON", "-74.0060"))
NYC_TIMEZONE = os.getenv("NYC_TIMEZONE", "America/New_York")

# NYC bounding box (generous enough for all 5 boroughs, excludes outlier 0/0 coords)
NYC_LAT_MIN, NYC_LAT_MAX = 40.45, 40.95
NYC_LON_MIN, NYC_LON_MAX = -74.30, -73.65
NYC_REGION_IDS = {"71", "185"}  # NYC District + Bronx
