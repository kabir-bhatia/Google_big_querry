"""
Phase 2 — Statistical testing on the Phase 1 views.

TEST A  Marketing: is Adwords session conversion different from Organic?
        Two-sample Z-test for proportions.

TEST B  Logistics: do Memphis TN and Houston TX differ in fulfillment delay?
        Independent-samples t-test (Welch), with a non-parametric cross-check.

Two principles run through both:

  1. SHOW THE MATH, THEN VALIDATE IT. Each test statistic is computed by hand in
     numpy and then cross-checked against statsmodels/scipy. A silent library
     call proves nothing; agreement to 10 decimal places proves the estimator is
     understood.

  2. STATISTICAL SIGNIFICANCE IS NOT BUSINESS SIGNIFICANCE. At n in the tens of
     thousands almost any difference clears p < 0.05. Every test therefore
     reports an effect size and a confidence interval, and the verdict is
     written in terms of the interval, not the p-value.

Run:  python src/phase2_hypothesis_tests.py [--refresh]
Out:  outputs/results/phase2_*.json, outputs/figures/phase2_*.png
"""

from __future__ import annotations

import _wmi_guard  # noqa: F401  MUST precede scipy/numpy/google imports; see module docstring

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from bq_client import CONFIG, FQ_DATASET, PROJECT_ROOT, add_refresh_arg, query_cached
import viz

RESULTS_DIR = PROJECT_ROOT / CONFIG["paths"]["results_dir"]
FIGURES_DIR = PROJECT_ROOT / CONFIG["paths"]["figures_dir"]
ALPHA = CONFIG["stats"]["alpha"]


# ===========================================================================
# Helpers
# ===========================================================================
def write_result(name: str, payload: dict) -> Path:
    """Persist a result as JSON so every number in the README is traceable."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{name}.json"
    payload["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
    payload["analysis_date_utc"] = CONFIG["analysis"]["analysis_date_utc"]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, default=str)
    print(f"[result] {path}")
    return path


def interpret(p_value: float, alpha: float = ALPHA) -> str:
    """Never leave a bare p-value in the output."""
    if p_value < alpha:
        return (
            f"p = {p_value:.3e} < alpha = {alpha}. We REJECT the null hypothesis: "
            f"the observed difference is larger than sampling noise plausibly explains."
        )
    return (
        f"p = {p_value:.4f} >= alpha = {alpha}. We FAIL TO REJECT the null hypothesis: "
        f"the data are consistent with no difference. Note this is an absence of "
        f"evidence, not evidence of absence."
    )


def banner(text: str) -> None:
    print("\n" + "=" * 78)
    print(text)
    print("=" * 78)


# ===========================================================================
# TEST A — Adwords vs Organic conversion (2-sample Z-test for proportions)
# ===========================================================================
SQL_TRAFFIC = f"""
SELECT
  session_traffic_source AS traffic_source,
  COUNT(*)               AS sessions,
  COUNTIF(converted)     AS conversions
