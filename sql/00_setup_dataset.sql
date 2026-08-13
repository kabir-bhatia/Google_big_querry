-- =============================================================================
-- 00_setup_dataset.sql — one-time environment setup
-- =============================================================================
-- The target dataset is created with the bq CLI rather than DDL, because
-- CREATE SCHEMA cannot set the location and the analytical views must live in
-- the SAME location (US multi-region) as bigquery-public-data. A location
-- mismatch produces "Not found: Dataset" errors that look like permission
-- problems and waste hours.
--
--   bq --location=US mk --dataset \
--      --description "Analytical views over TheLook eCommerce" \
--      claude-code-kabir-6035:thelook_analytics
--
-- Idempotent equivalent if the dataset already exists in the right location:
CREATE SCHEMA IF NOT EXISTS `claude-code-kabir-6035.thelook_analytics`
OPTIONS (
  location    = "US",
  description = "Analytical views over TheLook eCommerce (portfolio project)"
);

-- Deployment order (each view is independent; no inter-view dependencies):
--   1. 01_vw_session_funnel.sql
--   2. 02_vw_supply_chain_ops.sql
--   3. 03_vw_customer_rfm_ltv.sql
--   4. 04_validation_queries.sql   (read-only assertions, run last)
--
-- CONVENTIONS ENFORCED ACROSS ALL VIEWS
--   * Timezone: every TIMESTAMP -> DATE conversion uses the explicit two-argument
--     form DATE(ts, "UTC"). The bare DATE(ts) form inherits the session default
--     and silently shifts daily aggregates. All elapsed times use TIMESTAMP_DIFF,
--     which is timezone-invariant by construction.
--   * Snapshot: every view filters to created_at < ANALYSIS_TS so that a
--     continuously regenerated source dataset yields reproducible numbers.
--     Keep this literal in sync with analysis.analysis_date_utc in config.yaml.
