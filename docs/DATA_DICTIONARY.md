# Data Dictionary

Every column of the three analytical views in
`claude-code-kabir-6035.thelook_analytics`. Types are BigQuery types as reported
by `INFORMATION_SCHEMA.COLUMNS`.

**Conventions**

- `*_utc` — a `DATE` derived with the explicit two-argument `DATE(ts, "UTC")`.
  Never the bare `DATE()` form, which inherits the session default and shifts
  daily aggregates.
- `*_hours` / `*_days` / `*_sec` — elapsed times from `TIMESTAMP_DIFF`, which is
  timezone-invariant by construction.
- All views are bounded by the pinned `ANALYSIS_TS = 2026-08-13 00:00:00 UTC`
  from `config.yaml`.
- 🔑 marks the grain key. ⚠️ marks a column with a caveat you must read before
  using it.

---

## 1. `vw_session_funnel`

**Grain:** one row per `events.session_id` (~680,950 rows).
**Purpose:** web funnel, sessionization, and confidence-graded order attribution.

### Identity

| Column | Type | Description |
|---|---|---|
| 🔑 `session_id` | STRING | Vendor session identifier. Grain key. |
| `visit_id` | STRING | Behavioural visit from the **gap-and-island** pass: `visitor_key` + island sequence. Groups activity separated by ≤30 min of inactivity, independent of `session_id`. |
| `visitor_key` | STRING | `user_id` when identified, else `anon:<session_id>`. Keeps anonymous traffic in the model. |
| `user_id` | INT64 | FK to `users.id`. ⚠️ NULL for ~73% of sessions — see `is_identified`. |
| ⚠️ `is_identified` | BOOL | `user_id IS NOT NULL`. **Near-equivalent to conversion**: purchase archetypes are 100% identified, cancel archetypes 0%, cart-no-buy 1.4%. Never use as a proxy for "logged in". |

### Traffic & demographics

| Column | Type | Description |
|---|---|---|
| `session_traffic_source` | STRING | Channel on the session's events: Email, Adwords, YouTube, Facebook, Organic. |
| `user_acquisition_source` | STRING | Channel recorded on the user record at signup. Differs from the session channel. |
| `browser` | STRING | Browser reported by the event stream. |
| `city`, `event_state` | STRING | Geography from the event stream. |
| `country` | STRING | Country from the user record. |
| `age` | INT64 | User age. |
| `gender` | STRING | User gender as recorded in source. |
| `user_signup_date_utc` | DATE | User registration date. |

### Timing

| Column | Type | Description |
|---|---|---|
| `session_start_ts`, `session_end_ts` | TIMESTAMP | First and last event in the session. |
| `session_date_utc` | DATE | **Canonical daily grain.** Date of `session_start_ts`. |
| `session_start_hour_utc` | INT64 | Hour 0–23 of session start. |
| `session_day_of_week` | STRING | Weekday name. ⚠️ No weekly seasonality exists (η² = 0.152%). |
| `session_duration_sec` | INT64 | End − start. Median 960 s; the mean is heavily right-tailed. |
| `session_duration_min` | FLOAT64 | Same, in minutes. |
| `seconds_to_first_cart` | INT64 | Landing → first cart add. Intent-velocity signal. NULL if no cart. |

### Engagement

| Column | Type | Description |
|---|---|---|
| `event_count` | INT64 | Events in the session. |
| `distinct_pages_viewed` | INT64 | Distinct URIs. |
| `visit_fragments` | INT64 | Islands the session spans (max observed 2). |
| `entry_uri`, `exit_uri` | STRING | First and last URI by sequence. |
| `last_event_type` | STRING | Final event type. |
| `is_bounce` | BOOL | `event_count = 1`. 18.38% of sessions. |

### Funnel

| Column | Type | Description |
|---|---|---|
| `saw_homepage` | BOOL | ⚠️ Browse-depth marker, **not a funnel rung** — present in only 12.91% of sessions. |
| `saw_department_page` | BOOL | Browse-depth marker. |
| `reached_product` | BOOL | Rung 1. True for 100% of sessions. |
| `reached_cart` | BOOL | Rung 2. 63.27%. |
| `reached_purchase` | BOOL | Rung 3. **The outcome variable for A/B testing.** |
| `explicitly_cancelled` | BOOL | A `cancel` event fired. Never co-occurs with purchase. |
| `funnel_stage_ord` | INT64 | Furthest rung: 1 product, 2 cart, 3 purchase. |
| `furthest_stage` | STRING | Label of the above. |
| `drop_off_step` | STRING | The step **not** taken — `Product -> Cart` or `Cart -> Purchase`. NULL for converters. Drives the drop-off waterfall. |
| `path_signature` | STRING | 6-char archetype, `HDPCBX` mask (Home/Dept/Product/Cart/Buy/cancel). Exactly six values occur. |
| `converted` | BOOL | `reached_purchase`. **Defined by the purchase event, not by order linkage.** |
| `abandoned_cart` | BOOL | Reached cart, cancelled, did not buy. |

### Order linkage ⚠️

