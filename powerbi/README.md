# Power BI project — TheLook Analytics

A complete Power BI **semantic model + report**, generated from the live BigQuery
views by `src/build_powerbi_project.py` and statically validated by
`src/validate_powerbi_project.py`.

```
powerbi/
├── TheLook.pbip                        <- open THIS in Power BI Desktop
├── TheLook.Dataset/
│   ├── definition.pbidataset
│   ├── model.bim                       9 tables · 7 relationships · 56 measures
│   └── diagramLayout.json
├── TheLook.Report/
│   ├── definition.pbir
│   └── report.json                     3 pages · 37 visuals
├── TheLook.pbids                       one-click BigQuery connection
├── measures.dax                        all 56 measures (manual fallback)
├── queries.m                           all 9 M queries (manual fallback)
└── README.md
```

---

## Why PBIP and not `.pbix`

A `.pbix` is a proprietary binary container whose `DataModel` part is a
serialised Analysis Services database. It cannot be authored by a script — only
Power BI Desktop can write one.

**PBIP** is Microsoft's official plain-text project format: the semantic model as
TMSL JSON, the report as JSON. Power BI Desktop opens it directly, and it is the
format Microsoft intends for source control — which is the right home for a model
whose DAX is reviewed like code.

Save-As from Desktop produces a `.pbix` in one click if you need the binary.

---

## How to open

1. **Enable the preview feature** (one time):
   Power BI Desktop → *File → Options and settings → Options → Preview features*
   → tick **Power BI Project (.pbip) save option** → restart Desktop.
2. **File → Open → Browse** → select `TheLook.pbip`.
3. When prompted for credentials, sign in to **Google BigQuery** with the account
   that has access to `claude-code-kabir-6035`.
4. **Refresh**. Import takes a few minutes: ~681k session rows and ~179k order
   lines.

> Desktop versions from mid-2024 use a newer folder layout (`.SemanticModel`
> instead of `.Dataset`). If prompted to upgrade the project format, accept —
> Desktop rewrites the folders and the model is unaffected.

---

## What's in the model

### Tables

| Table | Type | Grain | Source |
|---|---|---|---|
| `FactSessions` | Fact | one web session | `vw_session_funnel` |
| `FactOrderItems` | Fact | one shipped unit | `vw_supply_chain_ops` |
| `FactCustomerSnap` | Snapshot fact | one customer @ analysis date | `vw_customer_rfm_ltv` |
| `DimCustomer` | Dimension | one customer (+ Unknown) | `vw_customer_rfm_ltv` |
| `DimDate` | Dimension | one day, 2019–2026 | generated in M |
| `DimFunnelStage` | Disconnected | funnel rung | static |
| `ParamServiceLevel` | Disconnected | what-if, 0.80–0.99 | generated |
| `ParamCAC` | Disconnected | what-if, $5–$100 | generated |
| `_Measures` | Measure host | — | 1-row stub |

### Relationships

All **single-direction** (dimension filters fact). No bidirectional flags — with
two facts sharing `DimCustomer` they would create ambiguous filter paths.

| From | To | Active |
|---|---|---|
| `FactSessions[session_date_utc]` | `DimDate[Date]` | ✅ |
| `FactOrderItems[order_date_utc]` | `DimDate[Date]` | ✅ |
| `FactOrderItems[shipped_date]` | `DimDate[Date]` | ⬜ inactive (role-playing) |
| `FactOrderItems[delivered_date]` | `DimDate[Date]` | ⬜ inactive (role-playing) |
| `FactSessions[user_key]` | `DimCustomer[user_key]` | ✅ |
| `FactOrderItems[user_key]` | `DimCustomer[user_key]` | ✅ |
| `FactCustomerSnap[user_key]` | `DimCustomer[user_key]` | ✅ |

**There is deliberately no relationship between `FactSessions` and
`FactOrderItems`.** They sit at different grains and their linkage is a
probabilistic mutual-nearest-neighbour match, not a key. A fact-to-fact
relationship would produce plausible, wrong revenue-per-session figures.

