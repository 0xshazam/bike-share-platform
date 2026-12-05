-- Adapted from Yassine's Gold views. Calculations use observed coverage, not assumed uptime.
CREATE SCHEMA IF NOT EXISTS gold;

CREATE OR REPLACE VIEW gold.dim_station AS
SELECT station_code, gbfs_station_id, name AS station_name, lat, lon, capacity,
       region_id, is_active_gbfs, updated_at_utc
FROM silver.stations;

-- One weather row per UTC hour; archive takes precedence over forecast where both exist.
CREATE OR REPLACE VIEW gold.dim_weather_hour AS
SELECT DISTINCT ON (hour_utc)
       hour_ny, hour_utc, EXTRACT(YEAR FROM hour_ny)::INT AS year,
       EXTRACT(MONTH FROM hour_ny)::INT AS month,
       EXTRACT(DOW FROM hour_ny)::INT AS day_of_week,
       EXTRACT(HOUR FROM hour_ny)::INT AS hour_of_day,
       temperature_c, precipitation_mm, rain_mm, wind_speed_kmh, weather_code,
       is_rain, source_type
FROM silver.weather_hourly
ORDER BY hour_utc, (source_type='archive') DESC, source_fetched_at DESC;

CREATE OR REPLACE VIEW gold.fact_trips AS
SELECT ride_id, rideable_type, member_casual, started_at_utc, ended_at_utc,
       started_at_ny, start_hour_ny, duration_sec, start_station_code, end_station_code,
       EXTRACT(YEAR FROM started_at_ny)::INT AS year,
       EXTRACT(MONTH FROM started_at_ny)::INT AS month,
       EXTRACT(DOW FROM started_at_ny)::INT AS day_of_week,
       EXTRACT(HOUR FROM started_at_ny)::INT AS hour_of_day, start_hour_utc
FROM silver.trips;

CREATE OR REPLACE VIEW gold.fact_station_status AS
SELECT station_code, last_reported_utc,
       last_reported_utc AT TIME ZONE 'America/New_York' AS last_reported_ny,
       DATE_TRUNC('hour', fetched_at_utc AT TIME ZONE 'America/New_York') AS hour_ny,
       num_bikes_available, num_ebikes_available, num_classic_available,
       num_docks_available, num_bikes_disabled, num_docks_disabled,
       is_renting, is_returning,
       (is_installed AND is_renting AND num_bikes_available=0
        AND last_reported_utc BETWEEN fetched_at_utc - INTERVAL '5 minutes' AND fetched_at_utc + INTERVAL '5 minutes') AS is_empty,
       (is_installed AND is_returning AND num_docks_available=0
        AND last_reported_utc BETWEEN fetched_at_utc - INTERVAL '5 minutes' AND fetched_at_utc + INTERVAL '5 minutes') AS is_full,
       fetched_at_utc, is_installed,
       CASE
         WHEN NOT is_installed OR (NOT is_renting AND NOT is_returning) THEN 'OFFLINE'
         WHEN last_reported_utc IS NULL OR last_reported_utc > fetched_at_utc + INTERVAL '5 minutes' THEN 'UNKNOWN'
         WHEN last_reported_utc < fetched_at_utc - INTERVAL '5 minutes' THEN 'STALE'
         WHEN is_renting AND num_bikes_available=0 THEN 'EMPTY'
         WHEN is_returning AND num_docks_available=0 THEN 'FULL'
         WHEN NOT is_renting OR NOT is_returning THEN 'UNAVAILABLE'
         ELSE 'OK'
       END AS state_at_fetch
FROM silver.station_status;

