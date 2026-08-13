# TheLook eCommerce — Engineering & Analysis Log

**Project:** End-to-end Business Analytics & Supply Chain Optimization
**Source:** `bigquery-public-data.thelook_ecommerce`
**Target:** `claude-code-kabir-6035.thelook_analytics` (US multi-region)
**Working directory:** `D:\sqlproject`
**Log covering:** Phase 1 (SQL modeling), Phase 2 (statistical testing), Phase 3 (forecasting & inventory)
**Last updated:** 2026-08-13

---

## 0. Status dashboard

| Phase | Scope | Status |
|---|---|---|
| **1** | Advanced SQL data modeling — 3 analytical views | ✅ **Complete** · deployed · 14/14 assertions pass |
| **2** | Statistical testing — Z-test + t-test | ✅ **Complete** · runs clean · results + figures written |
| **3** | Time-series forecasting & safety stock | ✅ **Complete** · 6-model bake-off · policy computed |
| **4** | Power BI blueprint **+ built project** | ✅ **Complete** · PBIP generated · 481/481 validation checks |
| **5** | README, data dictionary, recommendations | ✅ **Complete** · 145/145 columns documented · 6 recommendations |

**Headline deliverables produced so far**

- 3 BigQuery views, each with a documented grain and a validation assertion suite
- 2 hypothesis tests with hand-derived statistics cross-checked against `statsmodels`/`scipy` to 10 decimal places
- 18 forecast model fits (6 candidates × 3 categories) selected on a 90-day holdout
- A full inventory policy: safety stock, reorder point, EOQ, working capital, service-level sensitivity
- 4 publication-quality figures with a CVD-validated palette
- 4 machine-readable JSON result files so every quoted number is traceable

---

## 1. Guiding principle of this project

The single thread running through all the work below:

> **Profile first. Do not write the analysis you planned; write the analysis the data justifies.**

**Nine** separate designs in the original plan were **empirically falsified by profiling and rebuilt**:

| # | Assumption that failed | Where |
|---|---|---|
| 1 | The funnel runs Home → Dept → Product → Cart | §4.2 |
| 2 | `events` and `orders` can be joined on time | §4.3 |
| 3 | `cancel` sessions carry a `user_id` | §4.3 |
| 4 | A nearer DC sometimes held the same SKU | §4.5 |
| 5 | 50 km is a meaningful excess-distance threshold | §4.6 |
| 6 | Textbook RFM constants (180-day churn, raw annualisation) apply | §4.8 |
| 7 | Fulfillment time is a right-skewed operational curve | §5.3 |
| 8 | Every day of data is usable for training | §6.2 |
| 9 | Daily retail demand has weekly seasonality | §6.3 |
| 10 | Lifetime funnel rates describe current performance | §6.7 |

That record — the wrong assumption, the query that disproved it, the replacement — is the most valuable artifact in this repository. Any competent analyst can write a `GROUP BY`; the differentiator is refusing to ship a metric that profiling has shown to be vacuous.

---

## 2. Environment

### 2.1 Platform

| Component | Version / value |
|---|---|
| OS | Windows 11 Home Single Language 10.0.26100 |
| Shell used for BigQuery | PowerShell 5.1 (**not** Git Bash — see §7.1) |
| Python | 3.13.0 (`C:\Program Files\Python313`) |
| pip | 26.1.1 (user site-packages) |
| GCP project | `claude-code-kabir-6035` |
| Auth | Application Default Credentials, `authorized_user`, quota project set |

### 2.2 Python packages

Pre-existing: `pandas 2.2.3`, `numpy 2.1.2`, `scipy 1.15.3`, `matplotlib 3.9.2`, `pyyaml 6.0.3`

Installed for this project:

```
statsmodels 0.14.6        google-cloud-bigquery 3.43.0    google-cloud-core 2.6.1
db-dtypes 1.7.1           google-api-core 2.34.0          google-auth (current)
pyarrow (current)         grpcio 1.83.0                   protobuf 7.35.1
patsy 1.0.2               packaging 26.3                  cryptography 50.0.0
```

> ⚠️ **Open risk.** The install upgraded `packaging` → 26.3 and `protobuf` → 7.35.1. The machine has **streamlit 1.45.1**, which pins `packaging<25` and `protobuf<7`. Streamlit in other projects may now fail to import. Not addressed because it is outside this project's scope — flagged for a decision.

---

## 3. Source data profile

All figures below were measured directly, not assumed.

### 3.1 Table sizes

| Table | Rows |
|---|---|
| `events` | 2,416,367 |
| `order_items` | 180,485 |
| `orders` | 124,925 |
| `users` | 100,000 |
| `inventory_items` | 487,668 |
| `products` | 29,120 (29,064 appear in inventory) |
| `distribution_centers` | 10 |

### 3.2 Date coverage

| Table | Min | Max |
|---|---|---|
| `events` | 2019-01-02 | **2026-08-16** (future-dated) |
| `orders` | 2019-01-11 | 2026-08-12 |
| `users` | 2019-01-02 | 2026-08-11 |

The dataset is **continuously regenerated and extends past the present day**. Every view therefore filters `created_at < ANALYSIS_TS` where `ANALYSIS_TS = 2026-08-13 00:00:00 UTC`, pinned in `config.yaml`.

### 3.3 Categorical distributions

**Event types** — home 87,873 · department 591,148 · product 841,055 · cart 590,894 · purchase 180,485 · cancel 124,912

**Traffic sources** (event rows / distinct sessions):

| Source | Events | Sessions |
|---|---|---|
| Email | 1,090,647 | 306,888 |
| Adwords | 724,349 | 203,887 |
| YouTube | 241,290 | 67,991 |
| Facebook | 240,392 | 67,885 |
| Organic | 119,689 | 33,834 |

**Order status** — Shipped 37,253 · Complete 31,389 · Processing 25,101 · Cancelled 18,809 · Returned 12,373

**Distribution centres** — 1 Memphis TN · 2 Chicago IL · 3 Houston TX · 4 Los Angeles CA · 5 New Orleans LA · 6 Port Authority of New York/New Jersey NY/NJ · 7 Philadelphia PA · 8 Mobile AL · 9 Charleston SC · 10 Savannah GA

### 3.4 Identity coverage

`user_id` is NULL on **1,124,844 of 2,416,367 events (46.5%)**. This is structural, not a tracking defect — see §4.3.

---

## 4. Phase 1 — Advanced SQL data modeling

Deployed with `deploy_views.ps1`. All three are logical views (no storage cost).

### 4.1 Conventions enforced across every view

