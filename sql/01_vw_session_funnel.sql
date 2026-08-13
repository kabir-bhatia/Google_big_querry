-- =============================================================================
-- vw_session_funnel — web analytics funnel, session grain
-- =============================================================================
-- GRAIN: one row per events.session_id.
--
-- -----------------------------------------------------------------------------
-- WHAT PATH ANALYSIS ACTUALLY SHOWED (and why the obvious model is wrong)
-- -----------------------------------------------------------------------------
-- The event_type vocabulary (home, department, product, cart, purchase, cancel)
-- invites the assumption of a Homepage -> Department -> Product -> Cart ->
-- Purchase ladder. Collapsing all 680,485 sessions to a reach-pattern signature
-- disproves that. There are exactly SIX archetypes:
--
--     -DPC--   dept -> product -> cart              126,109   18.53%
--     -DP---   dept -> product                      125,166   18.39%
--     --P---   product only                         124,995   18.37%
--     --PC-X   product -> cart -> CANCEL            124,912   18.36%
--     -DPCB-   dept -> product -> cart -> purchase   91,430   13.44%
--     HDPCB-   home -> dept -> product -> cart -> buy 87,873   12.91%
--
-- Consequences encoded in this view:
--   * `product` occurs in 100% of sessions and `home` in only 12.91%. Homepage
--     is NOT the funnel entry point. The real conversion ladder is
--     PRODUCT VIEW -> ADD TO CART -> PURCHASE; `home` and `department` are
--     navigation-depth markers, exposed separately as browse-depth flags.
--   * `cancel` is not a funnel stage but an explicit abandonment signal, and it
--     never co-occurs with `purchase`. It isolates a clean 124,912-session
--     population of deliberate cart abandoners.
--
-- -----------------------------------------------------------------------------
-- THE events <-> orders PROBLEM (documented, not papered over)
-- -----------------------------------------------------------------------------
--   * There is no foreign key between `events` and `orders`.
--   * `user_id` on `events` is populated almost exclusively for PURCHASE
--     sessions. Verified by cross-tabulating identity against the path
--     signature:
--         -DPCB- / HDPCB- (purchased)      100.0% identified
--         --PC-X          (explicit cancel)  0.0% identified
--         --P--- / -DP--- (browse only)      0.0% identified
--         -DPC--          (cart, no buy)     1.4% identified
--     Note this refutes the intuitive guess that `cancel` sessions are also
--     logged-in: not one of them is. So ~73% of sessions are anonymous BY
--     CONSTRUCTION, not through tracking failure, and identity is very nearly a
--     perfect proxy for conversion -- which is exactly why `converted` must be
--     defined by the purchase EVENT and never by the presence of a user_id.
--   * The two tables are generated independently: 180,485 purchase events exist
--     against only 124,925 orders, and the median gap between a purchase event
--     and that user's nearest order is 195 MINUTES. Naive timestamp-containment
--     attribution therefore fails on ~43% of purchase sessions.
--
-- The honest design, adopted here:
--   1. `converted` is defined by the PURCHASE EVENT, which is internally
--      consistent within `events` and is the correct outcome variable for the
--      Phase 2 traffic-source A/B test.
--   2. Revenue linkage is a SEPARATE, explicitly-confidence-tagged join. Orders
--      are matched to sessions by MUTUAL-NEAREST-NEIGHBOUR (a greedy 1:1
--      bipartite match): a pair is kept only when the order is the session's
--      closest candidate AND the session is that order's closest candidate.
--      This structurally prevents one order being double-counted across
--      sessions, which a plain LEFT JOIN would allow.
--   3. `order_link_confidence` grades every match (same_hour / same_day /
--      same_week) so downstream consumers can filter on match quality instead
--      of inheriting a silent assumption.
--
-- TIMEZONE: every date derivation uses the explicit DATE(ts, "UTC"); every
--   elapsed time uses TIMESTAMP_DIFF, which is timezone-invariant. No bare DATE().
-- =============================================================================