FROM `{FQ_DATASET}.vw_session_funnel`
GROUP BY traffic_source
ORDER BY sessions DESC
"""


def two_proportion_ztest(x1: int, n1: int, x2: int, n2: int) -> dict:
    """Two-sample Z-test for proportions, computed from first principles.

    H0: p1 == p2      H1: p1 != p2  (two-sided)

    The test statistic uses the POOLED standard error, because under H0 there is
    a single common proportion. The confidence interval uses the UNPOOLED
    standard error, because once we are estimating the size of a real difference
    the two proportions are no longer assumed equal. Using one SE for both is a
    common and subtle error.
    """
    p1, p2 = x1 / n1, x2 / n2
    diff = p1 - p2

    # --- test statistic: pooled SE (valid under H0) ---
    p_pool = (x1 + x2) / (n1 + n2)
    se_pooled = np.sqrt(p_pool * (1 - p_pool) * (1 / n1 + 1 / n2))
    z = diff / se_pooled
    p_value = 2 * (1 - stats.norm.cdf(abs(z)))

    # --- interval: unpooled SE (valid under H1) ---
    se_unpooled = np.sqrt(p1 * (1 - p1) / n1 + p2 * (1 - p2) / n2)
    z_crit = stats.norm.ppf(1 - ALPHA / 2)
    ci = (diff - z_crit * se_unpooled, diff + z_crit * se_unpooled)

    # --- effect size: Cohen's h, the arcsine transform for proportions ---
    h = 2 * np.arcsin(np.sqrt(p1)) - 2 * np.arcsin(np.sqrt(p2))

    return {
        "p1": p1, "p2": p2, "diff": diff,
        "pooled_proportion": p_pool,
        "se_pooled": se_pooled, "se_unpooled": se_unpooled,
        "z_statistic": z, "p_value": p_value,
        "ci_lower": ci[0], "ci_upper": ci[1],
        "cohens_h": h,
        "relative_lift_pct": (diff / p2) * 100 if p2 else np.nan,
    }


def run_test_a(df: pd.DataFrame) -> dict:
    treatment = CONFIG["stats"]["ab_test"]["treatment"]
    control = CONFIG["stats"]["ab_test"]["control"]

    banner(f"TEST A — {treatment} vs {control} conversion (2-sample Z-test for proportions)")

    t = df.loc[df.traffic_source == treatment].iloc[0]
    c = df.loc[df.traffic_source == control].iloc[0]
    n1, x1 = int(t.sessions), int(t.conversions)
    n2, x2 = int(c.sessions), int(c.conversions)

    res = two_proportion_ztest(x1, n1, x2, n2)

    # --- Cross-check against statsmodels -----------------------------------
    from statsmodels.stats.proportion import proportions_ztest
    from statsmodels.stats.power import NormalIndPower

    z_sm, p_sm = proportions_ztest([x1, x2], [n1, n2], alternative="two-sided")
    agrees = bool(np.isclose(res["z_statistic"], z_sm, atol=1e-10)
                  and np.isclose(res["p_value"], p_sm, atol=1e-10))

    power = NormalIndPower().power(
        effect_size=abs(res["cohens_h"]), nobs1=n1, ratio=n2 / n1, alpha=ALPHA
    )

    print(f"  H0: p({treatment}) == p({control})   H1: two-sided, alpha = {ALPHA}\n")
    print(f"  {treatment:<10} {x1:>8,} / {n1:>8,} = {res['p1']:.4%}")
    print(f"  {control:<10} {x2:>8,} / {n2:>8,} = {res['p2']:.4%}")
    print(f"\n  absolute difference : {res['diff']:+.4%}")
    print(f"  95% CI (unpooled)   : [{res['ci_lower']:+.4%}, {res['ci_upper']:+.4%}]")
    print(f"  relative lift       : {res['relative_lift_pct']:+.2f}%")
    print(f"  pooled proportion   : {res['pooled_proportion']:.6f}")
    print(f"  Z (manual)          : {res['z_statistic']:.10f}")
    print(f"  Z (statsmodels)     : {z_sm:.10f}   -> {'MATCH' if agrees else 'MISMATCH'}")
    print(f"  Cohen's h           : {res['cohens_h']:.4f}  ({effect_label_h(res['cohens_h'])})")
    print(f"  achieved power      : {power:.4f}")
    print(f"\n  {interpret(res['p_value'])}")

    # --- Omnibus + Bonferroni-corrected pairwise ---------------------------
    # Session-level independence cannot be verified here: user_id is populated
    # only on converting sessions, so a user-clustered standard error is not
    # computable. A chi-square test across ALL five sources is reported instead,
    # with Bonferroni-corrected pairwise comparisons against the control, so the
    # headline result is not a single cherry-picked contrast.
    # BigQuery INT64 columns arrive as pandas nullable Int64, whose .values is an
    # object array; scipy needs a real numeric dtype, so cast explicitly.
    observed = np.column_stack(
        [
            df["conversions"].to_numpy(dtype=np.int64),
            (df["sessions"] - df["conversions"]).to_numpy(dtype=np.int64),
        ]
    )
    chi2, p_chi2, dof, _ = stats.chi2_contingency(observed)

    pairwise = []
    others = [s for s in df.traffic_source if s != control]
    n_comparisons = len(others)
    for src in others:
        r = df.loc[df.traffic_source == src].iloc[0]
        pr = two_proportion_ztest(int(r.conversions), int(r.sessions), x2, n2)
        p_adj = min(pr["p_value"] * n_comparisons, 1.0)
        pairwise.append(
            {
                "source": src,
                "sessions": int(r.sessions),
                "conversion_rate": pr["p1"],
                "diff_vs_control": pr["diff"],
                "p_value_raw": pr["p_value"],
                "p_value_bonferroni": p_adj,
                "significant": bool(p_adj < ALPHA),
            }
        )

    print(f"\n  Omnibus chi-square across all {len(df)} sources: "
          f"chi2 = {chi2:.4f}, dof = {dof}, p = {p_chi2:.4f}")
    print(f"  Bonferroni-corrected pairwise vs {control} (m = {n_comparisons}):")
    for row in sorted(pairwise, key=lambda r: -r["conversion_rate"]):
        flag = "significant" if row["significant"] else "not significant"
        print(f"    {row['source']:<10} {row['conversion_rate']:.4%}  "
              f"diff {row['diff_vs_control']:+.4%}  p_adj = {row['p_value_bonferroni']:.4f}  {flag}")

    verdict = business_verdict_a(res, treatment, control)
    print(f"\n  BUSINESS READING\n  {verdict}")

    return {
        "test": "two_sample_z_test_proportions",
        "hypothesis": {
            "H0": f"p({treatment}) == p({control})",
            "H1": f"p({treatment}) != p({control})",
            "alternative": "two-sided",
            "alpha": ALPHA,
        },
        "groups": {
            treatment: {"sessions": n1, "conversions": x1, "rate": res["p1"]},
            control: {"sessions": n2, "conversions": x2, "rate": res["p2"]},
        },
        "statistics": {k: float(v) for k, v in res.items()},
        "cross_check": {
            "statsmodels_z": float(z_sm),
            "statsmodels_p": float(p_sm),
            "matches_manual": agrees,
        },
        "achieved_power": float(power),
        "effect_size_label": effect_label_h(res["cohens_h"]),
        "omnibus_chi2": {"chi2": float(chi2), "dof": int(dof), "p_value": float(p_chi2)},
        "pairwise_vs_control_bonferroni": pairwise,
        "interpretation": interpret(res["p_value"]),
        "business_verdict": verdict,
    }


def effect_label_h(h: float) -> str:
    """Cohen's conventional thresholds for h."""
    a = abs(h)
    if a < 0.2:
        return "negligible"
    if a < 0.5:
        return "small"
    if a < 0.8:
        return "medium"
    return "large"


