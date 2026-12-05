# Build in small steps

## 1. Starter environment (this change)

- Direct Python files, Compose, .env example, and two SQL entry points.
- PostgreSQL with persistent storage and a readiness check.
- Setup and SQL commands so both teammates can use the same environment.
- Existing live collector available separately.

## 2. PostgreSQL and one real load (next)

1. Fetch one real live snapshot and inspect fields/types.
2. Agree one row's meaning and its unique key; add its table to create_tables.sql.
3. Write a straightforward Python loader with source path/checksum, fetch time,
   row counts, and a transaction. Keep raw files untouched.
4. Load once, query the result, rerun the same file, and prove no duplicate growth.
5. Simulate a failed load and verify there is no partial committed data.

## 3. Divide the remaining work

Yasser: infrastructure, PostgreSQL setup, live collection and the first live load.

Teammate: trip-history and weather fetching/loading, transformations, station
matching, time handling, analytical checks and metrics. Source access instructions
are in the README. Both agree table names and columns before dependent code.

## 4. Demonstrate evidence

Show working startup, raw provenance, freshness, successful row counts and safe
replay. Add analytical results as they become available. Choose any dashboard
framework only after the database pipeline works.

Do not claim collection, ingestion, mapping coverage, or KPIs before verifying
them with real data. Protect a final rehearsal window and state limitations.
