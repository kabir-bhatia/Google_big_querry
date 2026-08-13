"""
Phase 3 — Demand forecasting and safety-stock planning.

PART 1  Forecast 90 days of daily unit demand for the top 3 categories.
        A six-model bake-off (two naive benchmarks, random-walk-with-drift,
        Holt damped trend, ARIMA, and a seasonal Holt-Winters) selected on a
        90-day holdout by RMSE.

PART 2  Convert the forecast into an inventory policy: safety stock at a 95%
        service level, reorder point, EOQ, working capital, and a service-level
        sensitivity table.

THREE THINGS THIS SCRIPT REFUSES TO DO QUIETLY
----------------------------------------------
1. FORECAST ON CONTAMINATED DATA. The final days of the source data carry a
   generator artefact: daily volume ramps to ~5x the trailing median (1,525
   units on 2026-08-12 against a ~300/day norm) and those orders are almost all
   single-line (1.03 units/order vs a 1.45 norm). Training on that tail would
   project a fictitious demand explosion. The tail is detected by a stated rule
   and trimmed, and exactly which days were dropped is reported.

2. MODEL EXPONENTIAL GROWTH ON A LINEAR SCALE. Annual volume runs 1,540 ->
   5,120 -> 9,083 -> 14,290 -> 20,736 -> 30,144 -> 45,305, i.e. roughly +45%
   a year, and July 2026 is ~2.3x July 2025. Both models are therefore fitted
   on log1p and back-transformed; a damped trend prevents the growth term being
   extrapolated indefinitely.

3. ASSUME WEEKLY SEASONALITY BECAUSE DAILY RETAIL DATA "SHOULD" HAVE IT.
   It was tested, and it does not exist:
       day-of-week means      156.2 - 162.1 units (flat)
       one-way ANOVA          F = 0.1155, p = 0.9946
       Kruskal-Wallis         H = 0.7864, p = 0.9924
       variance explained     eta^2 = 0.120%
       ACF(lag 7) on diff-log -0.0038  (no spike; lag 6 = +0.032, lag 8 = -0.115)
   Fitting seasonal_periods=7 therefore fits pure noise. An earlier version of
   this script did exactly that, and the damage was visible: the seasonal-naive
   forecast replayed one arbitrary week's noise 13 times as a fake deterministic
   weekly cycle, with no trend, on a series growing ~45% a year. The seasonal
   models are retained in the bake-off ONLY as evidence that they do not help.

4. PRETEND SYNTHETIC LEAD TIMES ARE INFORMATIVE. Phase 2 established that
   fulfillment_hours is a discrete uniform draw over 0-71h. The safety-stock
   formula needs a lead-time variability term (sigma_L), and it is computed and
   reported -- but its contribution is decomposed and explicitly flagged as
   NON-INFERENTIAL. The demand-variability term, which rests on real order
   timestamps, is the part that carries signal.

Run:  python src/phase3_forecast_inventory.py [--refresh]
Out:  outputs/results/phase3_*.json, outputs/figures/phase3_*.png
"""

from __future__ import annotations

import _wmi_guard  # noqa: F401  MUST precede scipy/numpy/statsmodels; see module docstring

import argparse
import json
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from bq_client import CONFIG, FQ_DATASET, PROJECT_ROOT, add_refresh_arg, query_cached
import viz

warnings.filterwarnings("ignore")  # statsmodels convergence chatter

RESULTS_DIR = PROJECT_ROOT / CONFIG["paths"]["results_dir"]
FIGURES_DIR = PROJECT_ROOT / CONFIG["paths"]["figures_dir"]

FC = CONFIG["forecast"]
SC = CONFIG["supply_chain"]
HORIZON = FC["horizon_days"]
HOLDOUT = FC["holdout_days"]
PERIOD = FC["seasonal_period"]
TOP_N = FC["top_n_categories"]

# Tail-contamination rule (see docstring point 1).
TAIL_RATIO_THRESHOLD = 1.5
TAIL_BASELINE_WINDOW = 28


