# Current data contract

## Implemented boundary

create_tables.sql creates two empty schemas:

| Schema | Owner | Purpose |
|---|---|---|
| staging | Source owner: Yasser for live, teammate for trips/weather | Source records loaded by Python |
| analytics | Teammate | SQL views/tables for operational answers |

No table interface has been finalized and no ingestion has been implemented.
Next: inspect one real sample together and add its source table.
The collector's on-disk archive is the source for the first live load.

## Decisions before each loader

- Grain: what exactly does one row represent?
- Key: how can we replay a file without duplicating its records?
- Retain source filename, checksum and collection time for traceability.
- Use a transaction; do not mark a file successful before its rows commit.
- Log input/inserted/rejected counts and reasons; never silently discard rows.

## Bike-share pitfalls to validate

- Live station_id and trip station IDs may differ. Inspect whether live short_name
  links them; preserve IDs as strings and measure mapping coverage.
- Keep fetch time and station last_reported separately. Repeated observations of
  an unchanged report help measure coverage; they do not prove fresh source data.
- Store known instants in UTC; derive analysis hours in America/New_York.
  Trip CSV local times need an explicit daylight-saving-time policy.
- Disabled inventory and stale/offline stations differ from active empty/full
  stations. Do not claim exact outage start times before collection.
- Monthly zip files may contain multiple CSV parts; process them in bounded memory.
- Estimated unmet trips are a heuristic, not a measured number of lost trips.

History: gs://dbtaquila_bikeshare_history/; access remains unverified.
Trip/weather table shapes will be agreed after inspecting real samples.
