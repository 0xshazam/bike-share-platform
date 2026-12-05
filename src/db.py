"""Use the existing root db.py connection; no second driver or database URL."""
import json
from psycopg import sql
from psycopg.types.json import Jsonb
from db import connect


def get_conn():
    return connect()


def run_sql_file(path):
    with get_conn() as conn:
        conn.execute(path.read_text(encoding="utf-8"))


def batch_insert(conn, table, columns, rows, conflict_clause="", page_size=5000):
    """Insert parameterized batches and return the actual affected-row count."""
    if not rows:
        return 0
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({}) {}").format(
        sql.Identifier(*table.split(".")),
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        sql.SQL(conflict_clause),  # Fixed clauses from project code, never user input.
    )
    json_indexes = [i for i, name in enumerate(columns) if name in ("payload", "raw_record")]
    affected = 0
    with conn.cursor() as cur:
        for start in range(0, len(rows), page_size):
            values = []
            for row in rows[start:start + page_size]:
                row = list(row)
                for i in json_indexes:
                    row[i] = Jsonb(json.loads(row[i]) if isinstance(row[i], str) else row[i])
                values.append(row)
            cur.executemany(query, values)
            affected += cur.rowcount
    return affected