**Timezone.** Every `TIMESTAMP → DATE` conversion uses the explicit two-argument `DATE(ts, "UTC")`. The bare `DATE(ts)` form inherits the session default and silently shifts daily aggregates. All elapsed times use `TIMESTAMP_DIFF`, which is timezone-invariant by construction. A validation assertion proves `DATE(ts,"UTC")` and `TIMESTAMP_TRUNC(ts,DAY)` agree on **0 mismatched days**.

**Snapshot.** Every view filters to `created_at < ANALYSIS_TS`. Asserted: max `order_date_utc` = 2026-08-12 < 2026-08-13.

**Grain.** Every view declares its grain in the header and asserts it with a `COUNT(*) = COUNT(DISTINCT key)` check.

---

### 4.2 ❌→✅ Falsified design #1: the funnel is not a funnel

**Assumption:** the event vocabulary implies a ladder `home → department → product → cart → purchase`.

**Test.** Collapse all sessions to a reach-pattern signature and count the archetypes.

**Result — exactly six archetypes exist:**

| Signature | Journey | Sessions | Share |
|---|---|---|---|
| `-DPC--` | dept → product → cart | 126,109 | 18.53% |
| `-DP---` | dept → product | 125,166 | 18.39% |
| `--P---` | product only | 124,995 | 18.37% |
| `--PC-X` | product → cart → **cancel** | 124,912 | 18.36% |
| `-DPCB-` | dept → product → cart → buy | 91,430 | 13.44% |
| `HDPCB-` | home → dept → product → cart → buy | 87,873 | 12.91% |

**Consequences encoded in the view:**

- `product` occurs in **100%** of sessions; `home` in only **12.91%**. Homepage is **not** the entry point.
- The real conversion ladder is **Product View → Add to Cart → Purchase**. `home` and `department` are demoted to *browse-depth markers*, exposed as separate boolean columns.
- `cancel` is not a funnel stage — it is an explicit abandonment signal that **never co-occurs with purchase**, isolating a clean population of deliberate cart abandoners.

---

### 4.3 ❌→✅ Falsified design #2: `events` and `orders` cannot be joined

**Assumption:** attribute orders to sessions by timestamp containment.

**Tests and results:**

| Question | Finding |
|---|---|
| Is there a foreign key? | No |
| Do anonymous sessions ever purchase? | **Zero.** Identity ≈ conversion |
| Volume match? | 180,485 purchase events vs **124,925 orders** — independently generated |
| Timestamp alignment? | Median gap between purchase event and that user's nearest order = **195 minutes** |
| Within 1 minute? | 1,713 (0.9%) · within 1h: 30,278 (17%) · within 1 day: 124,401 (69%) |

Naive containment attribution failed on **~43%** of purchase sessions.

**Who actually carries a `user_id`** — cross-tabulated against the path signature:

| Signature | Identified |
|---|---|
| `-DPCB-` / `HDPCB-` (purchased) | **100.0%** |
| `--PC-X` (explicit cancel) | **0.0%** |
| `--P---` / `-DP---` (browse only) | 0.0% |
| `-DPC--` (cart, no buy) | 1.4% |

> This refuted a second, subtler assumption I had written into the SQL header: that `cancel` sessions would also be logged in. **Not one of them is.** The comment was corrected.

**Replacement design — three separate ideas, deliberately not conflated:**

1. **`converted`** is defined by the **purchase event**. Internally consistent within `events`, works on all 680k sessions including anonymous, and is the correct outcome variable for the Phase 2 A/B test.
2. **Revenue linkage** is a separate column set, matched by **mutual-nearest-neighbour** (greedy 1:1 bipartite): a pair survives only if the order is the session's closest candidate **and** the session is that order's closest candidate. A plain `LEFT JOIN` would let one order be claimed by several sessions and inflate attributed revenue.
3. **`order_link_confidence`** grades every match (`same_hour` / `same_day` / `same_week` / `unmatched`) so consumers filter on match quality instead of inheriting a hidden assumption.

**Verified:** linked orders **124,669** = distinct orders used **124,669** → zero double-counting.

---

### 4.4 View 1 — `vw_session_funnel`

**Grain:** one row per `events.session_id`.

**Techniques:** gap-and-island sessionization (`LAG` → boundary flag → running `SUM` → `visit_id`), `ARRAY_AGG(... ORDER BY ... LIMIT 1)[OFFSET(0)]` for first/last value in a single pass, `QUALIFY ROW_NUMBER()` for the 1:1 match.

**Key columns:** `session_id`, `visit_id`, `is_identified`, `session_traffic_source`, `session_date_utc`, `session_duration_sec`, `seconds_to_first_cart`, `is_bounce`, `saw_homepage`, `saw_department_page`, `reached_product/cart/purchase`, `explicitly_cancelled`, `funnel_stage_ord`, `furthest_stage`, **`drop_off_step`**, **`path_signature`**, `converted`, `abandoned_cart`, `attributed_order_id`, `order_link_confidence`, `gross_revenue`, `net_revenue`.

---

### 4.5 ❌→✅ Falsified design #4: the OR inefficiency flag was vacuous

**Assumption:** flag orders shipped from a distant DC when a **nearer DC held the same SKU**.

**Test:**

| Metric | Value |
|---|---|
| Products | 29,120 |
| Products stocked in >1 DC | **0** |
| Max DCs per product | **1** |
| Inventory rows whose DC ≠ product's DC | **0** |

Every SKU is assigned to exactly one distribution centre. **The planned flag would have returned `FALSE` on all 179,212 rows.**

**Replacement — move up one level, from picking to network design.** The measurable and actionable inefficiency is **SKU-to-DC placement**. Three distances per unit:

| Column | Meaning |
|---|---|
| `actual_dc_km` | customer → DC that actually shipped |
| `nearest_stocked_km` | customer → nearest DC that genuinely held **in-stock inventory of the same product category on the order date** |
| `nearest_dc_km` | customer → nearest DC at all (physical floor) |

`excess_distance_km = actual − nearest_stocked` is the avoidable freight distance, priced at $0.012/km/unit.

**Point-in-time stock — the part that makes this operations research rather than a distance lookup.** Availability is evaluated **as of the order date**, never against today's inventory. Unit-level interval logic (a range join over ~488k intervals) is quadratic, so on-hand is reconstructed as a **signed event stream**: `+1` at `created_at`, `−1` at `sold_at`, per (category, DC); a running `SUM` over a **dense (category × DC × date) grid** forward-fills the balance. This converts an expensive range join into a cheap equi-join while staying exact at daily grain.

**Verified:** nearest-stocked DC resolves for **99.987%** of units.

---

### 4.6 ❌→✅ Falsified design #5: the 50 km threshold and dirty country data

