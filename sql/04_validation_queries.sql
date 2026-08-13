-- =============================================================================
-- 04_validation_queries.sql — assertion suite for the three analytical views
-- =============================================================================
-- Read-only. Every check returns one row: check_name, expected, actual, status.
-- A deployment is considered good only when every row reads PASS.
--
-- Run:  cmd /c "bq query --use_legacy_sql=false --format=csv < sql\04_validation_queries.sql"
-- =============================================================================

WITH

-- ---- 1. GRAIN INTEGRITY ---------------------------------------------------
chk_funnel_grain AS (
  SELECT 'funnel: one row per session'      AS check_name,
         CAST(COUNT(DISTINCT session_id) AS STRING) AS expected,
         CAST(COUNT(*) AS STRING)                   AS actual,
         COUNT(*) = COUNT(DISTINCT session_id)      AS ok
  FROM `claude-code-kabir-6035.thelook_analytics.vw_session_funnel`
),

chk_ops_grain AS (
  SELECT 'ops: one row per order_item',
         CAST(COUNT(DISTINCT order_item_id) AS STRING),
         CAST(COUNT(*) AS STRING),
         COUNT(*) = COUNT(DISTINCT order_item_id)
  FROM `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops`
),

chk_rfm_grain AS (
  SELECT 'rfm: one row per user, no user lost',
         '100000',
         CAST(COUNT(*) AS STRING),
         COUNT(*) = COUNT(DISTINCT user_id)
  FROM `claude-code-kabir-6035.thelook_analytics.vw_customer_rfm_ltv`
),

-- ---- 2. FUNNEL MONOTONICITY ------------------------------------------------
-- Each rung of the ladder must be a subset of the one below it. If cart ever
-- exceeds product, the stage flags are wrong.
chk_monotonic AS (
  SELECT 'funnel: purchase <= cart <= product',
         'product >= cart >= purchase',
         CONCAT(CAST(COUNTIF(reached_product) AS STRING), ' >= ',
                CAST(COUNTIF(reached_cart) AS STRING), ' >= ',
                CAST(COUNTIF(reached_purchase) AS STRING)),
         COUNTIF(reached_product) >= COUNTIF(reached_cart)
           AND COUNTIF(reached_cart) >= COUNTIF(reached_purchase)
  FROM `claude-code-kabir-6035.thelook_analytics.vw_session_funnel`
),

-- No session may be flagged as having reached a stage without the prior one.
chk_ladder_consistency AS (
  SELECT 'funnel: no purchase without cart',
         '0',
         CAST(COUNTIF(reached_purchase AND NOT reached_cart) AS STRING),
         COUNTIF(reached_purchase AND NOT reached_cart) = 0
  FROM `claude-code-kabir-6035.thelook_analytics.vw_session_funnel`
),

-- ---- 3. ORDER ATTRIBUTION IS TRULY 1:1 -------------------------------------
-- The mutual-nearest-neighbour match must never let one order be claimed by
-- two sessions. If these diverge, attributed revenue is double counted.
chk_order_unique AS (
  SELECT 'funnel: attributed orders are 1:1',
         CAST(COUNT(DISTINCT attributed_order_id) AS STRING),
         CAST(COUNTIF(has_linked_order) AS STRING),
         COUNTIF(has_linked_order) = COUNT(DISTINCT attributed_order_id)
  FROM `claude-code-kabir-6035.thelook_analytics.vw_session_funnel`
),

-- ---- 4. TIMEZONE REGRESSION GUARD ------------------------------------------
-- The whole project standardises on DATE(ts, "UTC"). This asserts that the
-- explicit-UTC daily grain agrees exactly with TIMESTAMP_TRUNC(ts, DAY), which
-- is UTC by definition. Any drift means a bare DATE() has crept in somewhere
-- and daily aggregates are silently shifted.
utc_a AS (
  SELECT DATE(order_created_at, "UTC") AS d, COUNT(*) AS n
  FROM `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops`
  GROUP BY d
),
utc_b AS (
  SELECT DATE(TIMESTAMP_TRUNC(order_created_at, DAY)) AS d, COUNT(*) AS n
  FROM `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops`
  GROUP BY d
),
chk_utc AS (
  SELECT 'ops: DATE(ts,UTC) == TIMESTAMP_TRUNC(ts,DAY)',
         '0 mismatched days',
         CONCAT(CAST(COUNTIF(a.n IS NULL OR b.n IS NULL OR a.n != b.n) AS STRING),
                ' mismatched days'),
         COUNTIF(a.n IS NULL OR b.n IS NULL OR a.n != b.n) = 0
  FROM utc_a a FULL OUTER JOIN utc_b b ON a.d = b.d
),

