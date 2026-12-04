"""
Report support: paired comparison of the two policies, report-ready tables and figures.

Both policies are run on the same 50 weeks with common random numbers, so for every
measure we compare them week by week: diff_w = smart_w - base_w. The 95% CI of the mean
difference is much narrower than comparing the two separate CIs, and a difference is
significant when its CI does not contain 0.

Outputs (in results/report/):
    tables.md                  all tables in Markdown (paste into the report)
    <measure>.csv              the same tables as CSV
    paired_differences.png     "our policy minus base" for every measure, with 95% CI

Usage:
    python3 report.py
"""
from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pandas as pd

import config as C
from policies import BasePolicy, SmartPolicy
from simulation import simulate_week
from stats import AXES, _t_crit

OUT = Path(__file__).parent / "results" / "report"

# measure -> (title, unit, scale). scale 100 turns a fraction into percent / percentage points
TABLES = {
    "util":          ("1. Operator utilization by task type", "%", 100),
    "delay_day":     ("2. Average start delay by day", "min", 1),
    "delay_slot":    ("2. Average start delay by slot", "min", 1),
    "occ_room":      ("3. Share of operating hours with a game, by room", "%", 100),
    "occ_hour":      ("3. Share of operating hours with a game, by hour (all rooms)", "%", 100),
    "hint_wait":     ("4. Average wait from hint request to hint start", "min", 1),
    "success":       ("5. Success rate by room difficulty and group skill", "%", 100),
    "success_diff":  ("5. Success rate by room difficulty", "%", 100),
    "success_skill": ("5. Success rate by group skill", "%", 100),
    "summary":       ("General indicators", "", 1),
}
# indicators in the summary that are fractions (shown as %)
PCT_SUMMARY = {"rejection rate", "success rate", "hint requests cancelled", "operator utilization"}


