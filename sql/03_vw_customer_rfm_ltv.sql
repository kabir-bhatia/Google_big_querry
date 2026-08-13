-- =============================================================================
-- vw_customer_rfm_ltv — RFM segmentation and margin-adjusted lifetime value
-- =============================================================================
-- GRAIN: one row per users.id (all 100,000 users, purchasers and non-purchasers).
--
-- DESIGN DECISIONS
--   * Non-purchasers are KEPT, not filtered out. ~20% of registered users have
--     never ordered; dropping them hides the single largest activation
--     opportunity and silently inflates every average. They are segmented as
--     'Prospect - Never Purchased' with NULL quintiles.
--   * Quintiles are computed over PURCHASERS ONLY. Mixing zero-value users into
--     NTILE(5) would push real customers up a band and make the Monetary
--     quintiles meaningless.
--   * Monetary value is NET of returns (returned_at IS NULL at line level).
--     Gross revenue flatters high-return customers, who are often value-
--     destroying once reverse logistics is priced in.
--   * LTV is MARGIN-based, not revenue-based. Revenue LTV rewards customers who
--     buy heavily discounted stock; only margin LTV reflects contribution.
--   * Recency is measured against the pinned ANALYSIS_TS, never CURRENT_DATE(),
--     so the segmentation is reproducible.
--
-- TIMEZONE: all dates via DATE(ts, "UTC"); all intervals via TIMESTAMP_DIFF /
--   DATE_DIFF on UTC-derived dates.
-- =============================================================================

CREATE OR REPLACE VIEW `claude-code-kabir-6035.thelook_analytics.vw_customer_rfm_ltv` AS

WITH params AS (
  SELECT
    TIMESTAMP "2026-08-13 00:00:00+00:00"           AS analysis_ts,
    DATE      "2026-08-13"                          AS analysis_date,
    -- Lapse threshold, DERIVED not asserted. The observed inter-purchase gap
    -- distribution over 44,915 repeat orders is p50=224d, p75=527d, p80=627d,
    -- p90=939d. The p80 convention (a customer past the 80th percentile of
    -- normal gap length is unlikely to return) gives 627 days. This is a
    -- low-frequency retailer; the textbook 180-day default would classify ~70%
    -- of the active base as churned and drive forward LTV to zero for them.
    627                                             AS churn_threshold_days,
    -- Annualisation floor. orders_per_year = orders * 365 / tenure explodes for
    -- newly-signed-up customers (p99 reached 122 orders/year from users with a
    -- few days of history). Rates are not extrapolated from a sub-annual
    -- observation window.
    365                                             AS min_annualisation_days
),

-- ---------------------------------------------------------------------------
-- 1. Line-level economics, snapshot-bounded.
-- ---------------------------------------------------------------------------
line_items AS (
  SELECT
    oi.order_id,
    oi.user_id,
    oi.created_at,
    oi.sale_price,
    ii.cost,
    ii.product_category,
    oi.returned_at IS NOT NULL AS is_returned
  FROM `bigquery-public-data.thelook_ecommerce.order_items` oi
  CROSS JOIN params p
  JOIN `bigquery-public-data.thelook_ecommerce.inventory_items` ii
    ON ii.id = oi.inventory_item_id
  WHERE oi.created_at < p.analysis_ts
),

-- ---------------------------------------------------------------------------
-- 2. Order-level rollup + inter-purchase gap via LAG (purchase cadence).
-- ---------------------------------------------------------------------------
order_rollup AS (
  SELECT
    user_id,
    order_id,
    MIN(created_at)                                          AS order_ts,
    SUM(IF(is_returned, 0, sale_price))                       AS net_revenue,
    SUM(sale_price)                                           AS gross_revenue,
    SUM(IF(is_returned, 0, sale_price - cost))                AS net_margin,
    COUNT(*)                                                  AS units,
    COUNTIF(is_returned)                                      AS returned_units
  FROM line_items
  GROUP BY user_id, order_id
),

order_gaps AS (
  SELECT
    *,
    DATE_DIFF(
      DATE(order_ts, "UTC"),
      DATE(LAG(order_ts) OVER (PARTITION BY user_id ORDER BY order_ts), "UTC"),
      DAY
    ) AS days_since_prev_order
  FROM order_rollup
),