# ===========================================================================
# Queries
# ===========================================================================
SQL_DEMAND = f"""
SELECT
  order_date_utc,
  product_category,
  COUNT(*)                    AS units,
  ROUND(SUM(sale_price), 2)   AS revenue,
  ROUND(SUM(cost), 2)         AS cogs
FROM `{FQ_DATASET}.vw_supply_chain_ops`
GROUP BY order_date_utc, product_category
ORDER BY order_date_utc, product_category
"""

SQL_LEADTIME = f"""
SELECT
  product_category,
  COUNT(*)                                   AS n_shipments,
  AVG(fulfillment_hours)                     AS mean_lead_hours,
  STDDEV_SAMP(fulfillment_hours)             AS sd_lead_hours,
  AVG(cost)                                  AS avg_unit_cost,
  AVG(sale_price)                            AS avg_sale_price,
  AVG(sale_price - cost)                     AS avg_unit_margin
FROM `{FQ_DATASET}.vw_supply_chain_ops`
WHERE fulfillment_hours IS NOT NULL
GROUP BY product_category
"""


# ===========================================================================
# Helpers
# ===========================================================================
def banner(text: str) -> None:
    print("\n" + "=" * 78)
    print(text)
    print("=" * 78)


def write_result(name: str, payload: dict) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{name}.json"
    payload["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
    payload["analysis_date_utc"] = CONFIG["analysis"]["analysis_date_utc"]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, default=str)
    print(f"[result] {path}")
    return path


def mape(actual: np.ndarray, pred: np.ndarray) -> float:
    """Mean absolute percentage error over non-zero actuals.

    MAPE is undefined at zero. Daily category demand does hit zero in the early
    years, so the denominator is masked rather than fudged with an epsilon,
    which would silently invent enormous percentage errors.
    """
    mask = actual != 0
    if not mask.any():
        return float("nan")
    return float(np.mean(np.abs((actual[mask] - pred[mask]) / actual[mask])) * 100)


def rmse(actual: np.ndarray, pred: np.ndarray) -> float:
    return float(np.sqrt(np.mean((actual - pred) ** 2)))


def mae(actual: np.ndarray, pred: np.ndarray) -> float:
    return float(np.mean(np.abs(actual - pred)))


# ===========================================================================
# Data preparation
# ===========================================================================
def trim_contaminated_tail(total: pd.Series) -> tuple[pd.Timestamp, list, dict]:
    """Find the maximal contiguous run of final days that are anomalously high.

    Rule: a day is contaminated if its volume exceeds TAIL_RATIO_THRESHOLD times
    the median of the preceding TAIL_BASELINE_WINDOW days. Walking backwards
    from the end and stopping at the first clean day yields the trim point.

    This is a stated, reproducible rule rather than a hand-picked cutoff -- the
    difference between trimming data and cherry-picking it.
    """
    baseline = total.shift(1).rolling(TAIL_BASELINE_WINDOW, min_periods=7).median()
    ratio = total / baseline

    flagged = []
    for ts in reversed(total.index):
        r = ratio.get(ts, np.nan)
        if pd.notna(r) and r > TAIL_RATIO_THRESHOLD:
            flagged.append((ts, float(total[ts]), float(baseline[ts]), float(r)))
        else:
            break
    flagged.reverse()

    if not flagged:
        return total.index[-1], [], {"days_trimmed": 0}

    cutoff = flagged[0][0] - pd.Timedelta(days=1)
    detail = {
        "rule": (
            f"day > {TAIL_RATIO_THRESHOLD}x median of prior "
            f"{TAIL_BASELINE_WINDOW} days, maximal contiguous suffix"
        ),
        "days_trimmed": len(flagged),
        "trimmed": [
            {"date": str(d.date()), "units": u, "baseline_median": b, "ratio": round(r, 2)}
            for d, u, b, r in flagged
        ],
        "last_reliable_date": str(cutoff.date()),
    }
    return cutoff, flagged, detail