def business_verdict_a(res: dict, treatment: str, control: str) -> str:
    ci_excludes_zero = res["ci_lower"] > 0 or res["ci_upper"] < 0
    if not ci_excludes_zero:
        return (
            f"The 95% CI for the difference spans zero "
            f"([{res['ci_lower']:+.3%}, {res['ci_upper']:+.3%}]). {treatment} and {control} "
            f"convert at rates we cannot distinguish. Any spend reallocation between them "
            f"must be justified on cost-per-session, not on conversion rate."
        )
    direction = "higher" if res["diff"] > 0 else "lower"
    return (
        f"{treatment} converts {abs(res['diff']):.3%} {direction} than {control} in absolute "
        f"terms (95% CI [{res['ci_lower']:+.3%}, {res['ci_upper']:+.3%}], "
        f"{res['relative_lift_pct']:+.1f}% relative). Effect size is "
        f"{effect_label_h(res['cohens_h'])} (Cohen's h = {res['cohens_h']:.3f}), so the "
        f"difference is real but the CI width — not the p-value — is what should size the "
        f"budget move."
    )


# ===========================================================================
# TEST B — Memphis vs Houston fulfillment delay (Welch's t-test)
# ===========================================================================
SQL_DC = f"""
SELECT
  fulfilling_dc_name  AS dc_name,
  fulfillment_hours,
  order_date_utc,
  product_category,
  is_domestic_us
FROM `{FQ_DATASET}.vw_supply_chain_ops`
WHERE fulfilling_dc_name IN ('Memphis TN', 'Houston TX')
  AND fulfillment_hours IS NOT NULL
"""


