# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.9"]
# ///
"""Draw the speed chart on docs/guide/local-models.md.

    uv run scripts/local_models_chart.py

Writes a light and a dark SVG to docs/assets/charts/ matching the site's
palette and colour-blind-safe encoding (direct labels + fill patterns).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "assets" / "charts"

THEMES = {
  "light": {
    "surface": "#fbf7ee",
    "ink": "#1c1917",
    "ink2": "#52514e",
    "muted": "#6f6d67",
    "grid": "#e6e1d6",
    "axis": "#c3c2b7",
    "h100_fill": "#d7e6f7",
    "h100_edge": "#1d5fa0",
    "hosted_fill": "#eb6834",
    "hosted_edge": "#8f2f12",
    "mac_fill": "#e5dfd3",
    "mac_edge": "#3d3832",
    "pending_edge": "#6f6d67",
  },
  "dark": {
    "surface": "#1c1917",
    "ink": "#f5efe6",
    "ink2": "#c3c2b7",
    "muted": "#9a988f",
    "grid": "#2e2a27",
    "axis": "#4a4540",
    "h100_fill": "#1f3a59",
    "h100_edge": "#82b6ff",
    "hosted_fill": "#d95926",
    "hosted_edge": "#ffad85",
    "mac_fill": "#36312d",
    "mac_edge": "#d8d1c5",
    "pending_edge": "#9a988f",
  },
}


@dataclass(frozen=True)
class Row:
  label: str
  seconds: float | None
  annotation: str
  kind: str  # "h100" | "hosted" | "mac" | "pending"


# Measured on 1024x1024, 12 steps, seed 7 (short prompts unless noted).
# Diffusers BF16 steady-state range across prompts 2-6 is 3.1-4.5 s (mean 3.7 s;
# rewritten prompts mean 4.1 s).
ROWS: list[Row] = [
  Row("H100 · stable-diffusion.cpp (BF16)", 3.1, "3.1 s  (35.6 GiB)", "h100"),
  Row("H100 · diffusers (BF16)", 3.7, "3.1–4.5 s  (35.4 GiB)", "h100"),
  Row("H100 · stable-diffusion.cpp (Q4_K+Q4_K)", 6.4, "6.4 s  (13.0 GiB)", "h100"),
  Row("H100 · MLX 4-bit", 8.1, "8.1 s  (20.8 GiB)", "h100"),
  Row("Hosted · Nano Banana 3 (gdm:nb3)", 11.5, "11.5 s  (~$0.04)", "hosted"),
  Row("M4 Pro · MLX 4-bit (short prompts)", 181.6, "182 s  (14.4 GiB)", "mac"),
  Row("M4 Pro · MLX 4-bit (rewritten prompts)", 216.6, "217 s  (15.1 GiB)", "mac"),
  Row("M4 Pro · stable-diffusion.cpp (Q4_K)", None, "(measuring)", "pending"),
]

HATCH = {"h100": "///", "hosted": "", "mac": "..", "pending": ""}


def draw(theme: str) -> Path:
  t = THEMES[theme]
  plt.rcParams.update({
    "font.family": ["DejaVu Sans"],
    "font.size": 10,
    "svg.fonttype": "path",
    "svg.hashsalt": "genimg-local-models-chart",
    "hatch.linewidth": 0.9,
  })
  fig, ax = plt.subplots(figsize=(8.6, 4.7), dpi=100)
  fig.patch.set_alpha(0)
  ax.set_facecolor("none")

  rows = list(reversed(ROWS))
  y_positions = list(range(len(rows)))
  bar_height = 0.62

  for y, row in zip(y_positions, rows):
    if row.seconds is None:
      # Pending row: hollow dashed placeholder bar so the row stands out cleanly.
      ax.barh(
        y,
        24,
        height=bar_height,
        facecolor="none",
        edgecolor=t["pending_edge"],
        linewidth=1.2,
        linestyle="--",
        zorder=3,
      )
      ax.text(
        29,
        y,
        row.annotation,
        va="center",
        ha="left",
        fontsize=9.5,
        style="italic",
        color=t["muted"],
        zorder=4,
      )
    else:
      fill = t[f"{row.kind}_fill"]
      edge = t[f"{row.kind}_edge"]
      ax.barh(
        y,
        row.seconds,
        height=bar_height,
        facecolor=fill,
        edgecolor=edge,
        linewidth=1.1,
        hatch=HATCH[row.kind],
        zorder=3,
      )
      ax.text(
        row.seconds + 4.5,
        y,
        row.annotation,
        va="center",
        ha="left",
        fontsize=9.5,
        fontweight="bold" if row.kind == "hosted" else "normal",
        color=t["ink"],
        zorder=4,
      )

  ax.set_yticks(y_positions)
  ax.set_yticklabels([r.label for r in rows], fontsize=9.5, color=t["ink"])
  ax.set_xlim(0, 315)
  ax.set_xticks([0, 50, 100, 150, 200, 250])
  ax.set_xticklabels(["0 s", "50 s", "100 s", "150 s", "200 s", "250 s"])
  ax.grid(True, axis="x", color=t["grid"], linewidth=0.8)
  ax.set_axisbelow(True)
  for side in ("top", "right"):
    ax.spines[side].set_visible(False)
  for side in ("left", "bottom"):
    ax.spines[side].set_color(t["axis"])
  ax.tick_params(axis="x", colors=t["muted"], length=0, pad=6)
  ax.tick_params(axis="y", colors=t["ink"], length=0, pad=8)

  ax.set_xlabel(
    "Seconds per 1024×1024 image (Ideogram: 12 steps, seed 7; shorter is faster)",
    color=t["ink2"],
    fontsize=9.5,
    labelpad=8,
  )

  # Subtle divider between H100/hosted (fast, top) and M4 Pro (minutes, bottom).
  # In reversed order: indices 0,1,2 are M4 Pro; indices 3..7 are Hosted + H100.
  ax.axhline(2.5, color=t["axis"], linewidth=0.9, linestyle=":", zorder=2)

  # Title and subtitle anchored to the figure so they align cleanly with the y-labels.
  fig.text(
    0.02,
    0.96,
    "An H100 serves Ideogram 4.6 dev in seconds; an M4 Pro takes over 3 minutes",
    fontsize=12,
    fontweight="bold",
    color=t["ink"],
    ha="left",
    va="top",
  )
  fig.text(
    0.02,
    0.905,
    "Short prompts unless noted · peak GPU memory in brackets · prompt rewrite adds ~58 s on an H100",
    fontsize=9,
    color=t["muted"],
    ha="left",
    va="top",
  )

  handles = [
    Patch(facecolor=t["h100_fill"], edgecolor=t["h100_edge"], hatch="///", label="H100 80 GB GPU"),
    Patch(facecolor=t["hosted_fill"], edgecolor=t["hosted_edge"], label="Hosted API"),
    Patch(facecolor=t["mac_fill"], edgecolor=t["mac_edge"], hatch="..", label="48 GB M4 Pro MacBook"),
    Patch(facecolor="none", edgecolor=t["pending_edge"], linestyle="--", label="Pending measurement"),
  ]
  ax.legend(
    handles=handles,
    loc="lower right",
    bbox_to_anchor=(1.0, 1.01),
    ncol=4,
    frameon=False,
    fontsize=8.5,
    labelcolor=t["ink2"],
    handlelength=1.6,
    handletextpad=0.5,
    columnspacing=1.1,
  )

  fig.subplots_adjust(left=0.39, right=0.98, top=0.80, bottom=0.14)
  OUT.mkdir(parents=True, exist_ok=True)
  path = OUT / f"local-models-speed-{theme}.svg"
  fig.savefig(path, format="svg", transparent=True, metadata={"Date": None})
  plt.close(fig)
  return path


def main() -> None:
  for theme in ("light", "dark"):
    path = draw(theme)
    print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
  main()
