-- =============================================================================
-- vw_supply_chain_ops — fulfillment, lead time and network-efficiency model
-- =============================================================================
-- GRAIN: one row per order_items.id (one physical unit shipped).
--
-- -----------------------------------------------------------------------------
-- THE OPERATIONS RESEARCH QUESTION, CORRECTED BY THE DATA
-- -----------------------------------------------------------------------------
-- The intuitive inefficiency flag is "this order shipped from a far DC even
-- though a nearer DC had the same SKU in stock." Profiling kills that idea:
--
--     products                     29,120
--     products in >1 DC                 0
--     max DCs per product               1
--     inventory rows whose DC
--       disagrees with product DC       0
--
-- Every SKU is assigned to exactly ONE distribution centre, so picking-level
-- misallocation is impossible by construction and that flag would be
-- identically FALSE on all 180,485 rows.
--
-- The inefficiency that DOES exist, and that a supply chain team can act on, is
-- one level up: NETWORK PLACEMENT. Customers are served from wherever the SKU
-- happens to live, not from the nearest node that could plausibly serve them.
-- This view therefore measures three distances per unit:
--
--   actual_dc_km        distance customer -> DC that actually shipped
--   nearest_stocked_km  distance customer -> nearest DC that genuinely held
--                       IN-STOCK inventory of the SAME PRODUCT CATEGORY on the
--                       order date (the realistic, actionable target)
--   nearest_dc_km       distance customer -> nearest DC in the network at all
--                       (the theoretical physical floor)
--
-- excess_distance_km = actual_dc_km - nearest_stocked_km is then the avoidable
-- freight distance attributable to SKU placement, and is priced with a
-- per-km-per-unit freight rate to give an annualised $ recovery opportunity.
--
-- -----------------------------------------------------------------------------
-- POINT-IN-TIME STOCK (the part that makes this OR, not a distance lookup)
-- -----------------------------------------------------------------------------
-- Availability is evaluated AS OF THE ORDER DATE, never against today's
-- inventory. Unit-level interval logic (a range join over ~488K intervals)
-- would be quadratic, so on-hand is reconstructed as a signed event stream:
--   +1 at inventory_items.created_at, -1 at sold_at, per (category, DC).
-- A running SUM over a DENSE (category x DC x date) grid forward-fills the
-- balance, turning an expensive range join into a cheap equi-join while
-- remaining exact at daily grain.
--
-- TIMEZONE: all dates via DATE(ts, "UTC"); all elapsed times via TIMESTAMP_DIFF.
-- =============================================================================

CREATE OR REPLACE VIEW `claude-code-kabir-6035.thelook_analytics.vw_supply_chain_ops` AS

WITH params AS (
  SELECT
    TIMESTAMP "2026-08-13 00:00:00+00:00" AS analysis_ts,
    DATE      "2019-01-01"                AS spine_start,
    0.012                                 AS freight_usd_per_km,  -- config.yaml
    -- Threshold is 500 km, not 50 km. Mean excess distance is ~1,295 km on a
    -- continental network, so a 50 km bar flags essentially every row and
    -- carries no decision content. 500 km is the point at which re-placing a
    -- SKU changes the shipping zone and therefore the freight tariff.
    500.0                                 AS suboptimal_km_threshold
),

-- ---------------------------------------------------------------------------
-- 1. Customer -> distribution centre distance matrix (geodesic, via GEOGRAPHY).
--    100K users x 10 DCs = 1M rows, computed once and reused by every distance
--    column below instead of re-running ST_DISTANCE per lookup.
-- ---------------------------------------------------------------------------
dcs AS (
  SELECT id AS dc_id, name AS dc_name, latitude AS dc_lat, longitude AS dc_lon,
         distribution_center_geom AS dc_geom
  FROM `bigquery-public-data.thelook_ecommerce.distribution_centers`
),