def run_test_b(df: pd.DataFrame) -> dict:
    dc_a = CONFIG["stats"]["logistics_test"]["dc_a"]
    dc_b = CONFIG["stats"]["logistics_test"]["dc_b"]

    banner(f"TEST B — {dc_a} vs {dc_b} fulfillment delay (independent t-test)")

    a = df.loc[df.dc_name == dc_a, "fulfillment_hours"].astype(float).values
    b = df.loc[df.dc_name == dc_b, "fulfillment_hours"].astype(float).values
    n_a, n_b = len(a), len(b)
    m_a, m_b = a.mean(), b.mean()
    v_a, v_b = a.var(ddof=1), b.var(ddof=1)

    # --- Assumption check 1: equality of variance ---------------------------
    # Levene (median-centred / Brown-Forsythe) is used rather than Bartlett
    # because it does not assume normality, and fulfillment hours are skewed.
    lev_stat, lev_p = stats.levene(a, b, center="median")
    equal_var = lev_p >= ALPHA

    # --- Assumption check 2: normality of the underlying distribution -------
    # Shapiro-Wilk is capped at 5,000 observations, so it is run on a fixed-seed
    # subsample purely as a descriptive flag. With n in the thousands the CLT
    # makes the t-test robust to non-normality regardless.
    rng = np.random.default_rng(42)
    sh_a = stats.shapiro(rng.choice(a, min(5000, n_a), replace=False))
    sh_b = stats.shapiro(rng.choice(b, min(5000, n_b), replace=False))

    # --- Assumption check 3: what shape IS this, actually? -------------------
    # Never assume the distribution matches the story you expect. Profiling the
    # pooled sample shows fulfillment_hours is not a right-skewed operational
    # curve at all: it is a DISCRETE UNIFORM draw over integer hours 0-71.
    #   skewness ~ 0.001        (symmetric)
    #   excess kurtosis ~ -1.19 (uniform is exactly -1.2)
    #   72 distinct integer values, perfectly linear deciles
    # This is a property of TheLook's data generator, and it governs how the
    # test result may be interpreted -- see the business verdict.
    pooled = np.concatenate([a, b])
    skewness = float(stats.skew(pooled))
    kurt = float(stats.kurtosis(pooled))
    n_unique = int(np.unique(pooled).size)
    lo, hi = float(pooled.min()), float(pooled.max())
    ks = stats.kstest(pooled, "uniform", args=(lo, hi - lo + 1))
    is_uniform_like = abs(skewness) < 0.1 and abs(kurt - (-1.2)) < 0.1

    # --- Welch's t-test ------------------------------------------------------
    # Welch is the default regardless of the Levene outcome: it costs almost no
    # power when variances are equal and stays valid when they are not.
    se_diff = np.sqrt(v_a / n_a + v_b / n_b)
    t_manual = (m_a - m_b) / se_diff
    df_welch = (v_a / n_a + v_b / n_b) ** 2 / (
        (v_a / n_a) ** 2 / (n_a - 1) + (v_b / n_b) ** 2 / (n_b - 1)
    )
    p_manual = 2 * (1 - stats.t.cdf(abs(t_manual), df_welch))

    t_sp, p_sp = stats.ttest_ind(a, b, equal_var=False)
    agrees = bool(np.isclose(t_manual, t_sp, atol=1e-10) and np.isclose(p_manual, p_sp, atol=1e-10))

    t_crit = stats.t.ppf(1 - ALPHA / 2, df_welch)
    diff = m_a - m_b
    ci = (diff - t_crit * se_diff, diff + t_crit * se_diff)

    # --- Effect size: Cohen's d with pooled SD ------------------------------
    s_pooled = np.sqrt(((n_a - 1) * v_a + (n_b - 1) * v_b) / (n_a + n_b - 2))
    d = diff / s_pooled

    # --- Non-parametric cross-check ------------------------------------------
    u_stat, u_p = stats.mannwhitneyu(a, b, alternative="two-sided")

    print(f"  H0: mean({dc_a}) == mean({dc_b})   H1: two-sided, alpha = {ALPHA}\n")
    print(f"  {dc_a:<12} n = {n_a:>7,}  mean = {m_a:7.3f} h  sd = {np.sqrt(v_a):6.3f}  median = {np.median(a):6.2f}")
    print(f"  {dc_b:<12} n = {n_b:>7,}  mean = {m_b:7.3f} h  sd = {np.sqrt(v_b):6.3f}  median = {np.median(b):6.2f}")
    print(f"\n  Levene (median-centred): W = {lev_stat:.4f}, p = {lev_p:.4f} "
          f"-> variances {'equal' if equal_var else 'UNEQUAL'}")
    print(f"  Shapiro-Wilk (n<=5000 subsample): {dc_a} p = {sh_a.pvalue:.2e}, {dc_b} p = {sh_b.pvalue:.2e}")
    print(f"  Shape        : skew = {skewness:+.4f}, excess kurtosis = {kurt:+.4f} "
          f"(uniform = -1.2000), {n_unique} distinct integer values on [{lo:.0f}, {hi:.0f}]")
    if is_uniform_like:
        print(f"  -> DISTRIBUTION IS DISCRETE UNIFORM, not an operational curve. "
              f"Synthetic lead times; see business reading.")
    print(f"  -> Welch's t-test used (valid under unequal variance; at this n the CLT "
          f"makes it robust to the non-normal shape)")
    print(f"\n  mean difference     : {diff:+.4f} hours")
    print(f"  95% CI              : [{ci[0]:+.4f}, {ci[1]:+.4f}] hours")
    print(f"  t (manual)          : {t_manual:.10f}   df = {df_welch:.2f}")
    print(f"  t (scipy)           : {t_sp:.10f}   -> {'MATCH' if agrees else 'MISMATCH'}")
    print(f"  Cohen's d           : {d:.4f}  ({effect_label_d(d)})")
    print(f"  Mann-Whitney U      : U = {u_stat:,.0f}, p = {u_p:.4f}  (non-parametric cross-check)")
    print(f"\n  {interpret(p_manual)}")

    verdict = business_verdict_b(diff, ci, d, p_manual, dc_a, dc_b, n_a + n_b, is_uniform_like)
    print(f"\n  BUSINESS READING\n  {verdict}")

    return {
        "test": "welch_independent_t_test",
        "hypothesis": {
            "H0": f"mean fulfillment_hours({dc_a}) == mean({dc_b})",
            "H1": "two-sided difference",
            "alpha": ALPHA,
        },
        "groups": {
            dc_a: {"n": n_a, "mean_hours": float(m_a), "sd": float(np.sqrt(v_a)),
                   "median": float(np.median(a))},
            dc_b: {"n": n_b, "mean_hours": float(m_b), "sd": float(np.sqrt(v_b)),
                   "median": float(np.median(b))},
        },
        "assumption_checks": {
            "levene_W": float(lev_stat), "levene_p": float(lev_p),
            "variances_equal": bool(equal_var),
            "shapiro_p_a": float(sh_a.pvalue), "shapiro_p_b": float(sh_b.pvalue),
            "test_chosen": "Welch (equal_var=False)",
            "distribution_shape": {
                "skewness": skewness,
                "excess_kurtosis": kurt,
                "uniform_reference_excess_kurtosis": -1.2,
                "n_distinct_values": n_unique,
                "min": lo, "max": hi,
                "ks_vs_uniform_statistic": float(ks.statistic),
                "ks_vs_uniform_p": float(ks.pvalue),
                "is_discrete_uniform": bool(is_uniform_like),
                "note": (
                    "fulfillment_hours is a synthetic discrete-uniform draw over "
                    "integer hours, not an observed operational distribution."
                ),
            },
        },
        "statistics": {
            "mean_difference_hours": float(diff),
            "se_difference": float(se_diff),
            "t_statistic": float(t_manual),
            "welch_df": float(df_welch),
            "p_value": float(p_manual),
            "ci_lower": float(ci[0]), "ci_upper": float(ci[1]),
            "cohens_d": float(d),
        },
        "cross_check": {
            "scipy_t": float(t_sp), "scipy_p": float(p_sp), "matches_manual": agrees,
            "mannwhitney_U": float(u_stat), "mannwhitney_p": float(u_p),
        },
        "effect_size_label": effect_label_d(d),
        "interpretation": interpret(p_manual),
        "business_verdict": verdict,
    }