def prepare_series(demand: pd.DataFrame) -> tuple[dict, list, dict]:
    """Build a dense daily series per top-N category, on reliable dates only."""
    demand = demand.copy()
    demand["order_date_utc"] = pd.to_datetime(demand["order_date_utc"]).dt.tz_localize(None)

    total = demand.groupby("order_date_utc")["units"].sum().sort_index()
    total = total.asfreq("D", fill_value=0)

    cutoff, flagged, trim_detail = trim_contaminated_tail(total)

    banner("DATA PREPARATION")
    print(f"  Raw series      : {total.index.min().date()} -> {total.index.max().date()} "
          f"({len(total):,} days)")
    if flagged:
        print(f"  Contaminated tail detected ({trim_detail['rule']}):")
        for row in trim_detail["trimmed"]:
            print(f"    {row['date']}  units={row['units']:>6.0f}  "
                  f"baseline={row['baseline_median']:>6.1f}  ratio={row['ratio']:>5.2f}x")
        print(f"  -> training data truncated at {cutoff.date()}")
    else:
        print("  No contaminated tail detected.")

    demand = demand.loc[demand["order_date_utc"] <= cutoff]

    totals = (demand.groupby("product_category")["units"].sum()
              .sort_values(ascending=False))
    top = totals.head(TOP_N).index.tolist()
    print(f"\n  Top {TOP_N} categories by units:")
    for c in top:
        print(f"    {c:<32} {totals[c]:>7,} units")

    series = {}
    full_index = pd.date_range(demand["order_date_utc"].min(), cutoff, freq="D")
    for cat in top:
        s = (demand.loc[demand.product_category == cat]
             .set_index("order_date_utc")["units"]
             .reindex(full_index, fill_value=0)
             .astype(float))
        s.index.freq = "D"
        series[cat] = s

    print(f"\n  Modelling window: {full_index.min().date()} -> {full_index.max().date()} "
          f"({len(full_index):,} days), holdout = last {HOLDOUT} days")
    return series, top, trim_detail


# ===========================================================================
# Models
# ===========================================================================
BASELINE_NAME = "Seasonal naive (weekly)"

# Simplest first. Used by the parsimony tie-break in evaluate_category().
MODEL_COMPLEXITY = {
    "Naive (last value)": 1,
    "Random walk + drift (log1p)": 2,
    "Seasonal naive (weekly)": 3,
    "Holt damped trend (log1p)": 4,
    "ARIMA(1,1,1)+drift (log1p)": 5,
    "Holt-Winters +weekly (log1p)": 6,
}
PARSIMONY_TOLERANCE = 0.02  # 2% of the best holdout RMSE


def seasonality_diagnostic(s: pd.Series) -> dict:
    """Test for weekly seasonality instead of assuming it.

    Run on the recent regime only (2025 onward) so the strong growth trend does
    not contaminate the between-group comparison. Three independent angles:
    parametric ANOVA, non-parametric Kruskal-Wallis, and the lag-7
    autocorrelation of the differenced log series.
    """
    recent = s.loc["2025-01-01":]
    groups = [recent[recent.index.dayofweek == d].values for d in range(7)]
    groups = [g for g in groups if len(g) > 2]

    f_stat, f_p = stats.f_oneway(*groups)
    kw = stats.kruskal(*groups)

    grand = recent.mean()
    ss_between = sum(len(g) * (g.mean() - grand) ** 2 for g in groups)
    ss_total = float(((recent - grand) ** 2).sum())
    eta_sq = 100 * ss_between / ss_total if ss_total else float("nan")

    d = np.diff(np.log1p(recent.values))
    acf7 = float(np.corrcoef(d[:-PERIOD], d[PERIOD:])[0, 1])

    has_seasonality = bool(f_p < 0.05 and eta_sq > 1.0)
    return {
        "anova_F": float(f_stat), "anova_p": float(f_p),
        "kruskal_H": float(kw.statistic), "kruskal_p": float(kw.pvalue),
        "eta_squared_pct": float(eta_sq),
        "acf_lag7_diff_log": acf7,
        "weekly_seasonality_detected": has_seasonality,
        "dow_means": {int(d_): float(g.mean()) for d_, g in enumerate(groups)},
    }


def fit_naive_last(train: pd.Series, steps: int) -> np.ndarray:
    """Random walk: tomorrow equals today. The most basic benchmark there is."""
    return np.repeat(train.values[-1], steps)


