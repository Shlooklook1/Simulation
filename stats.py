"""
Collecting the performance measures.

WeekStats accumulates sums and counts during one simulated week. measures() turns them
into the 5 required measures (plus a few extra diagnostics) for that week. summarize()
averages a measure over the weeks with a 95% confidence interval: each week is one
independent replication.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

import config as C
from entities import BRIEFING, HINT, PREP, TASK_TYPES

SKILLS = list(C.SKILL_P)
INDEPS = list(C.INDEP_P)
ROOM_NAMES = [r[0] for r in C.ROOMS]
N_HOURS = math.ceil(C.CLOSE / 60)                                     # 13 hour bins
HOUR_CAP = np.array([min(60, C.CLOSE - 60 * h) for h in range(N_HOURS)], float)
HOUR_LABELS = [f"{10 + h}:00" for h in range(N_HOURS)]

# Exact two-sided 95% Student-t critical values t(0.975, df) for df = 1..50
_T975_DF = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
    16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
    21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595,
    26: 2.0555, 27: 2.0518, 28: 2.0484, 29: 2.0452, 30: 2.0423,
    31: 2.0395, 32: 2.0369, 33: 2.0345, 34: 2.0322, 35: 2.0301,
    36: 2.0281, 37: 2.0262, 38: 2.0244, 39: 2.0227, 40: 2.0211,
    41: 2.0195, 42: 2.0181, 43: 2.0167, 44: 2.0154, 45: 2.0141,
    46: 2.0129, 47: 2.0117, 48: 2.0106, 49: 2.0096, 50: 2.0086,
}


def _t_crit(df: int) -> float:
    if df < 1:
        return float("nan")
    if df in _T975_DF:
        return _T975_DF[df]
    return 1.95996 + 2.3723 / df + 2.8225 / (df * df)


class WeekStats:
    def __init__(self):
        self.busy = {t: 0.0 for t in TASK_TYPES}       # operator-minutes per task type
        self.on_shift = 0.0                            # operator-minutes on shift (incl. overtime)
        self.delay_sum = np.zeros((C.DAYS, len(C.SLOTS)))
        self.delay_n = np.zeros((C.DAYS, len(C.SLOTS)))
        self.play = np.zeros((len(C.ROOMS), N_HOURS))  # minutes of play per room per hour bin
        self.hint_wait_sum = dict.fromkeys(INDEPS, 0.0)
        self.hint_wait_n = dict.fromkeys(INDEPS, 0)
        self.games = np.zeros((len(C.DIFFICULTIES), len(SKILLS)))
        self.wins = np.zeros((len(C.DIFFICULTIES), len(SKILLS)))
        # diagnostics
        self.requests = 0
        self.rejected = 0
        self.hint_requests = 0
        self.hints_cancelled = 0
        self.prep_interruptions = 0
        self.overtime = 0.0                            # minutes after 22:30 summed over days

    # ---- recording (called by the simulation) ----
    def record_busy(self, task, minutes):
        self.busy[task] += minutes

    def record_delay(self, day, slot_idx, delay):
        self.delay_sum[day, slot_idx] += delay
        self.delay_n[day, slot_idx] += 1

    def record_hint_wait(self, indep, wait):
        self.hint_wait_sum[indep] += wait
        self.hint_wait_n[indep] += 1

    def record_game(self, room_idx, difficulty, skill, success, start, end):
        d, s = C.DIFFICULTIES.index(difficulty), SKILLS.index(skill)
        self.games[d, s] += 1
        self.wins[d, s] += success
        # play time inside official hours only, split into hour bins
        a, b = max(start, C.OPEN), min(end, C.CLOSE)
        while a < b:
            h = int(a // 60)
            nxt = min(b, (h + 1) * 60)
            self.play[room_idx, h] += nxt - a
            a = nxt

    # ---- measures of one week ----
    def measures(self) -> dict[str, np.ndarray]:
        with np.errstate(invalid="ignore", divide="ignore"):
            util = [self.busy[t] / self.on_shift for t in TASK_TYPES]
            hw_n = np.array([self.hint_wait_n[i] for i in INDEPS], float)
            hw_s = np.array([self.hint_wait_sum[i] for i in INDEPS])
            games = self.games.sum()
            return {
                # 1. operator utilization by task type
                "util": np.array(util + [sum(util)]),
                # 2. average delay of game start by day x slot, by day, by slot
                "delay_day_slot": self.delay_sum / self.delay_n,
                "delay_day": self.delay_sum.sum(1) / self.delay_n.sum(1),
                "delay_slot": self.delay_sum.sum(0) / self.delay_n.sum(0),
                # 3. % of official hours in which a game is played, by room x hour and by room
                "occ_room_hour": self.play / (C.DAYS * HOUR_CAP),
                "occ_room": self.play.sum(1) / (C.DAYS * C.CLOSE),
                # 4. average wait for a hint (answered requests) by independence
                "hint_wait": np.append(hw_s / hw_n, hw_s.sum() / hw_n.sum()),
                # 5. success rate by difficulty x skill, by difficulty, by skill
                "success": self.wins / self.games,
                "success_diff": self.wins.sum(1) / self.games.sum(1),
                "success_skill": self.wins.sum(0) / self.games.sum(0),
                # diagnostics
                "summary": np.array([
                    self.requests,
                    self.rejected / self.requests,
                    games,
                    self.wins.sum() / games,
                    self.delay_sum.sum() / self.delay_n.sum(),
                    self.hint_requests / games,
                    self.hints_cancelled / max(self.hint_requests, 1),
                    self.prep_interruptions / C.DAYS,
                    self.overtime / C.DAYS,
                    sum(util),
                ]),
            }


# Labels of every axis of every measure, used to build tidy tables
AXES = {
    "util": [("task", list(TASK_TYPES) + ["total"])],
    "delay_day_slot": [("day", C.DAY_NAMES), ("slot", C.SLOT_LABELS)],
    "delay_day": [("day", C.DAY_NAMES)],
    "delay_slot": [("slot", C.SLOT_LABELS)],
    "occ_room_hour": [("room", ROOM_NAMES), ("hour", HOUR_LABELS)],
    "occ_room": [("room", ROOM_NAMES)],
    "hint_wait": [("independence", INDEPS + ["all"])],
    "success": [("difficulty", C.DIFFICULTIES), ("skill", SKILLS)],
    "success_diff": [("difficulty", C.DIFFICULTIES)],
    "success_skill": [("skill", SKILLS)],
    "summary": [("metric", [
        "requests per week", "rejection rate", "games per week", "success rate",
        "avg start delay (min)", "hint requests per game", "hint requests cancelled",
        "prep interruptions per day", "overtime per day (min)", "operator utilization",
    ])],
}


def summarize(weeks: list[WeekStats], policy: str) -> dict[str, pd.DataFrame]:
    """Mean and 95% CI half-width over weeks, as one tidy DataFrame per measure."""
    per_week = [w.measures() for w in weeks]
    out = {}
    for name, axes in AXES.items():
        values = np.stack([m[name] for m in per_week])        # (weeks, ...)
        n = np.sum(~np.isnan(values), axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = np.nanmean(values, axis=0)
            sd = np.nanstd(values, axis=0, ddof=1)
        t_arr = np.vectorize(_t_crit, otypes=[float])(n - 1)
        half = t_arr * sd / np.sqrt(n)
        rows = []
        for idx in np.ndindex(mean.shape):
            row = {"policy": policy}
            row.update({ax: labels[i] for (ax, labels), i in zip(axes, idx)})
            row.update(mean=mean[idx], ci=half[idx])
            rows.append(row)
        out[name] = pd.DataFrame(rows)
    return out