Initial run: **89.13% suboptimal**, average excess **1,294.8 km**, average actual distance **8,062.8 km**.

Two problems, both real:

1. **Threshold too low.** At continental scale a 50 km bar flags essentially everything and carries no decision content. Raised to **500 km** — the point at which re-placing a SKU changes the shipping zone and therefore the freight tariff.
2. **The customer base is global; all 10 DCs are in the US.** China is the *largest* market (60,173 units), US second (40,745). Averaging them together is meaningless — for an overseas customer the excess is dominated by the ocean crossing.
3. **Dirty country values.** `España`, `Deutschland`, `Brasil` appear alongside `Spain`, `Germany` — endonym duplicates that split any country aggregation. Normalised in-view (16 raw values → US + 13 international).

**Segmented result — the US signal is the striking one:**

| Segment | Units | Actual km | Nearest-stocked km | **% distance avoidable** | Excess freight |
|---|---|---|---|---|---|
| **US domestic** | 40,077 | 1,755.3 | 398.0 | **67.3%** | **$652,890** |
| International | 139,135 | ~9,900 | ~8,600 | ~12.8% | ~$2.15M |

**Two-thirds of the distance travelled to serve a US customer is avoidable through SKU re-placement alone.**

---

### 4.7 View 2 — `vw_supply_chain_ops`

**Grain:** one row per `order_items.id` (one physical unit shipped).

**Key columns:** `order_date_utc` (canonical daily grain), `product_category`, `fulfilling_dc_name`, `customer_country` (normalised) + `customer_country_raw`, `is_domestic_us`, **`fulfillment_hours`**, `transit_hours`, `total_cycle_hours`, `days_in_stock`, `sale_price`, `cost`, `gross_margin`, `gross_margin_pct`, `actual_dc_km`, `nearest_stocked_km`, `nearest_dc_km`, **`excess_distance_km`**, `excess_distance_pct`, **`is_suboptimal_fulfillment`**, `excess_freight_cost_usd`, `is_returned`, `is_slow_vs_dc_median`.

---

### 4.8 ❌→✅ Falsified design #6: RFM constants had to be derived, not asserted

Two textbook defaults produced nonsense and were replaced with data-derived values.

**(a) Churn threshold.** The 180-day default drove `predicted_ltv_12m` to **exactly zero for ~70% of purchasers**. Measured inter-purchase gap distribution (n = 44,915 repeat orders):

| p50 | p75 | **p80** | p90 | p95 |
|---|---|---|---|---|
| 224 d | 527 d | **627 d** | 939 d | 1,229 d |

This is a **low-frequency retailer** — median 224 days between orders. Adopted the p80 convention → **627 days**.

**(b) Annualisation floor.** `orders_per_year = orders × 365 / tenure` exploded for newly-signed-up customers: **p99 = 122 orders/year**, produced by users with a few days of history. Fixed by flooring the denominator at **365 days** — rates are not extrapolated from a sub-annual observation window.

**Effect of the recalibration** (Champions): predicted 12-month LTV fell from an implausible **$619/customer/yr** to **$62/customer/yr**, against a historical margin of $124 over ~3.7 years' tenure — now coherent.

---

### 4.9 View 3 — `vw_customer_rfm_ltv`

**Grain:** one row per `users.id` — **all 100,000 users**, purchasers and non-purchasers.

**Design decisions:**

- **Non-purchasers are kept**, not filtered. ~20% of registered users never ordered; dropping them hides the largest activation opportunity and inflates every average. Segmented as `Prospect - Never Purchased` with NULL quintiles.
- **Quintiles computed over purchasers only** — mixing zero-value users into `NTILE(5)` would corrupt the bands.
- **Monetary is net of returns** (line-level `returned_at IS NULL`). Gross revenue flatters high-return customers.
- **LTV is margin-based, not revenue-based.** Revenue LTV rewards customers who buy heavily discounted stock.
- **Recency measured against the pinned snapshot**, never `CURRENT_DATE()`.

**Segment distribution:**

| Segment | Customers | % | Historical margin | Predicted 12m LTV |
|---|---|---|---|---|
| Prospect — Never Purchased | 20,174 | 20.2% | — | — |
| Champions | 14,203 | 14.2% | $1,764,805 | $884,064 |
| Lost | 13,448 | 13.4% | $528,491 | $0 |
| Hibernating | 10,727 | 10.7% | $331,436 | $1,328 |
| Recent — Low Value | 9,005 | 9.0% | $107,302 | $58,201 |
| Potential Loyalist | 8,783 | 8.8% | $889,654 | $115,271 |
| Loyal Customers | 8,722 | 8.7% | $369,327 | $198,852 |
| Needs Attention | 7,182 | 7.2% | $134,186 | $20,265 |
| At Risk — High Value | 5,238 | 5.2% | $596,071 | $2,689 |
| Cannot Lose Them | 2,518 | 2.5% | $258,922 | $0 |

Note the strategic tension the table exposes: **`At Risk — High Value` + `Cannot Lose Them` = 7,756 customers holding $854,993 of historical margin but only $2,689 of forward value.** That gap is the retention business case.

---

### 4.10 Validation suite — `sql/04_validation_queries.sql`

14 assertions, **all PASS**:

| # | Check | Result |
|---|---|---|
| 1 | funnel: one row per session | 680,485 = 680,485 |
| 2 | ops: one row per order_item | 179,303 = 179,303 |
| 3 | rfm: one row per user, no user lost | 100,000 |
| 4 | funnel: purchase ≤ cart ≤ product | 680,485 ≥ 430,324 ≥ 179,303 |
| 5 | funnel: no purchase without cart | 0 |
| 6 | funnel: attributed orders are 1:1 | 124,662 = 124,662 |
| 7 | **ops: `DATE(ts,UTC)` == `TIMESTAMP_TRUNC(ts,DAY)`** | **0 mismatched days** |
| 8 | ops: no rows at/after pinned snapshot | max = 2026-08-12 |
| 9 | ops: excess_distance_km ≥ 0 | 0 violations |
| 10 | ops: nearest-stocked DC resolved >99.9% | 99.987% |
| 11 | rfm: recency quintiles balanced (20% ±1pp) | Q1–Q5 all 20% |
| 12 | rfm: quintiles set iff has_purchased | 0 violations |
| 13 | rfm: net revenue ≤ gross revenue | 0 violations |
| 14 | rfm: lapsed customers have zero forward LTV | 0 violations |

*(Values as of the validation run; see §8 on drift.)*

---

## 5. Phase 2 — Statistical testing

`src/phase2_hypothesis_tests.py`. Two principles:

