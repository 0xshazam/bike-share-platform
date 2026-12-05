-- Database setup owned by Yasser. Safe to rerun; never drops existing data.
-- staging: source records loaded by Python; analytics: teammate's SQL outputs.
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS analytics;

-- Add staging tables here after inspecting the first real source sample.
-- No live/history/weather tables or data loads are implemented in this starter.
