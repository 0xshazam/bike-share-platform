"""Small command runner: set up tables, load archives, transform, or inspect results."""

import argparse
import logging
import time
from pathlib import Path

from db import connect


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init-db", "load", "transform", "transform-batch", "refresh-live", "live-board"])
    parser.add_argument("--watch", action="store_true", help="Repeat refresh-live every 60 seconds; Ctrl+C stops")
    args = parser.parse_args()
    if args.watch and args.command != "refresh-live":
        parser.error("--watch is only for refresh-live")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.command == "init-db":
        with connect() as connection:
            for filename in ("create_tables.sql", "transformations.sql"):
                path = Path(__file__).resolve().parent / "sql" / filename
                connection.execute(path.read_text(encoding="utf-8"))
        print("Committed Bronze/Silver tables and Gold views")
    elif args.command == "load":
        from src.bronze.loader import load_gbfs_files, load_weather_files, load_trip_zips
        load_gbfs_files()
        load_weather_files()
        load_trip_zips()
        print("Completed local archive loading")
    elif args.command == "transform-batch":
        from src.silver.transform import transform_weather, transform_trips
        transform_weather()
        transform_trips()
    elif args.command in ("transform", "refresh-live"):
        from src.bronze.loader import load_gbfs_files
        from src.silver.transform import main as transform, transform_stations, transform_station_status
        from src.gold.build_marts import main as build_marts
        if args.command == "refresh-live":
            try:
                while True:
                    load_gbfs_files()
                    transform_station_status(transform_stations())
                    if not args.watch:
                        break
                    time.sleep(60)
            except KeyboardInterrupt:
                print("Live database refresh stopped.")
        else:
            transform()
            build_marts()
    elif args.command == "live-board":
        with connect() as connection:
            result = connection.execute("""SELECT station_code, station_name, state, num_bikes_available,
                num_docks_available, minutes_in_state FROM gold.mart_live_board
                ORDER BY state, station_code LIMIT 20""")
            for row in result:
                print(*row, sep=" | ")