def fit_seasonal_naive(train: pd.Series, steps: int) -> np.ndarray:
    """Repeat the last observed week.

    Retained as a benchmark, NOT as a serious candidate: with no real weekly
    signal (see seasonality_diagnostic) this replays one week's noise as if it
    were structure, and it carries no trend term at all.
    """
    last = train.values[-PERIOD:]
    return np.array([last[i % PERIOD] for i in range(steps)])


def fit_drift(train: pd.Series, steps: int) -> np.ndarray:
    """Random walk with drift on log1p: the standard benchmark for a trending series."""
    y = np.log1p(train.values)
    slope = (y[-1] - y[0]) / (len(y) - 1)
    return np.expm1(y[-1] + slope * np.arange(1, steps + 1))


def fit_holt_damped(train: pd.Series, steps: int):
    """Holt's linear method, damped, on log1p. No seasonal term.

    log1p stabilises variance under ~45%/yr exponential growth and keeps the
    back-transform non-negative. Damping stops the trend being extrapolated 90
    days out as though it ran forever -- the classic way a trend model
    embarrasses itself at a long horizon.
    """
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    model = ExponentialSmoothing(
        np.log1p(train.values),
        trend="add", damped_trend=True, seasonal=None,
        initialization_method="estimated",
    ).fit(optimized=True)
    return np.expm1(model.forecast(steps)), model


def fit_holt_winters_seasonal(train: pd.Series, steps: int):
    """Damped Holt-Winters WITH a weekly term — included to demonstrate it does not help."""
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    model = ExponentialSmoothing(
        np.log1p(train.values),
        trend="add", damped_trend=True, seasonal="add", seasonal_periods=PERIOD,
        initialization_method="estimated",
    ).fit(optimized=True)
    return np.expm1(model.forecast(steps)), model


def fit_arima(train: pd.Series, steps: int):
    """ARIMA(1,1,1) with drift on log1p. Non-seasonal, per the diagnostic."""
    from statsmodels.tsa.statespace.sarimax import SARIMAX

    model = SARIMAX(
        np.log1p(train.values), order=(1, 1, 1), trend="c",
        enforce_stationarity=False, enforce_invertibility=False,
    ).fit(disp=False)
    return np.expm1(model.forecast(steps)), model


def evaluate_category(cat: str, s: pd.Series) -> dict:
    """Run the bake-off on train, score on the holdout, select on RMSE."""
    train, test = s.iloc[:-HOLDOUT], s.iloc[-HOLDOUT:]
    actual = test.values

    candidates = {
        "Naive (last value)": (fit_naive_last(train, HOLDOUT), None),
        BASELINE_NAME: (fit_seasonal_naive(train, HOLDOUT), None),
        "Random walk + drift (log1p)": (fit_drift(train, HOLDOUT), None),
    }
    for name, fn in [
        ("Holt damped trend (log1p)", fit_holt_damped),
        ("Holt-Winters +weekly (log1p)", fit_holt_winters_seasonal),
        ("ARIMA(1,1,1)+drift (log1p)", fit_arima),
    ]:
        try:
            candidates[name] = fn(train, HOLDOUT)
        except Exception as exc:
            print(f"    {name} failed for {cat}: {exc}")

    scores = {}
    for name, (pred, _) in candidates.items():
        pred = np.clip(np.asarray(pred, dtype=float), 0, None)
        scores[name] = {
            "MAPE": mape(actual, pred),
            "RMSE": rmse(actual, pred),
            "MAE": mae(actual, pred),
        }

    # Selection on RMSE: MAPE is unstable when actuals are small integers, which
    # daily category demand often is.
    #
    # PARSIMONY TIE-BREAK. Raw argmin-RMSE picked the seasonal Holt-Winters for
    # two categories by margins of 0.6% and 0.14% -- differences far inside
    # holdout noise, and impossible to justify when the diagnostic puts weekly
    # variance at eta^2 = 0.15%. Selecting it anyway would stamp a spurious
    # weekly wiggle onto a 90-day production forecast. So: among models within
    # PARSIMONY_TOLERANCE of the best RMSE, take the SIMPLEST. This is the
    # standard one-standard-error style rule -- prefer the simpler model unless
    # the complex one earns its keep.
    best_rmse = min(s["RMSE"] for s in scores.values())
    contenders = [k for k, v in scores.items()
                  if v["RMSE"] <= best_rmse * (1 + PARSIMONY_TOLERANCE)]
    best = min(contenders, key=lambda k: (MODEL_COMPLEXITY.get(k, 99), scores[k]["RMSE"]))

    raw_best = min(scores, key=lambda k: scores[k]["RMSE"])
    baseline_rmse = scores[BASELINE_NAME]["RMSE"]
    improvement = (baseline_rmse - scores[best]["RMSE"]) / baseline_rmse * 100

    return {
        "category": cat,
        "scores": scores,
        "best_model": best,
        "lowest_rmse_model": raw_best,
        "parsimony_override": bool(raw_best != best),
        "contenders_within_tolerance": contenders,
        "holdout_actual": actual.tolist(),
        "baseline_rmse": baseline_rmse,
        "improvement_vs_baseline_pct": improvement,
    }


