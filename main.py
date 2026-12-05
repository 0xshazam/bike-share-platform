"""Choose a SQL file, run it in PostgreSQL, and commit it."""

import argparse
from pathlib import Path

from db import connect


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init-db", "transform"])
    args = parser.parse_args()

    # 1. Choose the SQL file.
    if args.command == "init-db":
        filename = "create_tables.sql"
    else:
        filename = "transformations.sql"

    # 2. Read it, then run it. The connection commits on success, rolls back on error.
    path = Path(__file__).resolve().parent / "sql" / filename
    with connect() as connection:
        connection.execute(path.read_text(encoding="utf-8"))
    print(f"Committed {filename}")
