-- Teammate's workspace: build analytical tables/views from staging.
-- The runner commits this file as one transaction, or rolls it all back.
-- Use CREATE OR REPLACE VIEW / repeatable table updates when adding queries.
-- Staging tables will be agreed after the first real ingestion.

SET LOCAL search_path TO analytics, staging, public;