def forecast_future(cat: str, s: pd.Series, best_model: str, resid_sd: float) -> dict:
    """Refit the winning model on the full series and project HORIZON days.

    Prediction intervals are built from HOLDOUT residual spread rather than the
    model's own analytic variance. That is deliberate: the empirical interval
    reflects the error the model actually made on data it had not seen, which is
    the honest quantity for an inventory decision, and it is comparable across
    model families.
    """
    refit = {
        "Naive (last value)": lambda: fit_naive_last(s, HORIZON),
        BASELINE_NAME: lambda: fit_seasonal_naive(s, HORIZON),
        "Random walk + drift (log1p)": lambda: fit_drift(s, HORIZON),
        "Holt damped trend (log1p)": lambda: fit_holt_damped(s, HORIZON)[0],
        "Holt-Winters +weekly (log1p)": lambda: fit_holt_winters_seasonal(s, HORIZON)[0],
        "ARIMA(1,1,1)+drift (log1p)": lambda: fit_arima(s, HORIZON)[0],
    }
    point = refit[best_model]()

    point = np.clip(np.asarray(point, dtype=float), 0, None)
    z = stats.norm.ppf(0.975)
    lower = np.clip(point - z * resid_sd, 0, None)
    upper = point + z * resid_sd

    idx = pd.date_range(s.index[-1] + pd.Timedelta(days=1), periods=HORIZON, freq="D")
    return {
        "dates": [str(d.date()) for d in idx],
        "point": point.tolist(),
        "lower_95": lower.tolist(),
        "upper_95": upper.tolist(),
        "mean_daily": float(point.mean()),
        "total_horizon": float(point.sum()),
    }