-- Mission 1. State runs break at a state change OR a collection gap > 3 minutes.
-- minutes_in_state is an observed lower bound, ending at the latest observation.
CREATE OR REPLACE VIEW gold.mart_live_board AS
WITH ordered AS (
  SELECT f.*,
         LAG(state_at_fetch) OVER w AS previous_state,
         LAG(fetched_at_utc) OVER w AS previous_fetch
  FROM gold.fact_station_status f
  WINDOW w AS (PARTITION BY station_code ORDER BY fetched_at_utc)
), grouped AS (
  SELECT *,
         SUM(CASE WHEN previous_state IS DISTINCT FROM state_at_fetch
                        OR fetched_at_utc-previous_fetch > INTERVAL '3 minutes'
                  THEN 1 ELSE 0 END)
         OVER (PARTITION BY station_code ORDER BY fetched_at_utc) AS group_id
  FROM ordered
), runs AS (
  SELECT *, MIN(fetched_at_utc) OVER (PARTITION BY station_code, group_id) AS observed_since
  FROM grouped
), latest AS (
  SELECT DISTINCT ON (station_code) * FROM runs ORDER BY station_code, fetched_at_utc DESC
), classified AS (
  SELECT d.*, l.state_at_fetch, l.num_bikes_available, l.num_ebikes_available,
         l.num_docks_available, l.last_reported_ny, l.last_reported_utc,
         l.fetched_at_utc, l.observed_since,
         CASE WHEN l.station_code IS NULL THEN 'UNKNOWN'
              WHEN l.fetched_at_utc > NOW() + INTERVAL '30 seconds' THEN 'UNKNOWN'
              WHEN NOW()-l.fetched_at_utc > INTERVAL '3 minutes' THEN 'STALE'
              WHEN l.is_installed AND NOW()-l.last_reported_utc > INTERVAL '5 minutes' THEN 'STALE'
              ELSE l.state_at_fetch END AS current_state
  FROM gold.dim_station d LEFT JOIN latest l USING(station_code)
  WHERE d.is_active_gbfs
)
SELECT station_code, station_name, lat, lon, capacity, current_state AS state,
       num_bikes_available, num_ebikes_available, num_docks_available, last_reported_ny,
       CASE WHEN current_state=state_at_fetch THEN observed_since END AS state_since_utc,
       CASE WHEN current_state IN ('EMPTY','FULL','OK') AND current_state=state_at_fetch
            THEN ROUND(EXTRACT(EPOCH FROM (fetched_at_utc-observed_since))/60.0, 1)
       END AS minutes_in_state,
       fetched_at_utc, last_reported_utc,
       ROUND(EXTRACT(EPOCH FROM (NOW()-fetched_at_utc))) AS collection_age_seconds,
       ROUND(EXTRACT(EPOCH FROM (NOW()-last_reported_utc))) AS source_age_seconds
FROM classified;

-- Mission 2. Include zero-departure station/date/hour combinations.
-- Exposure approximation: network dates represented in loaded valid trips, from
-- each station's first observed departure; historical-only stations stop at last seen.
-- Partial CSV loads produce a SAMPLE baseline, not a complete historical estimate.
CREATE OR REPLACE VIEW gold.mart_demand_by_station_hour AS
WITH dates AS (
  SELECT DISTINCT started_at_ny::DATE AS dt FROM silver.trips
), bounds AS (
  SELECT start_station_code AS station_code, MIN(started_at_ny::DATE) AS first_seen,
         MAX(started_at_ny::DATE) AS last_seen
  FROM silver.trips GROUP BY 1
), exposure AS (
  SELECT b.station_code, EXTRACT(DOW FROM d.dt)::INT AS day_of_week, COUNT(*) AS days
  FROM bounds b JOIN gold.dim_station s USING(station_code)
  JOIN dates d ON d.dt >= b.first_seen AND (s.is_active_gbfs OR d.dt <= b.last_seen)
  GROUP BY 1,2
), counts AS (
  SELECT start_station_code AS station_code, day_of_week, hour_of_day, COUNT(*) AS departures
  FROM gold.fact_trips GROUP BY 1,2,3
)
SELECT e.station_code, s.station_name, e.day_of_week, h.hour_of_day,
       ROUND(COALESCE(c.departures,0)::NUMERIC/e.days, 2) AS avg_departures_per_hour,
       COALESCE(c.departures,0) AS total_departures, e.days AS observed_days
FROM exposure e JOIN gold.dim_station s USING(station_code)
CROSS JOIN generate_series(0,23) AS h(hour_of_day)
LEFT JOIN counts c ON c.station_code=e.station_code AND c.day_of_week=e.day_of_week
                  AND c.hour_of_day=h.hour_of_day;

CREATE OR REPLACE VIEW gold.mart_busiest_routes AS
SELECT t.start_station_code, s1.station_name AS start_station_name,
       t.end_station_code, s2.station_name AS end_station_name, COUNT(*) AS total_trips,
       ROUND(AVG(t.duration_sec)/60.0, 1) AS avg_duration_min
FROM gold.fact_trips t
JOIN gold.dim_station s1 ON t.start_station_code=s1.station_code
JOIN gold.dim_station s2 ON t.end_station_code=s2.station_code
GROUP BY 1,2,3,4;