1. **Show the math, then validate it.** Every statistic is computed by hand in numpy, then cross-checked against `statsmodels`/`scipy`. A silent library call proves nothing; agreement to 10 decimal places proves the estimator is understood.
2. **Statistical significance is not business significance.** At n in the tens of thousands almost any difference clears p < 0.05, so every test reports an effect size and a confidence interval, and the verdict is written in terms of the **interval**, not the p-value.

### 5.1 Test A — Adwords vs Organic conversion (two-sample Z-test for proportions)

**H₀:** p(Adwords) = p(Organic) · two-sided · α = 0.05

| Group | Conversions / Sessions | Rate |
|---|---|---|
| Adwords | 53,303 / 203,617 | **26.1781%** |
| Organic | 9,091 / 34,396 | **26.4304%** |

| Statistic | Value |
|---|---|
| Absolute difference | **−0.2523%** |
| 95% CI (unpooled SE) | **[−0.7559%, +0.2513%]** — spans zero |
| Relative lift | −0.95% |
| Pooled proportion | 0.262145 |
| Z (manual) | **−0.9841737967** |
| Z (statsmodels) | **−0.9841737967** → ✅ MATCH |
| Cohen's h | −0.0057 (negligible) |
| Achieved power | 0.1659 |
| p-value | **0.3250 → fail to reject H₀** |

**Methodological detail that matters:** the test statistic uses the **pooled** SE (valid under H₀, where a single common proportion is assumed); the confidence interval uses the **unpooled** SE (valid under H₁, where the proportions differ). Using one SE for both is a common and subtle error.

**Multiplicity control.** Session-level independence cannot be verified — `user_id` exists only on converting sessions, so a user-clustered SE is not computable. Reported instead:

- Omnibus χ² across all five sources: **χ² = 4.4821, dof = 4, p = 0.3447**
- Bonferroni-corrected pairwise vs Organic (m = 4):

| Source | Rate | Diff vs Organic | p_adj |
|---|---|---|---|
| Facebook | 26.5546% | +0.1242% | 1.0000 |
| Email | 26.3534% | −0.0770% | 1.0000 |
| YouTube | 26.2836% | −0.1468% | 1.0000 |
| Adwords | 26.1781% | −0.2523% | 1.0000 |

**Business reading:** all five channels convert within noise of one another. Paid spend cannot be justified on conversion rate — only on cost-per-session and reachable volume.

**Caveat stated honestly:** achieved power is only **0.166**. The tight CI centred on zero is the reassuring part; but a small true effect would not be detectable at this sample split.

---

### 5.2 Test B — Memphis TN vs Houston TX fulfillment delay (Welch's t-test)

**H₀:** mean fulfillment_hours(Memphis) = mean(Houston) · two-sided · α = 0.05

| Group | n | Mean | SD | Median |
|---|---|---|---|---|
| Memphis TN | 15,492 | 35.465 h | 20.762 | 35.00 |
| Houston TX | 14,822 | 35.584 h | 20.766 | 35.00 |

**Assumption checks (run before the test, not after):**

- Levene, median-centred (Brown–Forsythe, chosen over Bartlett because it does not assume normality): **W = 0.2051, p = 0.6507** → variances equal
- Shapiro–Wilk on fixed-seed 5,000 subsamples: p = 4.06e-37 / 1.93e-36 → strongly non-normal
- **Welch used regardless** — it costs almost no power when variances are equal and stays valid when they are not

| Statistic | Value |
|---|---|
| Mean difference | −0.1196 h |
| 95% CI | **[−0.5873, +0.3480]** — contains zero |
| t (manual) | **−0.5014659750**, df = 30,252.36 |
| t (scipy) | **−0.5014659750** → ✅ MATCH |
| Cohen's d | −0.0058 (negligible) |
| Mann–Whitney U | 114,434,173, p = 0.6205 (agrees) |
| p-value | **0.6160 → fail to reject H₀** |

---

### 5.3 ❌→✅ Falsified design #7: the distribution is synthetic

My first version of the chart carried the subtitle *"Right-skewed, which is why a rank-based cross-check accompanies the t-test."* **That was wrong**, and the chart's comb-like appearance prompted the check.

| Diagnostic | Measured | Uniform reference |
|---|---|---|
| Skewness | **0.0012** | 0 |
| Excess kurtosis | **−1.1941** | **−1.2000** |
| Distinct values | 72 integers, 0–71 | — |
| Deciles | 0, 7, 14, 21, 28, 35, 43, 50, 57, 64, 71 | perfectly linear |
| Observed mean / SD | 35.52 / 20.764 | U(0,72): 36 / 20.785 |

`fulfillment_hours` is a **discrete uniform draw over integer hours 0–71**.

**Why this changes the conclusion, not just the caption.** Both samples are drawn from the same synthetic distribution, so the null result confirms that *the data generator has no DC-level effect built in*. It is **not** evidence about real warehouse performance, and no staffing or process decision should rest on it. This is written explicitly into the script output and the JSON payload. The transferable value here is the **methodology**; the genuinely actionable logistics signal in this dataset is the excess-distance model (§4.5), which is computed from **real** customer and DC coordinates rather than a random draw.

**The chart was also rebuilt:** aligned integer bins (the original `np.linspace` bins aliased into a fake comb pattern that read as structure where there was none), step outlines instead of occluding translucent fills, a theoretical-uniform reference line, and an annotation with a leader line to avoid label collision.

---

### 5.4 Visualization standards

Palette validated with a CVD/contrast validator rather than chosen by eye — three categorical slots (`#2a78d6` blue, `#eb6834` orange, `#1baf7a` aqua):

```
[PASS] Lightness band      all 3 inside L 0.43–0.77
[PASS] Chroma floor        all 3 >= 0.1
[PASS] CVD separation      worst all-pairs ΔE 9.2 (deutan) · tritan 9.6
[PASS] Normal-vision floor worst all-pairs ΔE 24.0
[WARN] Contrast vs surface aqua 2.74:1 — relief required
```

The contrast WARN obligates **visible direct labels** on every chart, which is applied throughout. House rules enforced in `src/viz.py`: never a dual y-axis (two measures of different scale get two panels), recessive grid and axes, thin marks, selective direct labels rather than a number on every point.

**Outputs:**

- `outputs/figures/phase2_ab_test_conversion.png` — conversion rate by source with Wilson intervals + difference-and-CI panel
- `outputs/figures/phase2_dc_fulfillment_ttest.png` — distribution shape + difference-and-CI panel
- `outputs/results/phase2_ab_test_conversion.json`, `outputs/results/phase2_dc_fulfillment_ttest.json` — full statistics, assumption checks, cross-check agreement flags, interpretation strings

---

## 6. Phase 3 — Demand forecasting and safety-stock planning