def _mean_ci(values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Mean and 95% t-CI half-width over axis 0, ignoring NaN weeks."""
    n = np.sum(~np.isnan(values), axis=0)
    mean = np.nanmean(values, axis=0)
    sd = np.nanstd(values, axis=0, ddof=1)
    t = np.vectorize(_t_crit, otypes=[float])(n - 1)
    return mean, t * sd / np.sqrt(n)


def per_week(weeks) -> dict[str, np.ndarray]:
    """Stack each measure over weeks -> array (weeks, ...). Adds occupancy by hour over rooms."""
    ms = [w.measures() for w in weeks]
    out = {name: np.stack([m[name] for m in ms]) for name in AXES}
    out["occ_hour"] = out["occ_room_hour"].mean(axis=1)
    return out


def paired_table(base: np.ndarray, smart: np.ndarray, axes) -> pd.DataFrame:
    bm, bc = _mean_ci(base)
    sm, sc = _mean_ci(smart)
    dm, dc = _mean_ci(smart - base)
    rows = []
    for idx in np.ndindex(bm.shape):
        row = {ax: labels[i] for (ax, labels), i in zip(axes, idx)}
        row.update(base=bm[idx], base_ci=bc[idx], smart=sm[idx], smart_ci=sc[idx],
                   diff=dm[idx], diff_ci=dc[idx],
                   significant=bool(abs(dm[idx]) > dc[idx]))
        rows.append(row)
    return pd.DataFrame(rows)


def build_tables(weeks: int = C.N_WEEKS) -> dict[str, pd.DataFrame]:
    base = per_week([simulate_week(w, BasePolicy) for w in range(weeks)])
    smart = per_week([simulate_week(w, SmartPolicy) for w in range(weeks)])
    axes = dict(AXES, occ_hour=[AXES["occ_room_hour"][1]])
    return {name: paired_table(base[name], smart[name], axes[name]) for name in TABLES}


# ----------------------------------------------------------------------------
# Markdown
# ----------------------------------------------------------------------------
def _fmt(v, ci, scale, signed=False):
    if np.isnan(v):
        return "–"
    s = f"{v * scale:+.2f}" if signed else f"{v * scale:.2f}"
    return f"{s} ± {ci * scale:.2f}"


def to_markdown(tables: dict[str, pd.DataFrame]) -> str:
    lines = [
        "# Results tables - base policy vs. our policy",
        "",
        f"{C.N_WEEKS} simulated weeks per policy, same weeks for both (common random numbers).",
        "Values: mean ± 95% CI half-width over weeks. Difference = ours − base, computed week",
        "by week (paired). * = significant (the CI of the difference does not contain 0).",
        "",
    ]
    for name, (title, unit, scale) in TABLES.items():
        df = tables[name]
        keys = [c for c in df.columns if c not in
                ("base", "base_ci", "smart", "smart_ci", "diff", "diff_ci", "significant")]
        diff_unit = "pp" if unit == "%" else unit
        u = f" ({unit})" if unit else ""
        lines += [f"## {title}", ""]
        lines.append("| " + " | ".join(keys) + f" | Base{u} | Ours{u} | Difference"
                     + (f" ({diff_unit})" if diff_unit else "") + " |")
        lines.append("|" + "---|" * (len(keys) + 3))
        for _, r in df.iterrows():
            sc = scale
            if name == "summary":
                sc = 100 if r["metric"] in PCT_SUMMARY else 1
            star = " *" if r["significant"] else ""
            lines.append("| " + " | ".join(str(r[k]) for k in keys)
                         + f" | {_fmt(r.base, r.base_ci, sc)} | {_fmt(r.smart, r.smart_ci, sc)}"
                         + f" | {_fmt(r['diff'], r.diff_ci, sc, signed=True)}{star} |")
        lines.append("")
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# Figure: paired differences
# ----------------------------------------------------------------------------
def plot_differences(tables: dict[str, pd.DataFrame], path: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    s = tables["summary"].set_index("metric")
    panels = [
        ("1. Utilization (pp)", tables["util"], "task", 100),
        ("2. Start delay by day (min)", tables["delay_day"], "day", 1),
        ("3. Room occupancy (pp)", tables["occ_room"], "room", 100),
        ("4. Hint wait (min)", tables["hint_wait"], "independence", 1),
        ("5. Success rate (pp)",
         pd.concat([tables["success_diff"].rename(columns={"difficulty": "group"}),
                    tables["success_skill"].rename(columns={"skill": "group"})]), "group", 100),
        ("Operations", s.loc[["prep interruptions per day", "overtime per day (min)",
                              "avg start delay (min)"]].reset_index(), "metric", 1),
    ]
    fig, axes = plt.subplots(2, 3, figsize=(15, 8))
    for ax, (title, df, key, scale) in zip(axes.flat, panels):
        labels = list(df[key])
        y = np.arange(len(labels))[::-1]
        d, ci = df["diff"].to_numpy() * scale, df["diff_ci"].to_numpy() * scale
        colors = [_color(title, lab, v, sig) for v, sig, lab in zip(d, df["significant"], labels)]
        ax.errorbar(d, y, xerr=ci, fmt="none", ecolor="#555555", capsize=3)
        ax.scatter(d, y, c=colors, zorder=3, s=40)
        ax.axvline(0, color="black", lw=.8)
        ax.set_yticks(y, labels)
        ax.set_title(title, fontsize=11)
        ax.grid(axis="x", alpha=.3)
    fig.suptitle("Our policy − base policy (paired over 50 weeks, 95% CI)\n"
                 "green = significantly better, red = significantly worse, "
                 "blue = significant (no better/worse direction), grey = not significant", fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def lower_is_better(title: str, label: str) -> bool:
    """Delay, waits, interruptions and overtime: lower is better. Success: higher is better.
    Utilization and occupancy have no 'better' direction here (they depend on demand)."""
    return not title.startswith("5.")


def _color(title, label, value, significant):
    if not significant:
        return "#999999"
    if title.startswith(("1.", "3.")):
        return "#4C72B0"                  # neutral measures: significant but not good/bad
    better = value < 0 if lower_is_better(title, label) else value > 0
    return "#55A868" if better else "#C44E52"


def main():
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    OUT.mkdir(parents=True, exist_ok=True)
    tables = build_tables()
    for name, df in tables.items():
        df.to_csv(OUT / f"{name}.csv", index=False)
    (OUT / "tables.md").write_text(to_markdown(tables), encoding="utf-8")
    plot_differences(tables, OUT / "paired_differences.png")
    print(f"saved tables and figure to {OUT}")


if __name__ == "__main__":
    main()