> `events` and `orders` have **no foreign key** and are generated independently
> (180,485 purchase events vs 124,925 orders; median gap 195 minutes). These
> columns come from a **mutual-nearest-neighbour 1:1 match**, not a join. Filter
> on `order_link_confidence` before using revenue.

| Column | Type | Description |
|---|---|---|
| `attributed_order_id` | INT64 | Matched order. NULL when no mutual-best match exists. |
| `order_status` | STRING | Status of the matched order. |
| `order_created_at` | TIMESTAMP | Timestamp of the matched order. |
| `num_of_item` | INT64 | Items on the matched order. |
| `gross_revenue` | FLOAT64 | Sum of `sale_price` on the matched order. |
| `net_revenue` | FLOAT64 | Same, excluding returned lines. **Prefer this.** |
| `line_items` | INT64 | Line count on the matched order. |
| `has_linked_order` | BOOL | A match was found. |
| ⚠️ `order_link_confidence` | STRING | `same_hour` / `same_day` / `same_week` / `unmatched`. |
| `order_link_gap_min` | FLOAT64 | Minutes between session start and matched order. |

---

## 2. `vw_supply_chain_ops`

**Grain:** one row per `order_items.id` — one physical unit shipped (~179,171 rows).
**Purpose:** fulfillment lead times, unit economics, and network-placement efficiency.

### Keys & dates

| Column | Type | Description |
|---|---|---|
| 🔑 `order_item_id` | INT64 | Grain key. |
| `order_id`, `user_id`, `product_id`, `inventory_item_id` | INT64 | Foreign keys. |
| `order_date_utc` | DATE | **Canonical daily grain**, from `orders.created_at`. The demand clock. |
| `order_month` | STRING | `YYYY-MM`. |
| `order_created_at` | TIMESTAMP | Order placement. ⚠️ Disagrees with `order_items.created_at` on the calendar date for 44.8% of rows; both are snapshot-bounded. |
| `shipped_at`, `delivered_at`, `returned_at` | TIMESTAMP | Fulfillment milestones. NULL when not reached. |

### Product & network

| Column | Type | Description |
|---|---|---|
| `product_category` | STRING | 26 categories. Basis of the demand series and stock substitution. |
| `product_name`, `product_brand`, `product_department` | STRING | Merchandising attributes. |
| `fulfilling_dc_id`, `fulfilling_dc_name` | INT64 / STRING | DC that actually shipped. |
| `customer_state`, `customer_city` | STRING | Ship-to geography. |
| `customer_country_raw` | STRING | Source value, including endonym duplicates (`España`, `Deutschland`, `Brasil`). |
| `customer_country` | STRING | **Normalised.** Use this one — 16 raw values collapse to US + 13. |
| `is_domestic_us` | BOOL | All 10 DCs are in the US; domestic and international lanes must be reported apart. |

### Status

| Column | Type | Description |
|---|---|---|
| `order_status`, `item_status` | STRING | Shipped / Complete / Processing / Cancelled / Returned. |
| `is_returned` | BOOL | `returned_at IS NOT NULL`. |
| `is_cancelled` | BOOL | Order status is Cancelled. |

### Lead times ⚠️