`src/phase3_forecast_inventory.py`. Runs clean, no warnings.

### 6.0 Amendment to Phase 1 found while building this

Building the daily demand series exposed a **real bug in `vw_supply_chain_ops`** that the validation suite had passed only because the data had not yet drifted far enough to trigger it.

- `base` filtered on `oi.created_at`, but the canonical `order_date_utc` derives from `o.created_at`.
- Those two timestamps disagree on the UTC calendar date for **81,151 of 180,954 rows (44.8%)**, differing by up to ~4 hours.
- Result: **41 rows leaked past the pinned snapshot** with `order_date_utc = 2026-08-13`.

**Fix:** both clocks are now bounded. The demand clock is `orders.created_at` — the order is the demand event, and its lines inherit that moment — so the Phase 3 series is built on it. Assertion 8 now reads `max = 2026-08-12` again, and all 14 checks pass (row count 179,171).

> The lesson worth keeping: assertion 8 passed on the day it was written and silently became wrong later. A regression suite is only as good as the drift it has actually seen.

---

### 6.1 Growth regime

The series is not stationary in level — it grows roughly **+45% a year**:

| Year | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026* |
|---|---|---|---|---|---|---|---|---|
| Units | 1,540 | 5,120 | 9,083 | 14,290 | 20,736 | 30,144 | 45,305 | 52,994 |

\* partial year. July 2026 runs ~2.3× July 2025 (≈274/day vs ≈119/day).

Both structural models are therefore fitted on **log1p** — which stabilises variance under exponential growth and keeps the back-transform non-negative — with a **damped** trend so growth is not extrapolated 90 days out as though it ran forever.

---

### 6.2 ❌→✅ Falsified design #8: the final days are contaminated

Daily volume ramps to ~5× the trailing median at the end of the series. Training on that tail would project a fictitious demand explosion.

**Detection rule (stated, not hand-picked):** a day is contaminated if its volume exceeds **1.5×** the median of the preceding **28** days; the maximal contiguous suffix is trimmed.

| Date | Units | Baseline median | Ratio |
|---|---|---|---|
| 2026-08-07 | 500 | 317.5 | 1.57× |
| 2026-08-08 | 551 | 321.5 | 1.71× |
| 2026-08-09 | 755 | 325.5 | 2.32× |
| 2026-08-10 | 851 | 327.5 | 2.60× |
| 2026-08-11 | 1,067 | 330.0 | 3.23× |
| 2026-08-12 | 1,525 | 334.0 | **4.57×** |

Corroborating evidence that this is an artifact and not a demand surge: those days average **1.03 units/order** against a **1.45** norm — a burst of single-line orders, not a real basket pattern.

**6 days trimmed; training truncated at 2026-08-06.**

---

### 6.3 ❌→✅ Falsified design #9: there is no weekly seasonality

The plan specified Holt-Winters with `seasonal_periods=7`. That assumption was tested rather than inherited, on the recent regime only (2025 onward) so the growth trend could not contaminate the comparison.

| Diagnostic | Result |
|---|---|
| Day-of-week means | 156.2 – 162.1 units (flat) |
| One-way ANOVA | F = 0.1460, **p = 0.9898** |
| Kruskal–Wallis | H = 1.1813, **p = 0.9778** |
| Variance explained (η²) | **0.152%** |
| ACF lag-7 of differenced log | **−0.0672** (no spike; lag 6 = +0.032, lag 8 = −0.115) |

**Weekly seasonality does not exist in this data.** Fitting `seasonal_periods=7` fits pure noise.

**The damage was visible before it was diagnosed.** The first version of this script did fit seasonal models, and the chart showed a seasonal-naive forecast that replayed one arbitrary week's noise 13 times as a fake deterministic weekly cycle — flat, with no trend, on a series growing 45% a year. The chart is what prompted the test.

Seasonal models are retained in the bake-off **only as evidence that they do not help**.

---

### 6.4 Model bake-off (90-day holdout, selected on RMSE)

Six candidates per category: two naive benchmarks, random-walk-with-drift, Holt damped trend, seasonal Holt-Winters, and ARIMA.

**Intimates**

| Model | MAPE | RMSE | MAE |
|---|---|---|---|
| Naive (last value) | 20.6% | 5.240 | 4.167 |
| Seasonal naive (weekly) | 22.8% | 6.715 | 5.156 |
| **Random walk + drift (log1p)** ✅ | **20.5%** | **4.887** | **3.900** |
| Holt damped trend (log1p) | 26.2% | 7.599 | 6.131 |
| Holt-Winters +weekly (log1p) | 26.1% | 7.624 | 6.111 |
| ARIMA(1,1,1)+drift (log1p) | 30.8% | 8.600 | 7.140 |

**Jeans**

| Model | MAPE | RMSE | MAE |
|---|---|---|---|
| Naive (last value) | 49.1% | 11.355 | 10.067 |
| Seasonal naive (weekly) | 39.1% | 9.747 | 7.956 |
| Random walk + drift (log1p) | 47.1% | 10.936 | 9.671 |
| **Holt damped trend (log1p)** ✅ | 28.0% | 7.508 | 5.945 |
| Holt-Winters +weekly (log1p) | 27.5% | *7.463* | 5.859 |
| ARIMA(1,1,1)+drift (log1p) | 29.6% | 7.813 | 6.283 |

**Tops & Tees**

| Model | MAPE | RMSE | MAE |
|---|---|---|---|
| Naive (last value) | 63.0% | 12.643 | 11.578 |
| Seasonal naive (weekly) | 38.5% | 8.790 | 7.233 |
| Random walk + drift (log1p) | 61.7% | 12.400 | 11.340 |
| **Holt damped trend (log1p)** ✅ | 24.8% | 6.375 | 4.836 |
| Holt-Winters +weekly (log1p) | 24.9% | *6.366* | 4.846 |
| ARIMA(1,1,1)+drift (log1p) | 26.8% | 6.791 | 5.264 |

RMSE improvement over the seasonal-naive baseline: **+27.2%**, **+23.0%**, **+27.5%**.

**Parsimony tie-break.** Raw argmin-RMSE selected the seasonal Holt-Winters for Jeans and Tops & Tees — by **0.6%** and **0.14%**. Those margins are far inside holdout noise and impossible to justify against η² = 0.152%; selecting them would stamp a spurious weekly wiggle onto a 90-day production forecast. The rule applied: **among models within 2% of the best RMSE, take the simplest.** This is the standard one-standard-error-style principle — the complex model must earn its keep. Both overrides are logged in the output and in the JSON (`parsimony_override: true`).