-- Include weather-covered zero-trip hours inside the loaded trip time window.
-- Stratify by weekday and hour. This is an association, not causal rain impact.
CREATE OR REPLACE VIEW gold.mart_weather_impact AS
WITH counts AS (
  SELECT start_hour_utc AS hour_utc, COUNT(*) AS departures FROM silver.trips GROUP BY 1
), limits AS (
  SELECT MIN(start_hour_utc) AS first_hour, MAX(start_hour_utc) AS last_hour FROM silver.trips
)
SELECT w.is_rain, w.hour_of_day, SUM(COALESCE(c.departures,0)) AS total_trips,
       COUNT(*) AS observed_hours,
       ROUND(AVG(COALESCE(c.departures,0)),1) AS avg_trips_per_hour, w.day_of_week
FROM gold.dim_weather_hour w CROSS JOIN limits l
LEFT JOIN counts c USING(hour_utc)
WHERE w.hour_utc BETWEEN l.first_hour AND l.last_hour
GROUP BY w.is_rain, w.hour_of_day, w.day_of_week;

-- Mission 3. Estimate only BETWEEN two collected, usable observations <=3 min apart.
-- Split intervals at UTC hour boundaries; derive NYC hours after splitting.
-- No extra minute is invented after the last observation; missing demand stays NULL.
CREATE OR REPLACE VIEW gold.mart_lost_trips_today AS
WITH today AS (
  SELECT ((NOW() AT TIME ZONE 'America/New_York')::DATE::TIMESTAMP
           AT TIME ZONE 'America/New_York') AS day_start
), paired AS (
  SELECT *, LEAD(fetched_at_utc) OVER w AS next_fetch,
         LEAD(state_at_fetch) OVER w AS next_state
  FROM gold.fact_station_status
  WINDOW w AS (PARTITION BY station_code ORDER BY fetched_at_utc)
), intervals AS (
  SELECT station_code, GREATEST(fetched_at_utc,day_start) AS begins,
         LEAST(next_fetch,NOW()) AS ends
  FROM paired CROSS JOIN today
  WHERE state_at_fetch='EMPTY' AND next_state IN ('EMPTY','FULL','OK','UNAVAILABLE')
    AND next_fetch-fetched_at_utc <= INTERVAL '3 minutes'
    AND next_fetch > day_start AND fetched_at_utc < NOW()
), split AS (
  SELECT station_code, h AS hour_utc,
         EXTRACT(EPOCH FROM (LEAST(ends,h+INTERVAL '1 hour')-GREATEST(begins,h)))/60.0 AS minutes
  FROM intervals
  CROSS JOIN LATERAL generate_series(
    date_trunc('hour',begins,'UTC'), date_trunc('hour',ends-INTERVAL '1 microsecond','UTC'),
    INTERVAL '1 hour') AS h
  WHERE ends > begins
), totals AS (
  SELECT station_code, hour_utc, SUM(minutes) AS minutes FROM split GROUP BY 1,2
)
SELECT t.station_code, s.station_name, t.hour_utc AT TIME ZONE 'America/New_York' AS hour_ny,
       ROUND(t.minutes,1) AS empty_minutes, d.avg_departures_per_hour AS expected_hourly_demand,
       ROUND(t.minutes/60.0*d.avg_departures_per_hour,2) AS estimated_lost_trips
FROM totals t JOIN gold.dim_station s USING(station_code)
LEFT JOIN gold.mart_demand_by_station_hour d ON d.station_code=t.station_code
 AND d.day_of_week=EXTRACT(DOW FROM t.hour_utc AT TIME ZONE 'America/New_York')::INT
 AND d.hour_of_day=EXTRACT(HOUR FROM t.hour_utc AT TIME ZONE 'America/New_York')::INT;

CREATE OR REPLACE VIEW gold.mart_usage_monthly AS
SELECT year, month, COUNT(*) AS total_trips,
       COUNT(*) FILTER(WHERE rideable_type='electric_bike') AS ebike_trips,
       COUNT(*) FILTER(WHERE rideable_type='classic_bike') AS classic_trips,
       ROUND(100.0*COUNT(*) FILTER(WHERE rideable_type='electric_bike')/NULLIF(COUNT(*),0),2) AS ebike_share_pct,
       COUNT(*) FILTER(WHERE member_casual='member') AS member_trips,
       COUNT(*) FILTER(WHERE member_casual='casual') AS casual_trips
FROM gold.fact_trips GROUP BY year,month;