# ===========================================================================
# Inventory policy
# ===========================================================================
def inventory_policy(cat: str, fc: dict, resid_sd: float, lead: pd.Series) -> dict:
    r"""Safety stock, reorder point, EOQ and working capital.

        SS = z * sqrt( L_bar * sigma_d^2  +  d_bar^2 * sigma_L^2 )
                       \_____________/      \_______________/
                        demand variability   lead-time variability

    Both terms are computed. They are also DECOMPOSED, because in this dataset
    they do not carry equal epistemic weight: sigma_d derives from real order
    timestamps, while sigma_L derives from a synthetic uniform draw (Phase 2).
    Reporting the split lets a reader see exactly how much of the recommendation
    rests on the trustworthy half.
    """
    z = stats.norm.ppf(SC["primary_service_level"])

    d_bar = fc["mean_daily"]                       # units/day
    sigma_d = resid_sd                             # units/day (forecast error)
    L_bar = float(lead["mean_lead_hours"]) / 24.0  # days
    sigma_L = float(lead["sd_lead_hours"]) / 24.0  # days

    demand_term = L_bar * sigma_d**2
    lead_term = (d_bar**2) * (sigma_L**2)
    ss = z * np.sqrt(demand_term + lead_term)

    # The defensible floor: safety stock from the demand term ALONE, i.e. what
    # the policy would be if lead time were deterministic. Because sigma_L here
    # is a generator artefact, this is the number a reader can actually trust,
    # and quoting both makes the exposure explicit rather than buried.
    ss_demand_only = z * np.sqrt(demand_term)

    rop = d_bar * L_bar + ss
    annual_demand = d_bar * 365.0
    unit_cost = float(lead["avg_unit_cost"])
    holding_cost = SC["holding_cost_rate_annual"] * unit_cost
    eoq = np.sqrt(2 * annual_demand * SC["order_placement_cost_usd"] / holding_cost)

    sensitivity = []
    for sl in SC["service_levels"]:
        z_sl = stats.norm.ppf(sl)
        ss_sl = z_sl * np.sqrt(demand_term + lead_term)
        sensitivity.append({
            "service_level": sl,
            "z": float(z_sl),
            "safety_stock_units": float(ss_sl),
            "working_capital_usd": float(ss_sl * unit_cost),
        })

    return {
        "category": cat,
        "inputs": {
            "mean_daily_demand_units": d_bar,
            "sigma_demand_units_per_day": sigma_d,
            "mean_lead_time_days": L_bar,
            "sd_lead_time_days": sigma_L,
            "service_level": SC["primary_service_level"],
            "z": float(z),
            "avg_unit_cost_usd": unit_cost,
        },
        "variance_decomposition": {
            "demand_term": float(demand_term),
            "lead_time_term": float(lead_term),
            "demand_share_pct": float(100 * demand_term / (demand_term + lead_term)),
            "lead_time_share_pct": float(100 * lead_term / (demand_term + lead_term)),
            "caveat": (
                "The lead-time term rests on fulfillment_hours, which Phase 2 showed "
                "to be a synthetic discrete-uniform draw over 0-71h. That term is "
                "NON-INFERENTIAL: the arithmetic is correct and the method transfers, "
                "but its magnitude reflects the data generator, not a real supplier. "
                "Only the demand term rests on observed behaviour."
            ),
        },
        "policy": {
            "safety_stock_units": float(ss),
            "safety_stock_demand_only_units": float(ss_demand_only),
            "safety_stock_demand_only_working_capital_usd": float(ss_demand_only * unit_cost),
            "reorder_point_units": float(rop),
            "cycle_stock_units": float(d_bar * L_bar),
            "eoq_units": float(eoq),
            "annual_demand_units": float(annual_demand),
            "safety_stock_working_capital_usd": float(ss * unit_cost),
            "days_of_cover": float(ss / d_bar) if d_bar else float("nan"),
        },
        "service_level_sensitivity": sensitivity,
    }


# ===========================================================================
# Figures
# ===========================================================================
def figure_forecasts(series: dict, evals: dict, forecasts: dict) -> None:
    viz.apply_style()
    import matplotlib.pyplot as plt

    cats = list(series.keys())
    fig, axes = plt.subplots(len(cats), 1, figsize=(11.5, 3.1 * len(cats)), sharex=True)
    if len(cats) == 1:
        axes = [axes]

    for ax, cat in zip(axes, cats):
        s = series[cat]
        hist = s.iloc[-180:]
        ax.plot(hist.index, hist.values, color=viz.INK_MUTED, linewidth=1.2,
                label="Actual", zorder=3)

        fc = forecasts[cat]
        fdates = pd.to_datetime(fc["dates"])
        ax.fill_between(fdates, fc["lower_95"], fc["upper_95"], color=viz.BLUE,
                        alpha=0.16, linewidth=0, zorder=2)
        ax.plot(fdates, fc["point"], color=viz.BLUE, linewidth=2.0,
                label="Forecast", zorder=4)
        ax.axvline(s.index[-1], color=viz.BASELINE, linestyle="--", linewidth=1.2, zorder=2)

        best = evals[cat]["best_model"]
        imp = evals[cat]["improvement_vs_baseline_pct"]
        ax.text(0.005, 0.93, cat, transform=ax.transAxes, fontsize=10.5,
                fontweight="bold", color=viz.INK, va="top")
        ax.text(0.005, 0.79,
                f"{best} · {imp:+.1f}% RMSE vs seasonal-naive",
                transform=ax.transAxes, fontsize=8.5, color=viz.INK_SECONDARY, va="top")
        ax.set_ylabel("Units/day")
        ax.set_ylim(bottom=0)
        viz.despine(ax)

    axes[0].legend(loc="upper right", ncol=2)
    axes[-1].set_xlabel("Date")
    axes[0].set_title("90-day demand forecast with 95% prediction intervals",
                      loc="left", pad=14, fontsize=12, fontweight="bold")
    viz.save(fig, FIGURES_DIR / "phase3_demand_forecast.png")


