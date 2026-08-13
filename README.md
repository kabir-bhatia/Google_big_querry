# TheLook eCommerce — Business Analytics & Supply Chain Optimization

An end-to-end analytics project on Google BigQuery's `thelook_ecommerce` public
dataset: **advanced SQL modeling → statistical inference → demand forecasting →
inventory policy → a built Power BI project.**

> **The thread running through all of it:** profile first, and write the analysis
> the data justifies — not the analysis that was planned. **Ten** designs in the
> original plan were empirically falsified and rebuilt. Each one is documented
> with the assumption, the query that disproved it, and the replacement.

| | |
|---|---|
| **Scale** | 2.4M events · 680,950 sessions · 179,171 order lines · 100,000 customers · 10 DCs |
| **Window** | 2019-01-21 → 2026-08-12 (pinned snapshot) |
| **Stack** | BigQuery Standard SQL · Python (pandas, scipy, statsmodels) · Power BI (PBIP/TMSL/DAX) |
| **Validation** | 14/14 SQL assertions · 481/481 Power BI checks · every statistic cross-checked to 10 dp |

---

## Architecture

```mermaid
flowchart TB
    subgraph SRC["bigquery-public-data.thelook_ecommerce"]
        E[events<br/>2.4M]:::src
        O[orders<br/>124.9K]:::src
        OI[order_items<br/>180.5K]:::src
        II[inventory_items<br/>487.7K]:::src
        U[users<br/>100K]:::src
        P[products<br/>29.1K]:::src
        DC[distribution_centers<br/>10]:::src
    end

    subgraph VIEWS["thelook_analytics — 3 analytical views"]
        V1["vw_session_funnel<br/><i>grain: session</i><br/>gap-and-island · 1:1 order match"]:::view
        V2["vw_supply_chain_ops<br/><i>grain: shipped unit</i><br/>point-in-time stock · network efficiency"]:::view
        V3["vw_customer_rfm_ltv<br/><i>grain: customer</i><br/>NTILE quintiles · margin LTV"]:::view
    end

    subgraph PY["Python analysis"]
        P2["Phase 2 — Inference<br/>2-sample Z-test · Welch t-test"]:::py
        P3["Phase 3 — Forecasting<br/>6-model bake-off · safety stock"]:::py
    end

    subgraph OUT["Outputs"]
        J[("JSON results<br/>every number traceable")]:::out
        F[/"Figures<br/>CVD-validated palette"/]:::out
        PBI["Power BI PBIP<br/>9 tables · 56 DAX measures · 3 pages"]:::out
    end

    E --> V1
    O --> V1
    U --> V1
    OI --> V1
    O --> V2
    OI --> V2
    II --> V2
    P --> V2
    DC --> V2
    U --> V2
    OI --> V3
    II --> V3
    U --> V3

    V1 --> P2
    V2 --> P2
    V2 --> P3
    V1 --> PBI
    V2 --> PBI
    V3 --> PBI
    P2 --> J
    P3 --> J
    P2 --> F
    P3 --> F
    J --> PBI

    A[/"config.yaml<br/>pinned ANALYSIS_DATE<br/>single source of truth"/]:::cfg
    A -.-> VIEWS
    A -.-> PY

    classDef src fill:#e8eef7,stroke:#2a78d6,color:#0b0b0b
    classDef view fill:#d9e8fb,stroke:#1c5cab,color:#0b0b0b,font-weight:bold
    classDef py fill:#fdece4,stroke:#eb6834,color:#0b0b0b
    classDef out fill:#dff3ea,stroke:#1baf7a,color:#0b0b0b
    classDef cfg fill:#f4f3ef,stroke:#898781,color:#0b0b0b
```

---

## Repository