CREATE OR REPLACE VIEW `claude-code-kabir-6035.thelook_analytics.vw_session_funnel` AS

WITH params AS (
  SELECT
    TIMESTAMP "2026-08-13 00:00:00+00:00" AS analysis_ts,   -- pinned snapshot
    30                                    AS gap_minutes,   -- inactivity threshold
    7                                     AS match_window_days
),

-- ---------------------------------------------------------------------------
-- 1. Snapshot-bounded event stream. A visitor is keyed by user_id when known,
--    otherwise by session_id, so anonymous traffic stays in the model.
-- ---------------------------------------------------------------------------
event_stream AS (
  SELECT
    e.session_id, e.user_id, e.sequence_number, e.created_at, e.event_type,
    e.traffic_source, e.browser, e.uri, e.city, e.state,
    COALESCE(CAST(e.user_id AS STRING), CONCAT('anon:', e.session_id)) AS visitor_key
  FROM `bigquery-public-data.thelook_ecommerce.events` e
  CROSS JOIN params p
  WHERE e.created_at < p.analysis_ts
),

-- ---------------------------------------------------------------------------
-- 2. GAP AND ISLAND sessionization.
--    LAG() exposes each visitor's previous touch; an inactivity gap wider than
--    the threshold opens a new island; the running SUM() of that boundary flag
--    becomes a monotonic visit sequence. This recovers behavioural visit
--    boundaries independently of the vendor's session_id.
-- ---------------------------------------------------------------------------
lagged AS (
  SELECT *,
    LAG(created_at) OVER (PARTITION BY visitor_key ORDER BY created_at, sequence_number)
      AS prev_event_ts
  FROM event_stream
),

islanded AS (
  SELECT l.*,
    CASE
      WHEN l.prev_event_ts IS NULL THEN 1
      WHEN TIMESTAMP_DIFF(l.created_at, l.prev_event_ts, MINUTE) > p.gap_minutes THEN 1
      ELSE 0
    END AS is_visit_boundary
  FROM lagged l CROSS JOIN params p
),