Model selection is on **RMSE, not MAPE**, because MAPE is unstable when actuals are small integers, which daily category demand often is. MAPE is computed over non-zero actuals only, masked rather than fudged with an epsilon that would invent enormous percentage errors.

Prediction intervals are built from **holdout residual spread**, not the model's analytic variance: the empirical interval reflects the error the model actually made on data it had not seen, which is the honest quantity for an inventory decision and is comparable across model families.

---

### 6.5 Inventory policy at 95% service level

```
SS = z · √( L̄·σ_d²  +  d̄²·σ_L² )
          demand var    lead-time var
```

| | Intimates | Jeans | Tops & Tees |
|---|---|---|---|
| Mean daily demand `d̄` | 28.60 | 21.98 | 19.59 |
| σ_demand (units/day) | 4.89 | 7.51 | 6.38 |
| Lead time `L̄` (days) | 1.49 | 1.48 | 1.47 |
| σ_lead (days) | 0.86 | 0.86 | 0.86 |
| **Safety stock (units)** | **41.6** | **34.6** | **30.4** |
| — of which trustworthy | 9.8 | 15.0 | 12.7 |
| Days of cover | 1.5 | 1.6 | 1.6 |
| Reorder point (units) | 84.1 | 67.2 | 59.1 |
| EOQ (units) | 839.8 | 429.1 | 604.1 |
| Working capital | $738 | $1,812 | $715 |

**Total safety-stock working capital across the top 3: $3,265.**

**Service-level sensitivity** (working capital):

| Service level | Intimates | Jeans | Tops & Tees |
|---|---|---|---|
| 90% | ~$575 | ~$1,410 | ~$557 |
| 95% | $738 | $1,812 | $715 |
| 99% | **$1,044** | **$2,562** | **$1,011** |

Moving from 95% to 99% costs roughly **+41%** working capital — the executive trade-off the last four points of service actually buy.

---

### 6.6 ⚠️ The most important caveat in Phase 3

The variance decomposition shows where the safety-stock recommendation actually comes from:

| Category | Demand variability (real) | Lead-time variability (**synthetic**) |
|---|---|---|
| Intimates | 5.6% | **94.4%** |
| Jeans | 18.9% | **81.1%** |
| Tops & Tees | 17.4% | **82.6%** |

**81–94% of the safety stock is driven by σ_L — which Phase 2 proved is a discrete-uniform random draw over 0–71h, not a real supplier process.**

The arithmetic is correct and the method transfers directly to real lead-time data. But the *magnitude* of these numbers reflects the data generator, not an operation. So the policy reports a second figure alongside the headline: **safety stock from the demand term alone** (9.8 / 15.0 / 12.7 units), which is the defensible floor a reader can actually trust.

Quoting a single headline safety-stock number here would have looked more decisive and been misleading. The decomposition is the honest deliverable, and it is the first panel of the figure rather than a footnote.

---

### 6.7 ❌→✅ Falsified design #10: lifetime funnel rates are not current performance

Found while sizing the Phase 5 recommendations. Annualising the funnel exposed a
monotone drift that the lifetime blend completely hides:

| Year | Sessions | Cart % | CVR | Abandon % | Homepage % |
|---|---|---|---|---|---|
| 2019 | 66,970 | 51.1 | **2.3** | 24.4 | 1.1 |
| 2020 | 70,932 | 53.6 | 7.2 | 23.0 | 3.5 |
| 2021 | 74,651 | 56.3 | 12.2 | 22.3 | 6.0 |
| 2022 | 79,898 | 59.1 | 17.9 | 20.6 | 8.6 |
| 2023 | 86,681 | 61.6 | 23.9 | 18.8 | 11.7 |
| 2024 | 95,672 | 65.6 | 31.5 | 17.2 | 15.2 |
| 2025 | 110,983 | 70.5 | 40.8 | 14.8 | 19.7 |
| 2026 | 95,163 | 78.7 | **55.7** | 10.7 | 27.9 |

Conversion rises **24×** on roughly flat traffic. No real business does that: the
archetype mix drifts through the generated data, with `home` prevalence tracking
CVR almost exactly (both appear only in the `HDPCB-` archetype).

**Consequences:**

- The lifetime **26.32%** CVR is a blend over a changing mix. It is not a
  "current" rate, and the README says so rather than presenting a growth story.
- TTM figures (2025-08-07 → 2026-08-06) are used to size every recommendation,
  because lifetime totals would understate current run-rate economics.
- **The Phase 2 A/B test is unaffected.** Simpson's paradox would require the
  channel mix to correlate with time; all five channels sit within 0.4pp of each
  other overall, so the drift is balanced across them. Stated explicitly in the
  README rather than left as an unexamined risk.

---

### 6.8 Phase 4 addendum — the dashboard was actually built

The original brief scoped Phase 4 as a blueprint with no code. On request it was
carried through to a working artifact.

`.pbix` is a proprietary binary whose `DataModel` is a serialised Analysis
Services database and cannot be script-authored. **PBIP** — Microsoft's official
plain-text project format — can be, and Power BI Desktop opens it directly.

`src/build_powerbi_project.py` emits:

| Artifact | Contents |
|---|---|
| `TheLook.Dataset/model.bim` | 9 tables, 7 relationships, **56 DAX measures**, M queries |
| `TheLook.Report/report.json` | 3 pages, 37 visuals |
| `TheLook.pbids` | one-click BigQuery connection |
| `measures.dax`, `queries.m` | manual fallback if PBIP will not open |

Column definitions are read from the live views' `INFORMATION_SCHEMA`, so the
model cannot drift from source. PII is excluded at the M layer and the validator
fails the build if it reappears.

`src/validate_powerbi_project.py` runs **481 checks** — JSON parsing including
embedded config strings, relationship endpoints, every `Table[Column]` and
`[Measure]` reference in every DAX expression, circularity, sort-by targets,
every visual's entities and fields, and PII. All pass.

> ⚠️ **Power BI Desktop is not installed on this machine**, so the project has not
> been opened or refreshed. The 481 checks prove internal consistency — which is
> what usually breaks a generated model — not that Desktop accepts it. This is
> recorded as an open item rather than glossed.

---

## 7. Engineering obstacles and resolutions

A substantial share of elapsed time went to platform problems rather than analysis. Documented because they are reproducible hazards on this machine.

### 7.1 `bq` CLI fails under Git Bash

```
ERROR: (bq) python3.12: command not found
```
**Resolution:** all BigQuery calls run from PowerShell/cmd.

### 7.2 `bq.cmd` strips double quotes from arguments

`WHERE event_type="purchase"` reached BigQuery as `event_type=purchase`, failing with `Unrecognized name: purchase`. The same mangling silently turned `SELECT "event_type" AS k` into a column reference, producing plausible-looking but wrong results — the more dangerous failure mode.