user_dc_distance AS (
  SELECT
    u.id    AS user_id,
    d.dc_id,
    d.dc_name,
    ST_DISTANCE(u.user_geom, d.dc_geom) / 1000.0 AS distance_km
  FROM `bigquery-public-data.thelook_ecommerce.users` u
  CROSS JOIN dcs d
  WHERE u.user_geom IS NOT NULL
),

nearest_dc_overall AS (
  SELECT user_id, dc_id AS nearest_dc_id, dc_name AS nearest_dc_name,
         distance_km AS nearest_dc_km
  FROM user_dc_distance
  QUALIFY ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY distance_km, dc_id) = 1
),

-- ---------------------------------------------------------------------------
-- 2. Point-in-time on-hand inventory per (category, DC, date).
-- ---------------------------------------------------------------------------
inv AS (
  SELECT
    i.id, i.product_id, i.product_category AS category,
    i.product_distribution_center_id AS dc_id,
    i.created_at, i.sold_at, i.cost
  FROM `bigquery-public-data.thelook_ecommerce.inventory_items` i
  CROSS JOIN params p
  WHERE i.created_at < p.analysis_ts
),

-- Signed stock movements: +1 when a unit lands, -1 when it sells.
stock_deltas AS (
  SELECT category, dc_id, DATE(created_at, "UTC") AS d, COUNT(*) AS delta
  FROM inv
  GROUP BY category, dc_id, d
  UNION ALL
  SELECT category, dc_id, DATE(sold_at, "UTC") AS d, -COUNT(*) AS delta
  FROM inv
  WHERE sold_at IS NOT NULL
  GROUP BY category, dc_id, d
),

daily_net AS (
  SELECT category, dc_id, d, SUM(delta) AS net_delta
  FROM stock_deltas
  GROUP BY category, dc_id, d
),

-- Dense grid so the running balance is forward-filled onto quiet days. This is
-- what lets the downstream lookup be an equi-join rather than a range join.
grid AS (
  SELECT c.category, c.dc_id, d
  FROM (SELECT DISTINCT category, dc_id FROM inv) c
  CROSS JOIN UNNEST(GENERATE_DATE_ARRAY(
    (SELECT spine_start FROM params),
    (SELECT DATE(analysis_ts, "UTC") FROM params)
  )) AS d
),