-- ---------------------------------------------------------------------------
-- 3. Customer-level aggregation.
-- ---------------------------------------------------------------------------
customer_agg AS (
  SELECT
    user_id,
    COUNT(DISTINCT order_id)                    AS frequency_orders,
    SUM(units)                                  AS total_units,
    SUM(returned_units)                         AS total_returned_units,
    ROUND(SUM(net_revenue), 2)                  AS monetary_net_revenue,
    ROUND(SUM(gross_revenue), 2)                AS gross_revenue,
    ROUND(SUM(net_margin), 2)                   AS total_net_margin,
    DATE(MIN(order_ts), "UTC")                  AS first_order_date_utc,
    DATE(MAX(order_ts), "UTC")                  AS last_order_date_utc,
    ROUND(AVG(days_since_prev_order), 1)        AS avg_days_between_orders,
    MAX(days_since_prev_order)                  AS max_days_between_orders
  FROM order_gaps
  GROUP BY user_id
),

-- Preferred category by net spend, resolved with QUALIFY.
preferred_category AS (
  SELECT user_id, product_category AS preferred_category, cat_spend
  FROM (
    SELECT user_id, product_category,
           ROUND(SUM(IF(is_returned, 0, sale_price)), 2) AS cat_spend
    FROM line_items
    GROUP BY user_id, product_category
  )
  QUALIFY ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY cat_spend DESC, product_category) = 1
),

category_breadth AS (
  SELECT user_id, COUNT(DISTINCT product_category) AS distinct_categories
  FROM line_items
  GROUP BY user_id
),

-- ---------------------------------------------------------------------------
-- 4. Derived RFM inputs + tenure.
-- ---------------------------------------------------------------------------
rfm_base AS (
  SELECT
    u.id                                                       AS user_id,
    u.email, u.first_name, u.last_name, u.age, u.gender,
    u.country, u.state, u.city, u.traffic_source               AS acquisition_source,
    DATE(u.created_at, "UTC")                                  AS signup_date_utc,

    c.frequency_orders,
    c.total_units,
    c.total_returned_units,
    c.monetary_net_revenue,
    c.gross_revenue,
    c.total_net_margin,
    c.first_order_date_utc,
    c.last_order_date_utc,
    c.avg_days_between_orders,
    c.max_days_between_orders,

    pc.preferred_category,
    cb.distinct_categories,

    c.user_id IS NOT NULL                                      AS has_purchased,

    -- Recency against the pinned snapshot
    DATE_DIFF(p.analysis_date, c.last_order_date_utc, DAY)     AS recency_days,
    -- Customer tenure: signup to snapshot
    DATE_DIFF(p.analysis_date, DATE(u.created_at, "UTC"), DAY) AS tenure_days,
    -- Active buying window: first to last order
    DATE_DIFF(c.last_order_date_utc, c.first_order_date_utc, DAY) AS active_span_days,

    p.churn_threshold_days,
    p.min_annualisation_days
  FROM `bigquery-public-data.thelook_ecommerce.users` u
  CROSS JOIN params p
  LEFT JOIN customer_agg      c  ON c.user_id  = u.id
  LEFT JOIN preferred_category pc ON pc.user_id = u.id
  LEFT JOIN category_breadth   cb ON cb.user_id = u.id
  WHERE u.created_at < p.analysis_ts
),

-- ---------------------------------------------------------------------------
-- 5. Quintiles over purchasers only.
--    Recency is reversed so that 5 is always "best" on every axis, which makes
--    the concatenated rfm_score directly readable (555 = ideal).
-- ---------------------------------------------------------------------------
scored AS (
  SELECT
    *,
    IF(has_purchased,
       NTILE(5) OVER (PARTITION BY has_purchased ORDER BY recency_days DESC),
       NULL) AS r_quintile,
    IF(has_purchased,
       NTILE(5) OVER (PARTITION BY has_purchased ORDER BY frequency_orders ASC, last_order_date_utc ASC),
       NULL) AS f_quintile,
    IF(has_purchased,
       NTILE(5) OVER (PARTITION BY has_purchased ORDER BY monetary_net_revenue ASC),
       NULL) AS m_quintile
  FROM rfm_base
),

-- ---------------------------------------------------------------------------
-- 6. LTV components, computed once.
--    Isolating these here keeps the final projection readable and prevents the
--    same three-factor expression being repeated (and drifting) across the
--    predicted and total LTV columns.
-- ---------------------------------------------------------------------------
enriched AS (
  SELECT
    s.*,
    SAFE_DIVIDE(s.monetary_net_revenue, s.frequency_orders)            AS aov,
    SAFE_DIVIDE(s.total_net_margin, NULLIF(s.monetary_net_revenue, 0)) AS margin_rate_calc,
    SAFE_DIVIDE(s.frequency_orders * 365.0,
                GREATEST(s.tenure_days, s.min_annualisation_days))     AS orders_per_year_calc,
    -- Linear retention decay: full weight at recency 0, zero once the customer
    -- passes the derived lapse threshold.
    GREATEST(1 - SAFE_DIVIDE(s.recency_days, s.churn_threshold_days), 0)
                                                                       AS retention_factor
  FROM scored s
)