**Resolution:** never pass SQL as an argument. All SQL goes via stdin redirection: `cmd /c "bq query --use_legacy_sql=false < file.sql"`. This also sidesteps `The command line is too long.` for files over ~8 KB.

### 7.3 UTF-8 BOM rejected by BigQuery

```
Syntax error: Illegal input character "\357" at [1:1]
```
**Resolution:** files normalised to BOM-less UTF-8 before submission (handled inside `deploy_views.ps1`).

### 7.4 ⭐ Root cause: the machine's WMI service is hung

The single most disruptive issue. Python's `platform.win32_ver()` queries WMI as its canonical source, so **any** call to `platform.system()` / `platform.machine()` / `platform.uname()` blocks forever.

Three independent stalls, all the same root cause, each initially looking like a different problem:

| Symptom | Actual call chain |
|---|---|
| `pip install` hung indefinitely (looked like a network failure) | pip → vendored `truststore` → `platform.system()` |
| `scipy` import hung | `scipy.sparse` → `numpy.testing` → `platform.machine()` |
| `google.auth` hung | `default()` → `gcloud config config-helper` subprocess → itself Python → `platform.system()` |

Network was proven healthy throughout (TCP connect 0.1 s, HTTPS 200 in 0.3 s), which is what made this initially confusing. Diagnosed by running the hanging process under `faulthandler.dump_traceback_later()` to capture the exact stack.

**Resolution — `src/_wmi_guard.py`:**

```python
if sys.platform == "win32":
    import platform
    platform._wmi = None
```

`platform._wmi_query()` already raises `OSError("not supported")` when that global is falsy, and `platform._win32_ver()` catches exactly that and falls back to `sys.getwindowsversion()`. This follows the standard library's **own documented degradation path** — no behavioural monkeypatching, no wrong values, no-op cost on a healthy machine. The only thing given up is the WMI-sourced service-pack string, which nothing here reads.

**Critical constraint:** the guard only works if it runs **before** the offending third-party imports, because the trigger sits in module bodies. Hence it is a standalone module imported first in every entry point, not a few lines inside `bq_client`.

`bq_client.get_client()` additionally **bypasses `google.auth.default()`** and loads the well-known ADC file directly, because `default()` shells out to `gcloud` whenever the ADC file has no `project_id` field — which `authorized_user` files never do. Identical credentials, no subprocess, still no key file and no `GOOGLE_APPLICATION_CREDENTIALS`.

### 7.5 `dbdate` Parquet cache failure

```
TypeError: data type 'dbdate' not understood
```
BigQuery `DATE`/`TIME` columns arrive as db-dtypes extension types, which survive a Parquet round-trip as extension **metadata** and then fail to load on any interpreter that has not imported `db_dtypes` first.

**Resolution:** `sanitise_dtypes()` converts them to plain `datetime64[ns]`/`str` **before writing**, so each cache file is self-describing and readable by plain pandas + pyarrow with no BigQuery stack at all. Stale cache files are detected and re-queried automatically.

### 7.6 `chi2_contingency` object-array error

```
ValueError: data type <class 'numpy.object_'> not inexact
```
BigQuery `INT64` columns arrive as pandas nullable `Int64`, whose `.values` is an object array.

**Resolution:** explicit `to_numpy(dtype=np.int64)` cast.

---

## 8. Reproducibility

### 8.1 Caching strategy

`bq_client.query_cached()` runs each query against BigQuery exactly once and caches to `data/cache/<name>.parquet`. Re-running the analysis costs **zero bytes scanned** and works offline. Query costs observed:

| Query | Bytes scanned |
|---|---|
| `traffic_source_conversion` | 162.0 MB |
| `dc_fulfillment_hours` | 35.2 MB |

Well inside BigQuery's 1 TB/month free tier.

### 8.2 ⚠️ The pinned snapshot does not fully freeze results

**This is a genuine limitation and is stated plainly.** `ANALYSIS_DATE` bounds the *future* edge of the data, but TheLook is regenerated continuously and **also mutates historical rows**. Two runs of the same validated view, hours apart:

| Metric | Earlier run | Later run (2026-08-13 16:55 UTC) | Δ |
|---|---|---|---|
| Sessions | 680,485 | 680,950 | +465 |
| Reached cart | 430,324 | 430,806 | +482 |
| Reached purchase | 179,303 | 179,212 | **−91** |
| Linked orders | 124,662 | 124,669 | +7 |

Purchases went **down**, so this is not simple append-only growth.

**Implications, and what to do about them:**

- Every number in this log is **as-of a stated run**, not eternal. Ratios (63.27% product→cart, 26.32% CVR) are stable to ~0.1pp; absolute counts are not.
- The Parquet cache is what makes the *Phase 2* numbers internally consistent — they all derive from one captured extract.
- **Recommended before the final README:** materialize the three views as `CREATE TABLE AS SELECT` snapshots so the published figures are permanently reproducible. Deferred pending your decision, since the brief specified views.

### 8.3 Consistent metric snapshot (2026-08-13 16:55:10 UTC)

| Metric | Value |
|---|---|
| Sessions | 680,950 |
| Reached product / cart / purchase | 680,949 / 430,806 / 179,212 |
| Product → cart | 63.27% |
| Cart → purchase | 41.60% |
| Overall session CVR | 26.32% |
| Identified sessions | 180,950 |
| Explicit cart abandoners | 124,987 |
| Linked orders (= distinct orders) | 124,669 |
| Units shipped | 179,212 |
| US-domestic units | 40,077 |
| US actual vs nearest-stocked | 1,755.3 km vs 398.0 km |
| **US avoidable distance** | **67.3%** |
| US excess freight | $652,890 |
| Total excess freight | $2,798,496 |
| Suboptimal fulfillment (>500 km) | 79.5% |
| Customers / purchasers / prospects | 100,000 / 79,895 / 20,105 |
| Total historical margin | $4,968,630 |
| Total predicted 12-month LTV | $1,277,831 |

---

## 9. File inventory