category_dc_stock_daily AS (
  SELECT
    g.category,
    g.dc_id,
    g.d AS stock_date_utc,
    SUM(COALESCE(n.net_delta, 0)) OVER (
      PARTITION BY g.category, g.dc_id
      ORDER BY g.d
      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS units_on_hand
  FROM grid g
  LEFT JOIN daily_net n
         ON n.category = g.category AND n.dc_id = g.dc_id AND n.d = g.d
),

-- ---------------------------------------------------------------------------
-- 3. Fulfillment base: one row per shipped unit.
-- ---------------------------------------------------------------------------
base AS (
  SELECT
    oi.id                AS order_item_id,
    oi.order_id,
    oi.user_id,
    oi.product_id,
    oi.inventory_item_id,
    oi.status            AS item_status,
    oi.created_at        AS item_created_at,
    oi.shipped_at,
    oi.delivered_at,
    oi.returned_at,
    oi.sale_price,

    o.status             AS order_status,
    o.created_at         AS order_created_at,
    o.num_of_item,

    i.category,
    i.cost,
    i.created_at         AS inventory_created_at,
    i.sold_at            AS inventory_sold_at,
    i.dc_id              AS fulfilling_dc_id,

    pr.name              AS product_name,
    pr.brand             AS product_brand,
    pr.department        AS product_department,
    pr.retail_price      AS product_retail_price,

    u.state              AS customer_state,
    u.country            AS customer_country,
    u.city               AS customer_city
  FROM `bigquery-public-data.thelook_ecommerce.order_items` oi
  CROSS JOIN params p
  JOIN `bigquery-public-data.thelook_ecommerce.orders` o  ON o.order_id = oi.order_id
  JOIN inv i                                              ON i.id       = oi.inventory_item_id
  LEFT JOIN `bigquery-public-data.thelook_ecommerce.products` pr ON pr.id = oi.product_id
  LEFT JOIN `bigquery-public-data.thelook_ecommerce.users` u     ON u.id  = oi.user_id
  -- THE DEMAND CLOCK IS orders.created_at, AND THE SNAPSHOT MUST USE THE SAME
  -- CLOCK. These two timestamps are not interchangeable: they disagree on the
  -- UTC calendar date for 81,151 of 180,954 rows (44.8%), differing by up to
  -- ~4 hours. The order is the demand event -- a customer places one order, and
  -- its lines inherit that moment -- so order_date_utc derives from
  -- o.created_at and the daily demand series in Phase 3 is built on it.
  --
  -- Filtering only on oi.created_at (the original bug) let 41 rows through with
  -- order_date_utc = 2026-08-13, past the pinned snapshot: the item was created
  -- just before midnight while its order was stamped just after. Both clocks
  -- are now bounded, so the canonical date column cannot exceed the snapshot.
  WHERE o.created_at  < p.analysis_ts
    AND oi.created_at < p.analysis_ts
),

-- ---------------------------------------------------------------------------
-- 4. Nearest DC that actually held stock of the same category on the order date.
--    QUALIFY picks the closest qualifying node per unit.
-- ---------------------------------------------------------------------------
nearest_stocked AS (
  SELECT
    b.order_item_id,
    s.dc_id      AS nearest_stocked_dc_id,
    dd.dc_name   AS nearest_stocked_dc_name,
    dd.distance_km AS nearest_stocked_km,
    s.units_on_hand AS nearest_stocked_units
  FROM base b
  JOIN category_dc_stock_daily s
    ON s.category       = b.category
   AND s.stock_date_utc = DATE(b.order_created_at, "UTC")
   AND s.units_on_hand  > 0
  JOIN user_dc_distance dd
    ON dd.user_id = b.user_id AND dd.dc_id = s.dc_id
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY b.order_item_id
    ORDER BY dd.distance_km, s.dc_id
  ) = 1
)