-- ---------------------------------------------------------------------------
-- 7. Final projection: segments and lifetime value.
-- ---------------------------------------------------------------------------
SELECT
  s.user_id,
  s.email, s.first_name, s.last_name, s.age, s.gender,
  s.country, s.state, s.city,
  s.acquisition_source,
  s.signup_date_utc,
  s.has_purchased,

  -- ---- RAW RFM -------------------------------------------------------------
  s.recency_days,
  COALESCE(s.frequency_orders, 0)          AS frequency_orders,
  COALESCE(s.monetary_net_revenue, 0)      AS monetary_net_revenue,
  s.gross_revenue,
  s.total_net_margin,
  s.total_units,
  s.total_returned_units,
  SAFE_DIVIDE(s.total_returned_units, s.total_units) AS return_rate,

  s.first_order_date_utc,
  s.last_order_date_utc,
  s.tenure_days,
  s.active_span_days,
  s.avg_days_between_orders,
  s.max_days_between_orders,
  s.preferred_category,
  s.distinct_categories,

  -- ---- QUINTILES -----------------------------------------------------------
  s.r_quintile,
  s.f_quintile,
  s.m_quintile,
  IF(s.has_purchased,
     CONCAT(CAST(s.r_quintile AS STRING), CAST(s.f_quintile AS STRING), CAST(s.m_quintile AS STRING)),
     NULL)                                 AS rfm_score,
  s.r_quintile + s.f_quintile + s.m_quintile AS rfm_total,

  -- ---- SEGMENTATION --------------------------------------------------------
  -- Standard R x FM grid. Recency drives the row (are they still with us?),
  -- combined Frequency+Monetary drives the column (how much are they worth?).
  CASE
    WHEN NOT s.has_purchased                                    THEN 'Prospect - Never Purchased'
    WHEN s.r_quintile >= 4 AND (s.f_quintile + s.m_quintile) >= 8 THEN 'Champions'
    WHEN s.r_quintile >= 4 AND (s.f_quintile + s.m_quintile) >= 6 THEN 'Loyal Customers'
    WHEN s.r_quintile >= 4                                       THEN 'Recent - Low Value'
    WHEN s.r_quintile = 3  AND (s.f_quintile + s.m_quintile) >= 6 THEN 'Potential Loyalist'
    WHEN s.r_quintile = 3                                        THEN 'Needs Attention'
    WHEN s.r_quintile = 2  AND (s.f_quintile + s.m_quintile) >= 7 THEN 'At Risk - High Value'
    WHEN s.r_quintile = 2                                        THEN 'Hibernating'
    WHEN s.r_quintile = 1  AND (s.f_quintile + s.m_quintile) >= 7 THEN 'Cannot Lose Them'
    ELSE                                                              'Lost'
  END                                                            AS rfm_segment,

  s.recency_days > s.churn_threshold_days                        AS is_lapsed,

  -- ---- LIFETIME VALUE ------------------------------------------------------
  -- Observed contribution to date.
  ROUND(s.total_net_margin, 2)          AS historical_ltv_margin,
  ROUND(s.aov, 2)                       AS avg_order_value,
  ROUND(s.margin_rate_calc, 4)          AS margin_rate,
  ROUND(s.orders_per_year_calc, 3)      AS orders_per_year,
  ROUND(s.retention_factor, 4)          AS retention_factor,

  -- Forward 12-month contribution: AOV x annual order rate x margin rate,
  -- damped by the recency-based retention factor. A customer silent past the
  -- derived lapse threshold contributes no forward value.
  ROUND(s.aov * s.orders_per_year_calc * s.margin_rate_calc * s.retention_factor, 2)
                                        AS predicted_ltv_12m,

  -- Realised + expected forward. This is the figure a retention budget should
  -- be sized against.
  ROUND(
    s.total_net_margin
    + COALESCE(s.aov * s.orders_per_year_calc * s.margin_rate_calc * s.retention_factor, 0)
  , 2)                                  AS total_ltv

FROM enriched s;