visits AS (
  SELECT *,
    SUM(is_visit_boundary) OVER (
      PARTITION BY visitor_key
      ORDER BY created_at, sequence_number
      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS visit_seq
  FROM islanded
),

-- ---------------------------------------------------------------------------
-- 3. Collapse to session grain.
--    ARRAY_AGG(... ORDER BY ... LIMIT 1) is the idiomatic BigQuery first/last
--    value inside an aggregate — one pass instead of extra window functions.
-- ---------------------------------------------------------------------------
session_agg AS (
  SELECT
    session_id,
    ANY_VALUE(visitor_key)    AS visitor_key,
    MAX(user_id)              AS user_id,
    ANY_VALUE(traffic_source) AS traffic_source,
    ANY_VALUE(browser)        AS browser,
    ANY_VALUE(city)           AS city,
    ANY_VALUE(state)          AS event_state,

    CONCAT(ANY_VALUE(visitor_key), '#', CAST(MIN(visit_seq) AS STRING)) AS visit_id,
    COUNT(DISTINCT visit_seq) AS visit_fragments,

    MIN(created_at)                                          AS session_start_ts,
    MAX(created_at)                                          AS session_end_ts,
    DATE(MIN(created_at), "UTC")                             AS session_date_utc,
    EXTRACT(HOUR FROM MIN(created_at) AT TIME ZONE "UTC")    AS session_start_hour_utc,
    FORMAT_TIMESTAMP('%A', MIN(created_at), "UTC")           AS session_day_of_week,
    TIMESTAMP_DIFF(MAX(created_at), MIN(created_at), SECOND) AS session_duration_sec,

    COUNT(*)            AS event_count,
    COUNT(DISTINCT uri) AS distinct_pages_viewed,
    ARRAY_AGG(uri        ORDER BY sequence_number,      created_at      LIMIT 1)[OFFSET(0)] AS entry_uri,
    ARRAY_AGG(uri        ORDER BY sequence_number DESC, created_at DESC LIMIT 1)[OFFSET(0)] AS exit_uri,
    ARRAY_AGG(event_type ORDER BY sequence_number DESC, created_at DESC LIMIT 1)[OFFSET(0)] AS last_event_type,

    MAX(IF(event_type = 'home',       1, 0)) AS hit_home,
    MAX(IF(event_type = 'department', 1, 0)) AS hit_department,
    MAX(IF(event_type = 'product',    1, 0)) AS hit_product,
    MAX(IF(event_type = 'cart',       1, 0)) AS hit_cart,
    MAX(IF(event_type = 'purchase',   1, 0)) AS hit_purchase,
    MAX(IF(event_type = 'cancel',     1, 0)) AS hit_cancel,

    -- Intent velocity: how fast the visitor went from landing to first cart add.
    TIMESTAMP_DIFF(MIN(IF(event_type = 'cart', created_at, NULL)), MIN(created_at), SECOND)
      AS seconds_to_first_cart
  FROM visits
  GROUP BY session_id
),

-- ---------------------------------------------------------------------------
-- 4. Order universe + true net revenue (returns excluded at line level).
-- ---------------------------------------------------------------------------
orders_snap AS (
  SELECT o.order_id, o.user_id, o.status, o.created_at, o.num_of_item
  FROM `bigquery-public-data.thelook_ecommerce.orders` o
  CROSS JOIN params p
  WHERE o.created_at < p.analysis_ts
),

order_value AS (
  SELECT
    oi.order_id,
    SUM(oi.sale_price)                                AS gross_revenue,
    SUM(IF(oi.returned_at IS NULL, oi.sale_price, 0)) AS net_revenue,
    COUNT(*)                                          AS line_items
  FROM `bigquery-public-data.thelook_ecommerce.order_items` oi
  CROSS JOIN params p
  WHERE oi.created_at < p.analysis_ts
  GROUP BY oi.order_id
),

-- ---------------------------------------------------------------------------
-- 5. MUTUAL-NEAREST-NEIGHBOUR order matching.
--    Candidate pairs are same-user and within the match window. Each pair is
--    ranked from both directions; only mutual best matches survive, yielding a
--    greedy 1:1 assignment. A plain LEFT JOIN would let a single order be
--    claimed by several sessions and inflate attributed revenue.
-- ---------------------------------------------------------------------------
candidate_pairs AS (
  SELECT
    s.session_id,
    o.order_id,
    o.status       AS order_status,
    o.created_at   AS order_created_at,
    o.num_of_item,
    ABS(TIMESTAMP_DIFF(o.created_at, s.session_start_ts, SECOND)) AS abs_gap_sec
  FROM session_agg s
  CROSS JOIN params p
  JOIN orders_snap o
    ON o.user_id = s.user_id
   AND ABS(TIMESTAMP_DIFF(o.created_at, s.session_start_ts, DAY)) <= p.match_window_days
),

ranked_pairs AS (
  SELECT *,
    ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY abs_gap_sec, order_id) AS rn_session,
    ROW_NUMBER() OVER (PARTITION BY order_id   ORDER BY abs_gap_sec, session_id) AS rn_order
  FROM candidate_pairs
),

matched AS (
  SELECT * FROM ranked_pairs
  WHERE rn_session = 1 AND rn_order = 1
)