-- ---------------------------------------------------------------------------
-- 5. Final projection: lead times, margin, and the network-efficiency verdict.
-- ---------------------------------------------------------------------------
SELECT
  b.order_item_id,
  b.order_id,
  b.user_id,
  b.product_id,
  b.inventory_item_id,

  -- Canonical daily grain for the Phase 3 demand series
  DATE(b.order_created_at, "UTC")                                AS order_date_utc,
  FORMAT_DATE('%Y-%m', DATE(b.order_created_at, "UTC"))          AS order_month,
  b.order_created_at,
  b.shipped_at,
  b.delivered_at,
  b.returned_at,

  -- Product / merchandising
  b.category                                                     AS product_category,
  b.product_name,
  b.product_brand,
  b.product_department,

  -- Network
  b.fulfilling_dc_id,
  fd.dc_name                                                     AS fulfilling_dc_name,
  b.customer_state,
  b.customer_city,
  b.customer_country                                             AS customer_country_raw,
  -- Source data carries endonym duplicates ("Espana" for Spain, "Deutschland"
  -- for Germany) that would split any country-level aggregation. Normalised
  -- here once so every downstream consumer inherits the fix.
  CASE b.customer_country
    WHEN 'Deutschland' THEN 'Germany'
    WHEN 'España'      THEN 'Spain'
    WHEN 'Brasil'      THEN 'Brazil'
    ELSE b.customer_country
  END                                                            AS customer_country,
  -- All 10 DCs are inside the United States. For domestic orders the choice of
  -- node is fully controllable; for international orders the excess distance is
  -- dominated by the ocean crossing, so the two populations are reported apart.
  b.customer_country = 'United States'                           AS is_domestic_us,

  -- Status
  b.order_status,
  b.item_status,
  b.returned_at IS NOT NULL                                      AS is_returned,
  b.order_status = 'Cancelled'                                   AS is_cancelled,

  -- ---- LEAD TIMES (TIMESTAMP_DIFF is timezone-invariant) -------------------
  TIMESTAMP_DIFF(b.shipped_at,   b.order_created_at, HOUR)       AS fulfillment_hours,
  TIMESTAMP_DIFF(b.delivered_at, b.shipped_at,       HOUR)       AS transit_hours,
  TIMESTAMP_DIFF(b.delivered_at, b.order_created_at, HOUR)       AS total_cycle_hours,
  ROUND(TIMESTAMP_DIFF(b.shipped_at, b.order_created_at, HOUR) / 24.0, 2)
                                                                 AS fulfillment_days,
  -- How long the unit sat in the DC before it sold: inventory velocity.
  TIMESTAMP_DIFF(b.inventory_sold_at, b.inventory_created_at, DAY)
                                                                 AS days_in_stock,

  -- ---- UNIT ECONOMICS ------------------------------------------------------
  b.sale_price,
  b.cost,
  ROUND(b.sale_price - b.cost, 4)                                AS gross_margin,
  SAFE_DIVIDE(b.sale_price - b.cost, b.sale_price)               AS gross_margin_pct,
  b.product_retail_price,
  ROUND(b.product_retail_price - b.sale_price, 4)                AS discount_amount,

  -- ---- NETWORK EFFICIENCY --------------------------------------------------
  ROUND(ad.distance_km, 2)                                       AS actual_dc_km,
  nd.nearest_dc_id,
  nd.nearest_dc_name,
  ROUND(nd.nearest_dc_km, 2)                                     AS nearest_dc_km,
  ns.nearest_stocked_dc_id,
  ns.nearest_stocked_dc_name,
  ROUND(ns.nearest_stocked_km, 2)                                AS nearest_stocked_km,
  ns.nearest_stocked_units,

  -- Avoidable distance: what SKU re-placement could actually recover.
  ROUND(GREATEST(ad.distance_km - ns.nearest_stocked_km, 0), 2)  AS excess_distance_km,
  -- Physical floor gap: distance to the nearest node regardless of stock.
  ROUND(GREATEST(ad.distance_km - nd.nearest_dc_km, 0), 2)       AS network_floor_gap_km,
  -- Excess as a share of the distance actually travelled: scale-free, so a
  -- domestic and an international lane can be compared on the same axis.
  ROUND(SAFE_DIVIDE(GREATEST(ad.distance_km - ns.nearest_stocked_km, 0),
                    NULLIF(ad.distance_km, 0)), 4)               AS excess_distance_pct,

  (ad.distance_km - ns.nearest_stocked_km) > p.suboptimal_km_threshold
                                                                 AS is_suboptimal_fulfillment,
  ad.dc_id != ns.nearest_stocked_dc_id                           AS shipped_from_non_nearest_stocked_dc,

  ROUND(GREATEST(ad.distance_km - ns.nearest_stocked_km, 0) * p.freight_usd_per_km, 4)
                                                                 AS excess_freight_cost_usd,

  -- ---- SERVICE QUALITY -----------------------------------------------------
  -- Late relative to the fulfilling DC's own median: a fair, self-normalising
  -- benchmark that does not penalise a DC for its geography.
  TIMESTAMP_DIFF(b.shipped_at, b.order_created_at, HOUR) >
    PERCENTILE_CONT(TIMESTAMP_DIFF(b.shipped_at, b.order_created_at, HOUR), 0.5)
      OVER (PARTITION BY b.fulfilling_dc_id)                     AS is_slow_vs_dc_median

FROM base b
CROSS JOIN params p
JOIN user_dc_distance ad
  ON ad.user_id = b.user_id AND ad.dc_id = b.fulfilling_dc_id
LEFT JOIN nearest_dc_overall nd ON nd.user_id = b.user_id
LEFT JOIN nearest_stocked  ns   ON ns.order_item_id = b.order_item_id
LEFT JOIN dcs fd                ON fd.dc_id = b.fulfilling_dc_id;
