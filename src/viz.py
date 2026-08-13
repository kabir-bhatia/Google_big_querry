"""
Shared chart styling.

The palette is not chosen by eye. These three categorical hues were run through
a CVD/contrast validator and clear every gate on the all-pairs list (worst-pair
CVD deltaE 9.2 deutan, normal-vision 24.0, both against the #fcfcfb surface).
Aqua sits at 2.74:1 contrast, below the 3:1 bar, so the relief rule applies:
every chart in this project carries visible direct labels rather than relying on
the legend swatch alone.

House rules enforced here (see anti-patterns):
  * never a dual y-axis — two measures of different scale get two panels;
  * recessive grid and axes, thin marks, no chartjunk;
  * direct labels on the values that carry the argument, not on every point.
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # headless: scripts must run without a display
import matplotlib.pyplot as plt

# --- Validated categorical slots (light mode) ------------------------------
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]  # blue, orange, aqua
BLUE, ORANGE, AQUA = SERIES

# --- Status (fixed, never themed) ------------------------------------------
GOOD = "#0ca30c"
WARNING = "#fab219"
CRITICAL = "#d03b3b"

# --- Chrome & ink ----------------------------------------------------------
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_SECONDARY = "#52514e"
INK_MUTED = "#898781"
GRID = "#e1e0d9"
BASELINE = "#c3c2b7"


def apply_style() -> None:
    """Global matplotlib defaults for every figure in the project."""
    plt.rcParams.update(
        {
            "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "font.family": ["Segoe UI", "DejaVu Sans", "sans-serif"],
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
            "axes.titlecolor": INK,
            "axes.labelcolor": INK_SECONDARY,
            "axes.labelsize": 9.5,
            "axes.edgecolor": BASELINE,
            "axes.linewidth": 1.0,
            "axes.grid": True,
            "axes.axisbelow": True,
            "grid.color": GRID,
            "grid.linewidth": 0.8,
            "xtick.color": INK_MUTED,
            "ytick.color": INK_MUTED,
            "xtick.labelsize": 9,
            "ytick.labelsize": 9,
            "legend.frameon": False,
            "legend.fontsize": 9,
            "lines.linewidth": 2.0,
            "lines.markersize": 8,
            "figure.dpi": 130,
        }
    )


def despine(ax, keep=("left", "bottom")) -> None:
    """Drop non-load-bearing spines so the data is the loudest thing on screen."""
    for side in ("top", "right", "left", "bottom"):
        ax.spines[side].set_visible(side in keep)


def title_block(ax, title: str, subtitle: str | None = None) -> None:
    """Bold title with an optional explanatory subtitle in secondary ink."""
    ax.set_title(title, loc="left", pad=18 if subtitle else 10)
    if subtitle:
        ax.text(
            0.0,
            1.02,
            subtitle,
            transform=ax.transAxes,
            fontsize=9,
            color=INK_SECONDARY,
            va="bottom",
        )


def save(fig, path: Path, tight: bool = True) -> Path:
    """Write a figure and report where it landed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if tight:
        fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    print(f"[figure] {path}")
    return path