```
├── config.yaml                    Pinned snapshot, thresholds, service levels
├── deploy_views.ps1               BOM-safe deploy + validation runner
├── sql/                           4 scripts: 3 views + 14-assertion suite
├── src/
│   ├── _wmi_guard.py              Platform guard (import first — see log §7.4)
│   ├── bq_client.py               ADC auth · dtype sanitisation · Parquet cache
│   ├── viz.py                     CVD-validated palette + chart rules
│   ├── phase2_hypothesis_tests.py Z-test · Welch t-test
│   ├── phase3_forecast_inventory.py  Bake-off · safety stock · EOQ
│   ├── build_powerbi_project.py   Generates the PBIP from live schemas
│   └── validate_powerbi_project.py  481 static checks
├── powerbi/                       Built Power BI project (PBIP) + fallbacks
├── outputs/                       JSON results + figures
└── docs/
    ├── PROJECT_LOG.md             Full engineering log — the deep read
    ├── PHASE4_POWERBI_ARCHITECTURE.md
    └── DATA_DICTIONARY.md
```

---

## What the analysis found

### 1. The funnel is not the funnel the event names imply

Collapsing all sessions to a reach-pattern signature returns **exactly six
archetypes**. `product` appears in **100%** of sessions; `home` in **12.91%**.
Homepage is not the entry point, so the real ladder is **Product → Cart →
Purchase**.

| Signature | Journey | Share |
|---|---|---|
| `-DPC--` | dept → product → cart | 18.53% |
| `-DP---` | dept → product | 18.39% |
| `--P---` | product only | 18.37% |
| `--PC-X` | product → cart → **cancel** | 18.36% |
| `-DPCB-` | dept → product → cart → buy | 13.44% |
| `HDPCB-` | home → dept → product → cart → buy | 12.91% |

### 2. ⚠️ Lifetime funnel rates do not describe current performance

| Year | Sessions | Cart % | CVR | Abandon % |
|---|---|---|---|---|
| 2019 | 66,970 | 51.1 | **2.3** | 24.4 |
| 2022 | 79,898 | 59.1 | **17.9** | 20.6 |
| 2024 | 95,672 | 65.6 | **31.5** | 17.2 |
| 2026 | 95,163 | 78.7 | **55.7** | 10.7 |

Conversion rises **2.3% → 55.7%** on roughly flat traffic. **No real business
improves conversion 24×** — the archetype mix drifts across the generated data.
So the lifetime 26.32% is a blend over a changing mix, and this is reported as a
data-generation artifact, *not* as a growth story. Any cohort comparison in this
dataset must be time-matched.

### 3. Paid and organic traffic convert identically

| Channel | Sessions | CVR | Bonferroni p vs Organic |
|---|---|---|---|
| Facebook | 67,992 | 26.5546% | 1.000 |
| Organic | 34,396 | 26.4304% | — |
| Email | 306,720 | 26.3534% | 1.000 |
| YouTube | 68,225 | 26.2836% | 1.000 |
| Adwords | 203,617 | 26.1781% | 1.000 |

Two-sample Z-test, Adwords vs Organic: difference **−0.25%**, 95% CI
**[−0.76%, +0.25%]**, Cohen's h = −0.006, **p = 0.325**. Omnibus χ² across all
five: **p = 0.345**. The manual Z matched `statsmodels` to **10 decimal places**
(−0.9841737967).

*The drift in §2 does not confound this: all five channels sit within 0.4pp of
each other, so the archetype mix is balanced across channels.*

### 4. Two-thirds of US shipping distance is avoidable

Every SKU lives in **exactly one** DC (0 products in >1 DC), so picking-level
misallocation is impossible. The measurable inefficiency is one level up —
**SKU-to-DC network placement**, evaluated against **point-in-time** category
stock on the order date.

| Segment | Units | Actual km | Nearest stocked km | **Avoidable** |
|---|---|---|---|---|
| **US domestic** | 40,077 | 1,755 | 398 | **67.3%** |
| International | 139,094 | 9,917 | 8,638 | 12.8% |

### 5. Lead times carry no operational signal