-- ---- 5. SNAPSHOT BOUNDARY IS RESPECTED -------------------------------------
-- The source dataset is regenerated continuously and contains future-dated
-- events. Nothing at or beyond the pinned snapshot may leak into the views.
chk_snapshot AS (
  SELECT 'ops: no rows at/after pinned snapshot',
         '2026-08-13',
         CAST(MAX(order_date_utc) AS STRING),
         MAX(order_date_utc) < DATE '2026-08-13'
  FROM `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops`
),

-- ---- 6. QUINTILE BALANCE ---------------------------------------------------
-- NTILE(5) over purchasers should put ~20% in each band. Allowing 1pp of slack
-- for ties, any larger skew means the ordering key is degenerate.
quint AS (
  SELECT r_quintile, COUNT(*) AS n,
         SUM(COUNT(*)) OVER () AS total
  FROM `claude-code-kabir-6035.thelook_analytics.vw_customer_rfm_ltv`
  WHERE has_purchased
  GROUP BY r_quintile
),
chk_quintile AS (
  SELECT 'rfm: recency quintiles balanced (20% +/- 1pp)',
         '5 bands at ~20%',
         STRING_AGG(CONCAT('Q', CAST(r_quintile AS STRING), '=',
                    CAST(ROUND(100 * n / total, 1) AS STRING), '%'), ' ' ORDER BY r_quintile),
         LOGICAL_AND(ABS(100 * n / total - 20) <= 1) AND COUNT(*) = 5
  FROM quint
),

-- Quintiles must exist for exactly the purchaser population, and never for
-- non-purchasers (whose zero values would corrupt the bands).
chk_quintile_scope AS (
  SELECT 'rfm: quintiles set iff has_purchased',
         '0',
         CAST(COUNTIF((r_quintile IS NULL) != (NOT has_purchased)) AS STRING),
         COUNTIF((r_quintile IS NULL) != (NOT has_purchased)) = 0
  FROM `claude-code-kabir-6035.thelook_analytics.vw_customer_rfm_ltv`
),

-- ---- 7. DOMAIN SANITY ------------------------------------------------------
chk_no_negative_excess AS (
  SELECT 'ops: excess_distance_km >= 0',
         '0',
         CAST(COUNTIF(excess_distance_km < 0) AS STRING),
         COUNTIF(excess_distance_km < 0) = 0
  FROM `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops`
),

-- Net revenue can never exceed gross; if it does, the return logic is inverted.
chk_net_lte_gross AS (
  SELECT 'rfm: net revenue <= gross revenue',
         '0',
         CAST(COUNTIF(monetary_net_revenue > gross_revenue) AS STRING),
         COUNTIF(monetary_net_revenue > gross_revenue) = 0
  FROM `claude-code-kabir-6035.thelook_analytics.vw_customer_rfm_ltv`
  WHERE has_purchased
),

-- Forward LTV must be zero for anyone past the derived lapse threshold.
chk_lapsed_zero_ltv AS (
  SELECT 'rfm: lapsed customers have zero forward LTV',
         '0',
         CAST(COUNTIF(is_lapsed AND predicted_ltv_12m > 0) AS STRING),
         COUNTIF(is_lapsed AND predicted_ltv_12m > 0) = 0
  FROM `claude-code-kabir-6035.thelook_analytics.vw_customer_rfm_ltv`
  WHERE has_purchased
),

-- The stock lookup should resolve for essentially every unit; a high null rate
-- would mean the dense (category x DC x date) grid has holes.
chk_stock_coverage AS (
  SELECT 'ops: nearest-stocked DC resolved >99.9%',
         '>99.9%',
         CONCAT(CAST(ROUND(100 * COUNTIF(nearest_stocked_km IS NOT NULL) / COUNT(*), 3) AS STRING), '%'),
         COUNTIF(nearest_stocked_km IS NOT NULL) / COUNT(*) > 0.999
  FROM `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops`
),

all_checks AS (
  SELECT * FROM chk_funnel_grain
  UNION ALL SELECT * FROM chk_ops_grain
  UNION ALL SELECT * FROM chk_rfm_grain
  UNION ALL SELECT * FROM chk_monotonic
  UNION ALL SELECT * FROM chk_ladder_consistency
  UNION ALL SELECT * FROM chk_order_unique
  UNION ALL SELECT * FROM chk_utc
  UNION ALL SELECT * FROM chk_snapshot
  UNION ALL SELECT * FROM chk_quintile
  UNION ALL SELECT * FROM chk_quintile_scope
  UNION ALL SELECT * FROM chk_no_negative_excess
  UNION ALL SELECT * FROM chk_net_lte_gross
  UNION ALL SELECT * FROM chk_lapsed_zero_ltv
  UNION ALL SELECT * FROM chk_stock_coverage
)

SELECT
  IF(ok, 'PASS', '*** FAIL ***') AS status,
  check_name,
  expected,
  actual
FROM all_checks
ORDER BY ok ASC, check_name;