def figure_inventory(policies: list) -> None:
    viz.apply_style()
    import matplotlib.pyplot as plt

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.6))
    cats = [p["category"] for p in policies]
    y = np.arange(len(cats))

    # Panel 1 — where safety stock's variance actually comes from.
    dem = [p["variance_decomposition"]["demand_share_pct"] for p in policies]
    lead = [p["variance_decomposition"]["lead_time_share_pct"] for p in policies]
    ax1.barh(y, dem, color=viz.BLUE, height=0.55, zorder=3, label="Demand variability (real)")
    ax1.barh(y, lead, left=dem, color=viz.ORANGE, height=0.55, zorder=3,
             label="Lead-time variability (synthetic)")
    for i, (d, l) in enumerate(zip(dem, lead)):
        if d > 8:
            ax1.text(d / 2, i, f"{d:.0f}%", ha="center", va="center",
                     fontsize=9, color="white", fontweight="bold")
        if l > 8:
            ax1.text(d + l / 2, i, f"{l:.0f}%", ha="center", va="center",
                     fontsize=9, color="white", fontweight="bold")
    ax1.set_yticks(y, cats, fontsize=9)
    ax1.set_xlim(0, 100)
    ax1.set_xlabel("Share of safety-stock variance (%)")
    ax1.grid(axis="y", visible=False)
    ax1.legend(loc="lower center", bbox_to_anchor=(0.5, -0.34), ncol=1)
    viz.despine(ax1)
    viz.title_block(ax1, "What drives the safety stock",
                    "Only the blue share rests on observed demand behaviour")

    # Panel 2 — the executive trade-off: service level vs working capital.
    for i, p in enumerate(policies):
        sls = [s["service_level"] * 100 for s in p["service_level_sensitivity"]]
        wc = [s["working_capital_usd"] for s in p["service_level_sensitivity"]]
        ax2.plot(sls, wc, marker="o", color=viz.SERIES[i % 3], linewidth=2.0,
                 label=p["category"], zorder=3)
        # Stagger the end labels in POINT space, not data space: at 99% two of
        # the three series differ by ~$30 on a ~$2,100 axis, so a data-relative
        # offset cannot separate them.
        dy = [9, 0, -9][i % 3]
        ax2.annotate(f"${wc[-1]:,.0f}", xy=(sls[-1], wc[-1]),
                     xytext=(8, dy), textcoords="offset points",
                     fontsize=8.5, color=viz.INK, va="center", ha="left",
                     fontweight="bold")
    ax2.set_xlabel("Service level (%)")
    ax2.set_ylabel("Safety-stock working capital (USD)")
    ax2.set_xticks([90, 95, 99])
    ax2.set_xlim(88, 101.5)
    ax2.legend(loc="upper left")
    viz.despine(ax2)
    viz.title_block(ax2, "Cost of the last few points of service",
                    "Working capital rises non-linearly toward 99%")

    viz.save(fig, FIGURES_DIR / "phase3_inventory_policy.png")