### Measures

56 measures in `_Measures`, organised into display folders: **Base**, **Funnel**,
**Supply Chain**, **Inventory**, **Retention**. Every measure carries a format
string.

---

## Design decisions worth knowing before you edit

**Anonymous sessions use an Unknown member, not null.** 73% of sessions carry no
`user_id` — only purchase sessions are identified. A null foreign key would
silently drop those rows from every customer-filtered visual, understating
traffic roughly threefold. The M layer maps them to `user_key = -1`, and
`DimCustomer` carries a matching *"Anonymous / Not signed in"* row.

**`FactCustomerSnap` has no date relationship, on purpose.** It is a snapshot
taken at the pinned analysis date. Relating it to `DimDate` would let someone
filter to March 2024 and read an August 2026 LTV.

**PII never enters the model.** `email`, `first_name`, `last_name` are excluded at
the M layer, and the validator fails the build if they reappear.

**The lapse threshold is 627 days**, derived from the p80 of the observed
inter-purchase gap distribution — not the textbook 180, which would have
classified ~70% of the active base as churned.

---

## ⚠️ Read this before quoting the inventory numbers

`Safety Stock Units` is method-correct but **generator-driven**. In this dataset
`fulfillment_hours` is a synthetic discrete-uniform draw over 0–71 hours, so
**81–94% of the safety-stock variance comes from a random number generator**.

Use **`Safety Stock (Demand Only)`** as the defensible floor — it rests on demand
variability derived from real order timestamps. `Lead Time Share of Variance` is
on the Supply Chain page specifically so the exposure is visible.

Similarly, `LTV to CAC` uses **`Assumed CAC`** from a what-if slicer. TheLook
carries no marketing spend; a computed-looking CAC would be fabrication.

---

## Verification status — read this honestly

| Check | Status |
|---|---|
| All JSON parses (incl. embedded config strings) | ✅ verified |
| Relationship endpoints exist | ✅ verified |
| Every `Table[Column]` in every measure resolves | ✅ verified |
| Every `[Measure]` reference resolves, none circular | ✅ verified |
| Every visual's entities and fields exist | ✅ verified |
| No PII in model or M queries | ✅ verified |
| **Opens in Power BI Desktop** | ⚠️ **NOT verified** |
| **Refreshes against BigQuery** | ⚠️ **NOT verified** |
| **Visuals render as laid out** | ⚠️ **NOT verified** |

`python src/validate_powerbi_project.py` runs **481 checks** and they all pass.
That proves the project is internally consistent — which is what usually breaks a
generated model. It does **not** prove Desktop accepts it, because Power BI
Desktop is not installed on the machine that built this.

---

## Manual fallback (10 minutes)

If the PBIP does not open on your Desktop version, build it by hand — the two
generated scripts contain everything:

1. **Connect:** double-click `TheLook.pbids`, or *Get Data → Google BigQuery*.
2. **Load tables:** *Home → Transform data → Advanced Editor*, and paste each
   query from **`queries.m`** into a blank query. Name each query exactly as the
   header comment says (`FactSessions`, `FactOrderItems`, …).
3. **Relationships:** create the seven above in *Model view*. Set the two
   role-playing date relationships to **inactive**. Leave every cross-filter
   direction as **Single**.
4. **Mark the date table:** select `DimDate` → *Mark as date table* → `Date`.
5. **Measures:** create a blank table `_Measures`, then paste each measure from
   **`measures.dax`**. With Tabular Editor installed, the whole file can be
   applied in one pass instead.
6. **Build the pages** from the layouts in
   `../docs/PHASE4_POWERBI_ARCHITECTURE.md` §3.

---

## Regenerating

```bash
python src/build_powerbi_project.py
```

```bash
python src/validate_powerbi_project.py
```

Column definitions are read from the live views' `INFORMATION_SCHEMA`, so if a
view changes, regenerate and the model follows.
