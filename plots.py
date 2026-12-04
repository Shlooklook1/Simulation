"""Figures for the report: each measure, base policy vs. our policy, with 95% CIs."""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

COLORS = {"base": "#4C72B0", "smart": "#DD8452"}
LABELS = {"base": "Base policy", "smart": "Our policy"}


def _bars(ax, df: pd.DataFrame, key: str, pct: bool = False):
    cats = list(df[key].unique())
    policies = list(df["policy"].unique())
    x = np.arange(len(cats))
    w = 0.8 / len(policies)
    k = 100 if pct else 1
    for i, p in enumerate(policies):
        d = df[df.policy == p].set_index(key).loc[cats]
        ax.bar(x + (i - (len(policies) - 1) / 2) * w, d["mean"] * k, w, yerr=d["ci"] * k,
               capsize=3, color=COLORS.get(p), label=LABELS.get(p, p))
    ax.set_xticks(x, cats)
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1))   # outside, right of the plot
    ax.grid(axis="y", alpha=.3)


def _lines(ax, df: pd.DataFrame, key: str, group: str | None = None, pct: bool = False):
    k = 100 if pct else 1
    cats = list(df[key].unique())
    for p in df["policy"].unique():
        sub = df[df.policy == p]
        groups = [None] if group is None else list(sub[group].unique())
        for gname in groups:
            d = sub if gname is None else sub[sub[group] == gname]
            d = d.set_index(key).loc[cats]
            style = "-" if p == "base" else "--"
            label = LABELS.get(p, p) + ("" if gname is None else f" - {gname}")
            ax.plot(cats, d["mean"] * k, style, marker="o", ms=3, label=label,
                    color=COLORS.get(p) if group is None else None)
            ax.fill_between(cats, (d["mean"] - d["ci"]) * k, (d["mean"] + d["ci"]) * k, alpha=.15)
    ax.grid(alpha=.3)
    ax.legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.01, 1))


def _heatmaps(fig, df, row, col, title, fmt="{:.1f}", k=1):
    policies = list(df["policy"].unique())
    axes = fig.subplots(1, len(policies))
    rows, cols = list(df[row].unique()), list(df[col].unique())
    vmax = np.nanmax(df["mean"]) * k
    for ax, p in zip(np.atleast_1d(axes), policies):
        m = df[df.policy == p].pivot(index=row, columns=col, values="mean").loc[rows, cols] * k
        im = ax.imshow(m.values, cmap="YlOrRd", vmin=0, vmax=vmax, aspect="auto")
        ax.set_xticks(range(len(cols)), cols, rotation=45, fontsize=8)
        ax.set_yticks(range(len(rows)), rows, fontsize=8)
        for (i, j), v in np.ndenumerate(m.values):
            if not np.isnan(v):
                ax.text(j, i, fmt.format(v), ha="center", va="center", fontsize=7)
        ax.set_title(f"{title} - {LABELS.get(p, p)}", fontsize=10)
    fig.colorbar(im, ax=axes, shrink=.8)


def make_all(results: dict[str, pd.DataFrame], outdir: Path):
    outdir.mkdir(parents=True, exist_ok=True)

    # 1. operator utilization by task type
    fig, ax = plt.subplots(figsize=(7, 4))
    _bars(ax, results["util"], "task", pct=True)
    ax.set_ylabel("% of on-shift time")
    ax.set_title("1. Operator utilization by task type")
    fig.tight_layout(); fig.savefig(outdir / "1_utilization.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    # 2. start delay: by day, by slot, and day x slot heatmap
    fig, axes = plt.subplots(1, 2, figsize=(12, 4))
    _bars(axes[0], results["delay_day"], "day")
    axes[0].set_ylabel("minutes"); axes[0].set_title("2. Avg start delay by day")
    _lines(axes[1], results["delay_slot"], "slot")
    axes[1].set_ylabel("minutes"); axes[1].set_title("2. Avg start delay by slot")
    axes[1].tick_params(axis="x", rotation=45)
    fig.tight_layout(); fig.savefig(outdir / "2_delay.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    fig = plt.figure(figsize=(13, 4))
    _heatmaps(fig, results["delay_day_slot"], "day", "slot", "Avg start delay (min)")
    fig.savefig(outdir / "2_delay_heatmap.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    # 3. room occupancy: by room, and by room x hour
    fig, axes = plt.subplots(1, 2, figsize=(13, 4))
    _bars(axes[0], results["occ_room"], "room", pct=True)
    axes[0].set_ylabel("% of operating hours"); axes[0].set_title("3. Room occupancy by room")
    _lines(axes[1], results["occ_room_hour"], "hour", group="room", pct=True)
    axes[1].set_ylabel("% of the hour"); axes[1].set_title("3. Room occupancy by hour")
    axes[1].tick_params(axis="x", rotation=45)
    fig.tight_layout(); fig.savefig(outdir / "3_occupancy.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    fig = plt.figure(figsize=(13, 3.5))
    _heatmaps(fig, results["occ_room_hour"], "room", "hour", "Occupancy %", fmt="{:.0f}", k=100)
    fig.savefig(outdir / "3_occupancy_heatmap.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    # 4. hint wait by independence
    fig, ax = plt.subplots(figsize=(7, 4))
    _bars(ax, results["hint_wait"], "independence")
    ax.set_ylabel("minutes"); ax.set_title("4. Avg wait from hint request to hint start")
    fig.tight_layout(); fig.savefig(outdir / "4_hint_wait.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    # 5. success rate by difficulty x skill
    fig, axes = plt.subplots(1, 2, figsize=(12, 4))
    _bars(axes[0], results["success_diff"], "difficulty", pct=True)
    axes[0].set_ylabel("% successful"); axes[0].set_title("5. Success rate by room difficulty")
    _bars(axes[1], results["success_skill"], "skill", pct=True)
    axes[1].set_ylabel("% successful"); axes[1].set_title("5. Success rate by group skill")
    fig.tight_layout(); fig.savefig(outdir / "5_success.png", dpi=150, bbox_inches="tight"); plt.close(fig)

    fig = plt.figure(figsize=(11, 3.5))
    _heatmaps(fig, results["success"], "difficulty", "skill", "Success %", fmt="{:.0f}", k=100)
    fig.savefig(outdir / "5_success_heatmap.png", dpi=150, bbox_inches="tight"); plt.close(fig)