```
D:\sqlproject\
├── config.yaml                      # single source of truth: project, snapshot, thresholds
├── requirements.txt
├── .gitignore
├── deploy_views.ps1                 # BOM-safe, stdin-redirect deploy + validation runner
├── sql\
│   ├── 00_setup_dataset.sql         # dataset creation + conventions
│   ├── 01_vw_session_funnel.sql     # funnel, gap-and-island, 1:1 order matching
│   ├── 02_vw_supply_chain_ops.sql   # lead times, margin, network-efficiency model
│   ├── 03_vw_customer_rfm_ltv.sql   # RFM quintiles, segments, margin LTV
│   └── 04_validation_queries.sql    # 14 assertions, PASS/FAIL output
├── src\
│   ├── _wmi_guard.py                # MUST import first — see §7.4
│   ├── bq_client.py                 # ADC auth, dtype sanitisation, Parquet cache
│   ├── viz.py                       # validated palette + house chart rules
│   ├── phase2_hypothesis_tests.py   # Z-test + Welch t-test
│   └── phase3_forecast_inventory.py # bake-off, safety stock, EOQ, sensitivity
├── data\cache\                      # gitignored Parquet extracts
├── outputs\
│   ├── figures\
│   │   ├── phase2_ab_test_conversion.png
│   │   ├── phase2_dc_fulfillment_ttest.png
│   │   ├── phase3_demand_forecast.png
│   │   └── phase3_inventory_policy.png
│   └── results\
│       ├── phase2_ab_test_conversion.json
│       ├── phase2_dc_fulfillment_ttest.json
│       ├── phase3_forecast_models.json
│       └── phase3_inventory_policy.json
├── powerbi\                             # BUILT Power BI project (PBIP)
│   ├── TheLook.pbip                     #   open this in Power BI Desktop
│   ├── TheLook.Dataset\model.bim        #   9 tables, 7 rels, 56 measures
│   ├── TheLook.Report\report.json       #   3 pages, 37 visuals
│   ├── TheLook.pbids                    #   BigQuery connection file
│   ├── measures.dax / queries.m         #   manual fallback
│   └── README.md
├── README.md                            # recruiter-facing overview (Phase 5)
└── docs\
    ├── PROJECT_LOG.md                    # this file
    ├── PHASE4_POWERBI_ARCHITECTURE.md    # star schema, DAX library, page specs
    └── DATA_DICTIONARY.md                # all 145 columns across the 3 views
```

---

## 10. How to reproduce

```bash
python -m pip install -r requirements.txt
```

```bash
powershell -File deploy_views.ps1
```

```bash
python src/bq_client.py
```

```bash
python src/phase2_hypothesis_tests.py
```

```bash
python src/phase3_forecast_inventory.py
```

Add `--refresh` to any phase script to bypass the Parquet cache and re-query BigQuery.

**Verification checklist**

1. `bq ls claude-code-kabir-6035:thelook_analytics` → 3 views
2. `sql/04_validation_queries.sql` → all 14 rows read `PASS`
3. Z-test manual statistic matches statsmodels to 10 dp (printed as `MATCH`)
4. Every number in the README traces to a file in `outputs/results/`

---

## 11. Open items

| # | Item | Severity |
|---|---|---|
| 1 | **streamlit 1.45.1 broken** by `packaging` 26.3 / `protobuf` 7.35.1 upgrades | Medium — affects other projects |
| 2 | Source data drifts between runs (§8.2); consider materializing views as tables | Medium — affects final report reproducibility |
| 3 | **81–94% of safety stock rests on synthetic lead-time variance** (§6.6). The demand-only floor is the trustworthy figure | High — governs how Phase 3 output may be quoted |
| 4 | Test A achieved power 0.166 — small true effects undetectable | Low — disclosed in output |
| 5 | `google-cloud-bigquery-storage` not installed; downloads use slower REST path | Low — cosmetic warning |
| 6 | `is_slow_vs_dc_median` computed but not yet consumed downstream | Low |
| 7 | Tail-trim threshold (1.5× / 28-day) is a stated rule, but its sensitivity was not swept | Low — trimmed days are 1.57–4.57×, far from the boundary |
| 8 | **Power BI project never opened in Desktop** (not installed here). 481 static checks pass; Desktop acceptance unverified | Medium — manual fallback documented in `powerbi/README.md` |
| 9 | Funnel rates drift over time by construction (§6.7); any cohort comparison must be time-matched | Medium — disclosed in README |

---

## 12. Phase 5 — README, data dictionary, recommendations

**`README.md`** (359 lines) — recruiter-facing: Mermaid architecture diagram,
repo map, six findings, six recommendations, reproduction commands, engineering
notes, and an explicit limitations section.

**`docs/DATA_DICTIONARY.md`** (267 lines) — all **145 columns** across the three
views, verified programmatically against `INFORMATION_SCHEMA`: **0 undocumented**.
Grain keys marked 🔑, caveat columns marked ⚠️.

### Recommendations, sized on trailing twelve months

TTM window 2025-08-07 → 2026-08-06 (excludes the contaminated tail): 68,661
units, **$3,667,216** net revenue, **$1,898,894** gross margin, 47,326 orders,
AOV **$76.97**, margin per order **$39.89**.

| # | Recommendation | Sizing | Confidence |
|---|---|---|---|
| 1 | Re-place SKUs across the DC network | **~$101K/yr** (40% capture of $252,272 TTM US avoidable freight) | High |
| 2 | Stop optimizing paid mix on CVR; move to CPA | Not sizable — no spend data | High on stats, blocked on ROI |
| 3 | Recover explicit cart abandonment | **~$66K/yr** at 10% of 16,498 TTM abandons | Medium |
| 4 | Win back At-Risk / Cannot-Lose-Them | **$869,378** proven margin, CAC ceiling $39.89 | Medium-high |
| 5 | Activate 20,105 never-purchased registrants | **~$40K/yr** at 5% conversion | Medium |
| 6 | Hold service level at 95%, not 99% | 99% costs **+41%** working capital | Low on magnitude, high on method |

Every recommendation carries an explicit confidence statement, and #2 and #6 say
plainly what cannot be claimed — that no CPA figure exists in this dataset, and
that the safety-stock magnitudes are generator-driven.

---

## 13. Project status: complete

All five phases delivered.

| Deliverable | Evidence |
|---|---|
| 3 BigQuery views | deployed · **14/14** assertions pass |
| 2 hypothesis tests | manual statistics match `statsmodels`/`scipy` to **10 dp** |
| 18 forecast fits | 6 models × 3 categories, **+23.0% to +27.5%** RMSE vs baseline |
| Inventory policy | safety stock, ROP, EOQ, working capital, sensitivity |
| Power BI project | 9 tables · 56 measures · 3 pages · **481/481** checks |
| Documentation | 4 documents · **145/145** columns · 10 falsified designs recorded |

**The record of what was disproved is the point.** Ten planned designs were
falsified by profiling and rebuilt — a vacuous OR flag, a non-existent funnel, an
unjoinable key, a synthetic distribution, absent seasonality, and a drifting
conversion rate among them. Any analyst can write a `GROUP BY`; the differentiator
is refusing to ship a metric that profiling has shown to be meaningless.