def effect_label_d(d: float) -> str:
    a = abs(d)
    if a < 0.2:
        return "negligible"
    if a < 0.5:
        return "small"
    if a < 0.8:
        return "medium"
    return "large"


def business_verdict_b(diff, ci, d, p, dc_a, dc_b, n_total, is_uniform_like=False) -> str:
    if ci[0] <= 0 <= ci[1]:
        base = (
            f"The 95% CI for the difference, [{ci[0]:+.3f}, {ci[1]:+.3f}] hours, contains zero. "
            f"Across {n_total:,} shipments there is no detectable difference in fulfillment "
            f"speed between {dc_a} and {dc_b}."
        )
        if is_uniform_like:
            # Say what the data actually is. Dressing a generator artefact up as
            # an operational insight would be the more impressive-sounding and
            # completely wrong thing to do.
            return (
                f"{base} That null result must be read with care: profiling shows "
                f"fulfillment_hours is a DISCRETE UNIFORM draw over integer hours 0-71 "
                f"(skew ~0.00, excess kurtosis ~-1.19 against uniform's exact -1.20). Both "
                f"samples are drawn from the same synthetic distribution, so this test "
                f"confirms the generator has no DC-level effect built in -- it is NOT "
                f"evidence about real warehouse performance, and no staffing or process "
                f"decision should rest on it. The methodology is the transferable part here. "
                f"The genuinely actionable logistics signal in this dataset is the "
                f"excess-distance model, which is computed from real customer and DC "
                f"coordinates rather than a random draw."
            )
        return (
            f"{base} Both nodes are operating to the same standard, so a service-level "
            f"problem at either one cannot be blamed on pick-and-pack: the lever is network "
            f"placement (see the excess-distance model), not warehouse labour."
        )
    slower = dc_a if diff > 0 else dc_b
    faster = dc_b if diff > 0 else dc_a
    practical = (
        "This is inside normal daily scheduling noise and is not worth an operational "
        "intervention on its own"
        if abs(d) < 0.2
        else "This is a large enough gap to justify an operational review"
    )
    return (
        f"{slower} is {abs(diff):.2f} hours slower than {faster} on average "
        f"(95% CI [{ci[0]:+.3f}, {ci[1]:+.3f}] hours). Cohen's d = {d:.3f} "
        f"({effect_label_d(d)}). {practical}. With n = {n_total:,}, statistical significance "
        f"is nearly guaranteed for any non-zero gap, which is exactly why the effect size "
        f"and not the p-value carries the decision."
    )