-- ---------------------------------------------------------------------------
-- 6. Final projection.
-- ---------------------------------------------------------------------------
SELECT
  s.session_id,
  s.visit_id,
  s.visitor_key,
  s.user_id,
  s.user_id IS NOT NULL AS is_identified,

  -- Traffic + demographic context
  s.traffic_source            AS session_traffic_source,
  u.traffic_source            AS user_acquisition_source,
  s.browser,
  s.city,
  s.event_state,
  u.country,
  u.age,
  u.gender,
  DATE(u.created_at, "UTC")   AS user_signup_date_utc,

  -- Timing (canonical daily grain = session_date_utc)
  s.session_start_ts,
  s.session_end_ts,
  s.session_date_utc,
  s.session_start_hour_utc,
  s.session_day_of_week,
  s.session_duration_sec,
  ROUND(s.session_duration_sec / 60.0, 2) AS session_duration_min,
  s.seconds_to_first_cart,

  -- Engagement
  s.event_count,
  s.distinct_pages_viewed,
  s.visit_fragments,
  s.entry_uri,
  s.exit_uri,
  s.last_event_type,
  s.event_count = 1 AS is_bounce,

  -- Browse depth (navigation markers, NOT funnel stages)
  s.hit_home       = 1 AS saw_homepage,
  s.hit_department = 1 AS saw_department_page,

  -- The empirically-validated conversion ladder
  s.hit_product  = 1 AS reached_product,
  s.hit_cart     = 1 AS reached_cart,
  s.hit_purchase = 1 AS reached_purchase,
  s.hit_cancel   = 1 AS explicitly_cancelled,

  GREATEST(s.hit_product * 1, s.hit_cart * 2, s.hit_purchase * 3) AS funnel_stage_ord,

  CASE GREATEST(s.hit_product * 1, s.hit_cart * 2, s.hit_purchase * 3)
    WHEN 3 THEN 'Purchase'
    WHEN 2 THEN 'Cart'
    WHEN 1 THEN 'Product View'
    ELSE        'No Ladder Event'
  END AS furthest_stage,

  -- The exact step the visitor failed to take; NULL for converters.
  -- This column drives the executive drop-off waterfall.
  CASE GREATEST(s.hit_product * 1, s.hit_cart * 2, s.hit_purchase * 3)
    WHEN 3 THEN NULL
    WHEN 2 THEN 'Cart -> Purchase'
    WHEN 1 THEN 'Product -> Cart'
    ELSE        'No Ladder Event'
  END AS drop_off_step,

  -- Behavioural archetype signature (see header table)
  CONCAT(
    IF(s.hit_home = 1, 'H', '-'), IF(s.hit_department = 1, 'D', '-'),
    IF(s.hit_product = 1, 'P', '-'), IF(s.hit_cart = 1, 'C', '-'),
    IF(s.hit_purchase = 1, 'B', '-'), IF(s.hit_cancel = 1, 'X', '-')
  ) AS path_signature,

  -- Primary outcome variable for the Phase 2 A/B test.
  s.hit_purchase = 1 AS converted,

  -- Deliberate cart abandonment: reached cart, explicitly cancelled, no purchase.
  s.hit_cart = 1 AND s.hit_cancel = 1 AND s.hit_purchase = 0 AS abandoned_cart,

  -- Revenue linkage (separate from `converted` by design — see header)
  m.order_id       AS attributed_order_id,
  m.order_status,
  m.order_created_at,
  m.num_of_item,
  ov.gross_revenue,
  ov.net_revenue,
  ov.line_items,
  m.order_id IS NOT NULL AS has_linked_order,

  CASE
    WHEN m.order_id IS NULL       THEN 'unmatched'
    WHEN m.abs_gap_sec <= 3600    THEN 'same_hour'
    WHEN m.abs_gap_sec <= 86400   THEN 'same_day'
    ELSE                               'same_week'
  END AS order_link_confidence,

  ROUND(m.abs_gap_sec / 60.0, 1) AS order_link_gap_min

FROM session_agg s
LEFT JOIN matched m     ON m.session_id = s.session_id
LEFT JOIN order_value ov ON ov.order_id = m.order_id
LEFT JOIN `bigquery-public-data.thelook_ecommerce.users` u ON u.id = s.user_id;