> `fulfillment_hours` is a **discrete uniform draw over integers 0–71** (skew
> 0.001, excess kurtosis −1.194 against uniform's exact −1.200). It carries **no
> operational signal**. Method transfers; magnitudes do not.

| Column | Type | Description |
|---|---|---|
| ⚠️ `fulfillment_hours` | INT64 | Order → ship. Synthetic; see above. |
| `transit_hours` | INT64 | Ship → deliver. |
| `total_cycle_hours` | INT64 | Order → deliver. |
| `fulfillment_days` | FLOAT64 | `fulfillment_hours / 24`. |
| `days_in_stock` | INT64 | Inventory receipt → sale. Inventory velocity. |
| `is_slow_vs_dc_median` | BOOL | Slower than its own DC's median — self-normalising, so geography is not penalised. |

### Unit economics

| Column | Type | Description |
|---|---|---|
| `sale_price` | FLOAT64 | Realised price. |
| `cost` | FLOAT64 | Unit cost from `inventory_items`. |
| `gross_margin` | FLOAT64 | `sale_price − cost`. |
| `gross_margin_pct` | FLOAT64 | Margin ÷ sale price. |
| `product_retail_price` | FLOAT64 | List price. |
| `discount_amount` | FLOAT64 | `retail − sale`. |

### Network efficiency

> Every SKU exists in exactly **one** DC, so "a nearer DC had this SKU" is
> impossible by construction. These columns measure **SKU-to-DC placement**,
> using category-level substitution with **point-in-time** stock on the order
> date (reconstructed from a signed ±1 event stream over a dense
> category × DC × date grid).

| Column | Type | Description |
|---|---|---|
| `actual_dc_km` | FLOAT64 | Customer → shipping DC, geodesic via `ST_DISTANCE`. |
| `nearest_dc_id`, `nearest_dc_name`, `nearest_dc_km` | — | Nearest DC in the network, ignoring stock. Physical floor. |
| `nearest_stocked_dc_id`, `nearest_stocked_dc_name`, `nearest_stocked_km` | — | Nearest DC that genuinely held in-stock inventory of the same category **on the order date**. The actionable target. |
| `nearest_stocked_units` | INT64 | Units on hand there that day. |
| `excess_distance_km` | FLOAT64 | `actual − nearest_stocked`, floored at 0. **The headline metric.** |
| `network_floor_gap_km` | FLOAT64 | `actual − nearest_dc`. |
| `excess_distance_pct` | FLOAT64 | Excess ÷ actual. Scale-free, so lanes compare. |
| `is_suboptimal_fulfillment` | BOOL | Excess > **500 km** — the point at which shipping zone and tariff change. (50 km flagged 89% of rows and carried no decision content.) |
| `shipped_from_non_nearest_stocked_dc` | BOOL | Any deviation, regardless of size. |
| `excess_freight_cost_usd` | FLOAT64 | Excess km × $0.012/km/unit (`config.yaml`). |

---

## 3. `vw_customer_rfm_ltv`

**Grain:** one row per `users.id` — **all 100,000 users**, purchasers and not.
**Purpose:** RFM segmentation and margin-based lifetime value.

> ⚠️ **This is a snapshot at the pinned analysis date, not a time series.** Do not
> slice it by a date dimension.

### Identity

| Column | Type | Description |
|---|---|---|
| 🔑 `user_id` | INT64 | Grain key. |
| `email`, `first_name`, `last_name` | STRING | ⚠️ **PII.** Excluded from the Power BI model at the M layer. |
| `age`, `gender` | — | Demographics. |
| `country`, `state`, `city` | STRING | Geography. |
| `acquisition_source` | STRING | Signup channel. |
| `signup_date_utc` | DATE | Registration date. |
| `has_purchased` | BOOL | FALSE for 20,105 users (20.1%) — the activation pool. |

### RFM inputs

| Column | Type | Description |
|---|---|---|
| `recency_days` | INT64 | Days from last order to `ANALYSIS_DATE`. Never `CURRENT_DATE()`. |
| `frequency_orders` | INT64 | Distinct orders. |
| `monetary_net_revenue` | FLOAT64 | **Net** of returns. Gross flatters high-return customers. |
| `gross_revenue` | FLOAT64 | Before returns. |
| `total_net_margin` | FLOAT64 | Net revenue − COGS. |
| `total_units`, `total_returned_units` | INT64 | Unit counts. |
| `return_rate` | FLOAT64 | Returned ÷ total units. |
| `first_order_date_utc`, `last_order_date_utc` | DATE | Purchase window. |
| `tenure_days` | INT64 | Signup → analysis date. |
| `active_span_days` | INT64 | First → last order. |
| `avg_days_between_orders` | FLOAT64 | Mean inter-purchase gap. |
| `max_days_between_orders` | INT64 | Longest observed gap. |
| `preferred_category` | STRING | Category with the highest net spend. |
| `distinct_categories` | INT64 | Category breadth. |

### Segmentation

| Column | Type | Description |
|---|---|---|
| `r_quintile`, `f_quintile`, `m_quintile` | INT64 | `NTILE(5)` over **purchasers only**; 5 is always best (recency reversed). NULL for non-purchasers. |
| `rfm_score` | STRING | Concatenated `RFM`, e.g. `555`. |
| `rfm_total` | INT64 | Sum of quintiles, 3–15. |
| `rfm_segment` | STRING | Champions, Loyal Customers, Potential Loyalist, Recent - Low Value, Needs Attention, At Risk - High Value, Hibernating, Cannot Lose Them, Lost, Prospect - Never Purchased. |
| ⚠️ `is_lapsed` | BOOL | `recency_days > 627`. Threshold is the **p80 of the observed inter-purchase gap** (p50 = 224 d), not the textbook 180 — which would classify ~70% of the active base as churned. |

### Lifetime value

| Column | Type | Description |
|---|---|---|
| `historical_ltv_margin` | FLOAT64 | Realised gross margin to date. |
| `avg_order_value` | FLOAT64 | Net revenue ÷ orders. |
| `margin_rate` | FLOAT64 | Margin ÷ net revenue. |
| ⚠️ `orders_per_year` | FLOAT64 | `orders × 365 ÷ max(tenure, 365)`. The **365-day floor** prevents new signups reporting absurd rates (p99 hit 122 orders/yr before the fix). |
| `retention_factor` | FLOAT64 | `max(1 − recency ÷ 627, 0)`. Linear decay to zero at the lapse threshold. |
| `predicted_ltv_12m` | FLOAT64 | `AOV × orders_per_year × margin_rate × retention_factor`. Margin-based, not revenue-based. |
| `total_ltv` | FLOAT64 | `historical_ltv_margin + predicted_ltv_12m`. Size retention budgets against this. |

---

## Provenance

Generated against the live views on 2026-08-14. Column names and types are
authoritative from `INFORMATION_SCHEMA`; descriptions and caveats are from the
findings recorded in [PROJECT_LOG.md](PROJECT_LOG.md).

⚠️ TheLook is regenerated continuously and **mutates historical rows**, so
absolute counts quoted here are as-of a stated run. Ratios are stable to ~0.1pp.
See PROJECT_LOG §8.2.
