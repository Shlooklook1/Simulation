"""
Run the experiment: N_WEEKS weeks under each policy, then save tables and figures.

Usage:
    python3 run.py                 # 50 weeks, both policies
    python3 run.py --weeks 5       # quick check
"""
from __future__ import annotations

import argparse
import time
import warnings
from pathlib import Path

import pandas as pd

import config as C
from policies import POLICIES
from simulation import simulate_week
from stats import summarize

OUT = Path(__file__).parent / "results"


def run_policy(policy_cls, weeks: int, seed: int):
    return [simulate_week(w, policy_cls, seed) for w in range(weeks)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--weeks", type=int, default=C.N_WEEKS)
    ap.add_argument("--seed", type=int, default=C.SEED)
    ap.add_argument("--no-plots", action="store_true")
    args = ap.parse_args()

    warnings.filterwarnings("ignore", category=RuntimeWarning)   # empty cells -> NaN
    OUT.mkdir(exist_ok=True)

    tables: dict[str, list[pd.DataFrame]] = {}
    for name, cls in POLICIES.items():
        t0 = time.time()
        weeks = run_policy(cls, args.weeks, args.seed)
        print(f"policy {name}: {args.weeks} weeks in {time.time() - t0:.1f}s")
        for measure, df in summarize(weeks, name).items():
            tables.setdefault(measure, []).append(df)

    results = {m: pd.concat(dfs, ignore_index=True) for m, dfs in tables.items()}
    for m, df in results.items():
        df.to_csv(OUT / f"{m}.csv", index=False)

    pd.set_option("display.width", 140)
    for m in ("summary", "util", "delay_day", "delay_slot", "occ_room", "hint_wait",
              "success_diff", "success_skill"):
        df = results[m]
        key = [c for c in df.columns if c not in ("policy", "mean", "ci")][0]
        wide = df.pivot(index=key, columns="policy", values=["mean", "ci"])
        wide = wide.reindex(df[key].unique())
        print(f"\n=== {m} ===")
        print(wide.round(3).to_string())

    if not args.no_plots:
        from plots import make_all
        make_all(results, OUT / "figures")
        print(f"\nfigures saved to {OUT / 'figures'}")


if __name__ == "__main__":
    main()