Memphis vs Houston, Welch's t-test: difference **−0.12 h**, 95% CI
**[−0.59, +0.35]**, **p = 0.616**, Cohen's d = −0.006 (Mann-Whitney agrees,
p = 0.621).

The null result is explained by the distribution: `fulfillment_hours` is a
**discrete uniform draw over 0–71 h** (skew 0.001, excess kurtosis −1.194 vs
uniform's exact −1.200, 72 distinct integers). This is a generator property, not
evidence about warehouses — and it is stated as such rather than dressed up.

### 6. There is no weekly seasonality

| Test | Result |
|---|---|
| ANOVA across weekdays | F = 0.146, **p = 0.990** |
| Kruskal–Wallis | **p = 0.978** |
| Variance explained (η²) | **0.152%** |
| ACF lag-7 (differenced log) | −0.067 |

The plan specified `seasonal_periods=7`. It would have fit pure noise. A 6-model
bake-off with a **parsimony tie-break** selected non-seasonal models, beating the
seasonal-naive baseline by **+23.0% to +27.5% RMSE**.

---

## Business recommendations

Each is sized on **trailing twelve months** (2025-08-07 → 2026-08-06, excluding
the contaminated tail): 68,661 units, **$3.67M net revenue**, **$1.90M gross
margin**, 47,326 orders, AOV **$76.97**, margin per order **$39.89**.

### 1 · Re-place SKUs across the DC network — **~$100K/yr recoverable**

US customers are served from **1,755 km** away when a DC holding the same
category sat **398 km** away — **67.3%** of the distance is avoidable. TTM
avoidable freight is **$252,272** (US) of **$1,078,428** (global).

**Action:** re-allocate the highest-velocity SKUs to the DCs nearest their demand.
Start with **Los Angeles**, the worst offender at **1,966 km** average excess.
A conservative 40% capture on the US lane is **~$101K/yr**, with no capex —
this is a slotting decision, not a network build.

**Confidence: high.** Distances come from real customer and DC coordinates via
`ST_DISTANCE`, and availability is checked at the order timestamp.

### 2 · Stop optimizing paid mix on conversion rate — **reallocate on CPA**

All five channels convert within **0.4pp**, and every pairwise test is
non-significant after Bonferroni correction. Adwords carries **6× Organic's
volume at a statistically identical rate**.

**Action:** conversion rate is not a decision variable here; **cost per acquisition
is**. Instrument channel spend (absent from this dataset) and re-run the test on
CPA. Until then, do not fund a channel on a CVR difference — there isn't one.

**Confidence: high** on the statistics, **blocked** on the ROI number: TheLook has
no spend data, so a dollar figure would be fabricated.

### 3 · Attack explicit cart abandonment — **~$66K/yr at 10% recovery**

**16,498** TTM sessions reached the cart and then fired an explicit `cancel` —
**16.3%** of all cart sessions. These are not passive drop-offs; the customer took
a deliberate abandon action, which makes them the most addressable segment on the
site.

**Action:** trigger a recovery sequence on the `--PC-X` archetype. At **$39.89**
margin per order, a **10%** recovery is **1,650 orders ≈ $66K/yr**; 20% doubles it.

**Confidence: medium.** The abandonment signal is solid, but §2's mix drift means
the historical abandonment rate is falling on its own — size the pilot on current-
year rates, not the lifetime average.

### 4 · Fund a win-back for At-Risk and Cannot-Lose-Them — **$869K of proven value**

**7,772** customers hold **$869,378** of historical gross margin but only
**$2,650** of modelled forward value — a **$866,728 retention gap**. They have
demonstrated willingness to pay; the model says they are gone.

**Action:** win-back campaign at a CAC ceiling of **$39.89** — the margin on a
single average order, so the campaign pays back on first purchase. These
customers average **$112** of historical margin each, so the payback is
comfortable even at low reactivation rates.

**Confidence: medium-high.** Segments and margins are real. The forward-value
model is a linear recency decay against a **627-day** lapse threshold derived
from the p80 of the observed inter-purchase gap — a modelling choice, stated.

### 5 · Activate the 20,105 never-purchased registrants — **~$40K/yr at 5%**

**20.1%** of the registered base has never ordered. They are kept in the model
rather than filtered out precisely because they are the largest single
activation pool.

**Action:** first-purchase incentive capped below the **$39.89** first-order
margin. Converting **5%** = 1,005 orders ≈ **$40K**, plus their onward LTV.

**Confidence: medium.** The population is exact; the 5% response rate is an
assumption, not a finding.

### 6 · Hold service level at 95% — the last four points cost **+41% working capital**

| Service level | Intimates | Jeans | Tops & Tees |
|---|---|---|---|
| 90% | $575 | $1,410 | $557 |
| **95%** | **$738** | **$1,812** | **$715** |
| 99% | $1,044 | $2,562 | $1,011 |

**Action:** stay at 95%. ⚠️ **And do not act on the absolute safety-stock figures.**
**81–94%** of their variance comes from the synthetic lead-time draw (§5). The
defensible floor — safety stock from demand variability alone — is **9.8 / 15.0 /
12.7 units**. The *method* transfers to real supplier data; these *magnitudes* do
not.

**Confidence: low on magnitude, high on method.** Stated plainly because the
alternative — quoting a confident number — would be misleading.

---

## Reproducing

```bash
python -m pip install -r requirements.txt
```

```bash
powershell -File deploy_views.ps1
```

```bash
python src/phase2_hypothesis_tests.py
```

```bash
python src/phase3_forecast_inventory.py
```

```bash
python src/build_powerbi_project.py && python src/validate_powerbi_project.py
```

Then open `powerbi/TheLook.pbip` in Power BI Desktop (enable the *Power BI
Project (.pbip)* preview first).

**Prerequisites:** Google Cloud SDK with Application Default Credentials
(`gcloud auth application-default login`) and BigQuery access. Costs stay inside
the 1 TB/month free tier; results cache to Parquet so re-runs scan **zero bytes**.

---

## Engineering notes

Details in **[docs/PROJECT_LOG.md](docs/PROJECT_LOG.md)** — the full 12-section log.

- **Timezone discipline.** Every conversion uses explicit `DATE(ts, "UTC")`; every
  elapsed time uses timezone-invariant `TIMESTAMP_DIFF`. An assertion proves
  **0 mismatched days** against `TIMESTAMP_TRUNC`.
- **Reproducibility.** A pinned `ANALYSIS_DATE` bounds the future edge — but
  TheLook also **mutates history**, so absolute counts drift between runs
  (documented in §8.2). Ratios are stable to ~0.1pp.
- **Query cost.** A few hundred MB per full refresh; Parquet caching makes
  re-runs free.
- **Platform.** This machine's WMI service hangs, which silently blocked `pip`,
  `scipy`, and `google-auth` (all via `platform.system()`). Diagnosed with
  `faulthandler` stack traces and fixed in `src/_wmi_guard.py` using
  `platform`'s own documented `OSError` fallback.

---

## Honest limitations

1. **`fulfillment_hours` is synthetic** — a uniform draw. All lead-time inference
   and 81–94% of safety-stock variance inherit that.
2. **The session↔order link is probabilistic**, not a key — a mutual-nearest-
   neighbour match graded by `order_link_confidence`.
3. **Funnel rates drift over time** by construction (§2). Time-match any cohort
   comparison.
4. **No marketing spend exists**, so CPA, ROAS and LTV:CAC cannot be computed —
   only parameterised as what-if inputs.
5. **The Power BI project has not been opened in Desktop** (not installed on the
   build machine). 481 static checks pass; that proves internal consistency, not
   that Desktop accepts it. See `powerbi/README.md` for the manual fallback.