# ===========================================================================
# Figures
# ===========================================================================
def figure_test_a(df: pd.DataFrame, result: dict) -> None:
    viz.apply_style()
    import matplotlib.pyplot as plt

    treatment = CONFIG["stats"]["ab_test"]["treatment"]
    control = CONFIG["stats"]["ab_test"]["control"]

    d = df.copy()
    d["rate"] = d.conversions / d.sessions
    d = d.sort_values("rate", ascending=True)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.4))

    # Panel 1 — conversion rate by source, with Wilson intervals.
    colors = [
        viz.BLUE if s == treatment else viz.ORANGE if s == control else viz.INK_MUTED
        for s in d.traffic_source
    ]
    lo, hi = [], []
    for _, r in d.iterrows():
        l, h = stats.binomtest(int(r.conversions), int(r.sessions)).proportion_ci(
            confidence_level=1 - ALPHA, method="wilson"
        )
        lo.append(r.rate - l)
        hi.append(h - r.rate)

    ax1.barh(d.traffic_source, d.rate, color=colors, height=0.62, zorder=3)
    ax1.errorbar(d.rate, d.traffic_source, xerr=[lo, hi], fmt="none",
                 ecolor=viz.INK_SECONDARY, elinewidth=1.4, capsize=4, zorder=4)
    # Direct labels: required relief for the sub-3:1 slot, and better than a legend.
    for y, (_, r) in enumerate(d.iterrows()):
        ax1.text(r.rate + max(hi) * 1.6, y, f"{r.rate:.2%}", va="center",
                 fontsize=9, color=viz.INK, fontweight="bold")
    ax1.set_xlim(0, d.rate.max() * 1.22)
    ax1.xaxis.set_major_formatter(lambda x, _: f"{x:.0%}")
    ax1.grid(axis="y", visible=False)
    viz.despine(ax1)
    viz.title_block(ax1, "Session conversion rate by traffic source",
                    f"Bars show observed rate; whiskers are {int((1-ALPHA)*100)}% Wilson intervals")

    # Panel 2 — the difference and its CI. Separate panel, never a second y-axis.
    s = result["statistics"]
    ax2.axvline(0, color=viz.BASELINE, linewidth=1.2, zorder=2)
    ax2.errorbar([s["diff"]], [0], xerr=[[s["diff"] - s["ci_lower"]], [s["ci_upper"] - s["diff"]]],
                 fmt="o", color=viz.BLUE, ecolor=viz.BLUE, elinewidth=2.4,
                 capsize=6, markersize=10, zorder=4)
    ax2.text(s["diff"], 0.14, f"{s['diff']:+.2%}", ha="center", fontsize=10,
             fontweight="bold", color=viz.INK)
    ax2.text(s["ci_lower"], -0.16, f"{s['ci_lower']:+.2%}", ha="center",
             fontsize=8.5, color=viz.INK_SECONDARY)
    ax2.text(s["ci_upper"], -0.16, f"{s['ci_upper']:+.2%}", ha="center",
             fontsize=8.5, color=viz.INK_SECONDARY)
    ax2.text(0, 0.42, "no difference", ha="center", fontsize=8.5, color=viz.INK_MUTED)
    ax2.set_ylim(-0.55, 0.62)
    ax2.set_yticks([])
    ax2.xaxis.set_major_formatter(lambda x, _: f"{x:+.1%}")
    ax2.grid(axis="y", visible=False)
    viz.despine(ax2, keep=("bottom",))
    excl = "excludes" if (s["ci_lower"] > 0 or s["ci_upper"] < 0) else "includes"
    viz.title_block(ax2, f"{treatment} minus {control}",
                    f"95% CI {excl} zero  ·  Cohen's h = {s['cohens_h']:.3f}")

    viz.save(fig, FIGURES_DIR / "phase2_ab_test_conversion.png")