# ===========================================================================
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Phase 3 — forecasting & inventory.")
    add_refresh_arg(parser)
    args = parser.parse_args(argv)

    demand = query_cached(SQL_DEMAND, "daily_demand_by_category", refresh=args.refresh)
    lead_df = query_cached(SQL_LEADTIME, "leadtime_by_category", refresh=args.refresh)
    lead_df = lead_df.set_index("product_category")

    series, top, trim_detail = prepare_series(demand)

    banner("SEASONALITY DIAGNOSTIC (tested, not assumed)")
    total_series = sum(series.values())
    seas = seasonality_diagnostic(total_series)
    print(f"  One-way ANOVA across weekdays : F = {seas['anova_F']:.4f}, p = {seas['anova_p']:.4f}")
    print(f"  Kruskal-Wallis                : H = {seas['kruskal_H']:.4f}, p = {seas['kruskal_p']:.4f}")
    print(f"  Variance explained by weekday : eta^2 = {seas['eta_squared_pct']:.3f}%")
    print(f"  ACF(lag {PERIOD}) of diff-log      : {seas['acf_lag7_diff_log']:+.4f}")
    if seas["weekly_seasonality_detected"]:
        print("  -> Weekly seasonality DETECTED; seasonal models are appropriate.")
    else:
        print("  -> NO weekly seasonality. Seasonal terms would fit noise; the")
        print("     seasonal models below are retained only as evidence of that.")

    banner("MODEL SELECTION (90-day holdout, selected on RMSE)")
    evals, forecasts, policies = {}, {}, []
    for cat in top:
        print(f"\n  {cat}")
        ev = evaluate_category(cat, series[cat])
        evals[cat] = ev
        print(f"    {'model':<32} {'MAPE':>8} {'RMSE':>8} {'MAE':>8}")
        for name, sc in ev["scores"].items():
            mark = "  <-- selected" if name == ev["best_model"] else ""
            print(f"    {name:<32} {sc['MAPE']:>7.1f}% {sc['RMSE']:>8.3f} "
                  f"{sc['MAE']:>8.3f}{mark}")
        print(f"    RMSE improvement vs baseline: {ev['improvement_vs_baseline_pct']:+.1f}%")
        if ev["parsimony_override"]:
            print(f"    parsimony tie-break: '{ev['lowest_rmse_model']}' had the lowest RMSE "
                  f"but only by <{PARSIMONY_TOLERANCE:.0%}; simpler model kept")

        resid_sd = ev["scores"][ev["best_model"]]["RMSE"]
        forecasts[cat] = forecast_future(cat, series[cat], ev["best_model"], resid_sd)
        policies.append(inventory_policy(cat, forecasts[cat], resid_sd, lead_df.loc[cat]))

    banner("INVENTORY POLICY (95% service level)")
    for p in policies:
        i, d, pol = p["inputs"], p["variance_decomposition"], p["policy"]
        print(f"\n  {p['category']}")
        print(f"    mean daily demand   : {i['mean_daily_demand_units']:8.2f} units/day")
        print(f"    sigma_demand        : {i['sigma_demand_units_per_day']:8.2f} units/day")
        print(f"    lead time           : {i['mean_lead_time_days']:8.2f} days "
              f"(sd {i['sd_lead_time_days']:.2f})")
        print(f"    SAFETY STOCK        : {pol['safety_stock_units']:8.1f} units "
              f"({pol['days_of_cover']:.1f} days of cover)")
        print(f"      of which trustworthy: {pol['safety_stock_demand_only_units']:8.1f} units "
              f"(demand variability only)")
        print(f"    reorder point       : {pol['reorder_point_units']:8.1f} units")
        print(f"    EOQ                 : {pol['eoq_units']:8.1f} units")
        print(f"    working capital     : ${pol['safety_stock_working_capital_usd']:>10,.0f}")
        print(f"    variance split      : demand {d['demand_share_pct']:.1f}%  |  "
              f"lead-time {d['lead_time_share_pct']:.1f}% (synthetic)")

    total_wc = sum(p["policy"]["safety_stock_working_capital_usd"] for p in policies)
    print(f"\n  Total safety-stock working capital across top {TOP_N}: ${total_wc:,.0f}")

    figure_forecasts(series, evals, forecasts)
    figure_inventory(policies)

    write_result("phase3_forecast_models", {
        "horizon_days": HORIZON, "holdout_days": HOLDOUT, "seasonal_period": PERIOD,
        "seasonality_diagnostic": seas,
        "tail_trim": trim_detail,
        "categories": top,
        "evaluation": {c: {k: v for k, v in e.items() if k != "holdout_predictions"}
                       for c, e in evals.items()},
        "forecasts": forecasts,
    })
    write_result("phase3_inventory_policy", {
        "service_level": SC["primary_service_level"],
        "freight_and_cost_assumptions": SC,
        "policies": policies,
        "total_safety_stock_working_capital_usd": total_wc,
    })

    banner("PHASE 3 COMPLETE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
