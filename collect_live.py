"""Collect ONLY live Citi Bike station data, not trip history or weather.

1. Read the GBFS index to find the live feed URLs.
2. Download station status (bikes/docks), information (names/locations), and regions.
3. Save the original responses under data/raw/gbfs/.
4. Wait until each feed is due, then repeat. Use --once to fetch only one set.

All these URLs belong to ONE source: the live GBFS API.
This script saves files only; loading PostgreSQL is a separate, future step.
"""

import argparse
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import time
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from uuid import uuid4


LOG = logging.getLogger("gbfs")
INDEX_URL = "https://gbfs.citibikenyc.com/gbfs/gbfs.json"
FEEDS = ("gbfs", "station_status", "station_information", "system_regions")


def discover(payload):
    """Read the index's directory of live feed names and URLs."""
    data = payload["data"]
    if "feeds" in data:
        listing = data["feeds"]
    elif "en" in data:
        listing = data["en"]["feeds"]
    else:
        language = next(iter(data))
        listing = data[language]["feeds"]
    feeds = {feed["name"]: feed["url"] for feed in listing if feed["name"] in FEEDS}
    missing = {"station_status", "station_information"} - feeds.keys()
    if missing:
        raise ValueError(f"Missing required feeds: {sorted(missing)}")
    return feeds


def polling_delay(payload, minimum):
    """TTL is the source's refresh interval: never poll faster than that."""
    ttl = float(payload.get("ttl", 60))
    if not 0 <= ttl < float("inf"):
        raise ValueError(f"Invalid feed ttl: {ttl}")
    return max(ttl, minimum)


def atomic_write(path, body):
    """Write to .partial first, so a loader never reads a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".partial")
    with temporary.open("xb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def archive(root, feed, body, metadata):
    """Keep the original bytes compressed, plus a small provenance sidecar."""
    now = datetime.now(timezone.utc)
    folder = root / feed / now.strftime("%Y-%m-%d")
    name = now.strftime("%H%M%S.%fZ") + "-" + uuid4().hex[:8]
    path = folder / (name + ".json.gz")
    # The decompressed bytes equal the received HTTP body; never reserialize JSON.
    atomic_write(path, gzip.compress(body, mtime=0))
    metadata = {
        **metadata,
        "fetched_at_utc": now.isoformat(),
        "body_bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
    }
    atomic_write(folder / (name + ".metadata.json"), json.dumps(metadata).encode())
    return path


def fetch(root, feed, url):
    """Download one live feed and save its bytes before parsing the JSON."""
    request = Request(url, headers={"User-Agent": "BikeShareHackathon/0.1", "Accept-Encoding": "identity"})
    with urlopen(request, timeout=20) as response:
        body = response.read()
        metadata = {
            "requested_url": url,
            "response_url": response.url,
            "http_status": response.status,
            "headers": dict(response.headers),
        }
    path = archive(root, feed, body, metadata)
    payload = json.loads(body)
    LOG.info("saved feed=%s bytes=%s path=%s source_updated=%s", feed, len(body), path, payload.get("last_updated"))
    return payload


def run_cycle(root, feeds, next_fetch, minimum, information_seconds, now):
    """A failed source does not prevent the other sources from being collected."""
    intervals = {
        "gbfs": 3600,
        "station_status": minimum,
        "station_information": information_seconds,
        "system_regions": information_seconds,
    }
    successes = 0
    for feed in FEEDS:
        if feed not in feeds or now < next_fetch.get(feed, 0):
            continue
        try:
            payload = fetch(root, feed, feeds[feed])
            if feed == "gbfs":
                feeds.update(discover(payload))
            delay = polling_delay(payload, intervals[feed])
            successes += 1
        except Exception:
            LOG.exception("fetch_failed feed=%s; will retry", feed)
            delay = 30
        next_fetch[feed] = time.monotonic() + delay
    return successes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Fetch index and each feed once; nonzero exit on failure")
    parser.add_argument("--raw-dir", type=Path, default=Path(os.getenv("GBFS_RAW_DIR", "data/raw/gbfs")))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    minimum = max(1, float(os.getenv("GBFS_MIN_POLL_SECONDS", "30")))
    information_seconds = max(minimum, float(os.getenv("GBFS_INFORMATION_SECONDS", "900")))

    # Start with the index URL; the first cycle discovers the other feed URLs.
    feeds = {"gbfs": os.getenv("GBFS_INDEX_URL", INDEX_URL)}
    next_fetch = {}
    while True:
        successes = run_cycle(args.raw_dir, feeds, next_fetch, minimum, information_seconds, time.monotonic())
        if args.once:
            return 0 if successes == len(feeds) else 1
        time.sleep(1)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Collector stopped.")