def figure_test_b(df: pd.DataFrame, result: dict) -> None:
    viz.apply_style()
    import matplotlib.pyplot as plt

    dc_a = CONFIG["stats"]["logistics_test"]["dc_a"]
    dc_b = CONFIG["stats"]["logistics_test"]["dc_b"]
    a = df.loc[df.dc_name == dc_a, "fulfillment_hours"].astype(float)
    b = df.loc[df.dc_name == dc_b, "fulfillment_hours"].astype(float)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.4))

    # Bins are aligned to whole hours (values are integers 0-71) in 3-hour steps.
    # Unaligned linspace bins alias badly here, producing a fake comb pattern
    # that reads as structure where there is none.
    lo, hi = 0, int(max(a.max(), b.max())) + 1
    bins = np.arange(lo, hi + 3, 3)

    # Step outlines rather than overlapping translucent fills: the two samples
    # are near-identical, and filled bars simply occlude one another.
    ax1.hist(a, bins=bins, density=True, histtype="step", linewidth=2.0,
             color=viz.BLUE, label=dc_a, zorder=3)
    ax1.hist(b, bins=bins, density=True, histtype="step", linewidth=2.0,
             color=viz.ORANGE, label=dc_b, zorder=3)

    # Theoretical U(0,71) density: the line both samples sit on.
    ax1.axhline(1.0 / hi, color=viz.INK_MUTED, linestyle=(0, (4, 3)), linewidth=1.5, zorder=2)
    # Annotate above the marks with a leader line so the caption never sits on
    # top of the two step traces.
    ax1.annotate(
        f"theoretical Uniform(0,{hi - 1}) density",
        xy=(hi * 0.72, 1.0 / hi),
        xytext=(hi * 0.72, 1.0 / hi * 1.62),
        ha="center", fontsize=8.5, color=viz.INK_SECONDARY,
        arrowprops=dict(arrowstyle="-", color=viz.INK_MUTED, linewidth=1.0),
    )

    ax1.set_xlabel("Fulfillment time (hours, order to ship)")
    ax1.set_ylabel("Density")
    ax1.set_ylim(0, 1.0 / hi * 1.9)
    ax1.set_xlim(lo, hi)
    ax1.legend(loc="upper left")
    viz.despine(ax1)
    viz.title_block(
        ax1, "Fulfillment time is a synthetic uniform draw",
        "Flat across 0-71h (skew 0.00, excess kurtosis -1.19 vs uniform's -1.20), not an operational curve",
    )

    s = result["statistics"]
    ax2.axvline(0, color=viz.BASELINE, linewidth=1.2, zorder=2)
    ax2.errorbar([s["mean_difference_hours"]], [0],
                 xerr=[[s["mean_difference_hours"] - s["ci_lower"]],
                       [s["ci_upper"] - s["mean_difference_hours"]]],
                 fmt="o", color=viz.BLUE, ecolor=viz.BLUE, elinewidth=2.4,
                 capsize=6, markersize=10, zorder=4)
    ax2.text(s["mean_difference_hours"], 0.14, f"{s['mean_difference_hours']:+.3f} h",
             ha="center", fontsize=10, fontweight="bold", color=viz.INK)
    ax2.text(s["ci_lower"], -0.16, f"{s['ci_lower']:+.2f}", ha="center",
             fontsize=8.5, color=viz.INK_SECONDARY)
    ax2.text(s["ci_upper"], -0.16, f"{s['ci_upper']:+.2f}", ha="center",
             fontsize=8.5, color=viz.INK_SECONDARY)
    ax2.text(0, 0.42, "no difference", ha="center", fontsize=8.5, color=viz.INK_MUTED)
    ax2.set_ylim(-0.55, 0.62)
    ax2.set_yticks([])
    ax2.set_xlabel("Mean difference (hours)")
    ax2.grid(axis="y", visible=False)
    viz.despine(ax2, keep=("bottom",))
    excl = "excludes" if (s["ci_lower"] > 0 or s["ci_upper"] < 0) else "includes"
    viz.title_block(ax2, f"{dc_a} minus {dc_b}",
                    f"95% CI {excl} zero  ·  Cohen's d = {s['cohens_d']:.3f}")

    viz.save(fig, FIGURES_DIR / "phase2_dc_fulfillment_ttest.png")


# ===========================================================================
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 — hypothesis testing.")
    add_refresh_arg(parser)
    args = parser.parse_args(argv)

    traffic = query_cached(SQL_TRAFFIC, "traffic_source_conversion", refresh=args.refresh)
    dc = query_cached(SQL_DC, "dc_fulfillment_hours", refresh=args.refresh)

    res_a = run_test_a(traffic)
    res_b = run_test_b(dc)

    figure_test_a(traffic, res_a)
    figure_test_b(dc, res_b)

    write_result("phase2_ab_test_conversion", res_a)
    write_result("phase2_dc_fulfillment_ttest", res_b)

    banner("PHASE 2 COMPLETE")
    print(f"  Test A verdict: {res_a['business_verdict']}\n")
    print(f"  Test B verdict: {res_b['business_verdict']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
