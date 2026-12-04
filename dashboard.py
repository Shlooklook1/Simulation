"""
Bonus: static PNG and interactive animated HTML dashboard for the escape-room DES.

Generates:
  1. Static day timeline PNG (`results/dashboard_<policy>_w<week>_<day>.png`), kept for
     backwards compatibility and embedding into the PDF report.
  2. Self-contained offline interactive HTML dashboard (`results/dashboard.html`) with:
     - Animated playback (Play/Pause, variable speed, timeline scrubber, click-to-scrub SVG)
     - 5 live escape-room cards (stages, 60m timer, hints, waiting group, room prep progress)
     - Live operator roster (shift status, active task, groups, hint queue) & 4 live queues
     - Synchronized head-to-head Base vs. Smart live comparison on identical CRN bookings
     - 50-week statistical summary tab with 95% Student-t CIs and paired CRN comparison

Usage:
    python dashboard.py --policy smart --week 0 --day 5
    python dashboard.py --policy base --week 0 --day 5 --summary-weeks 0   # fast HTML+PNG
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import matplotlib
import numpy as np

import config as C
from bookings import generate_week
from entities import (
    BRIEFED, BRIEFING, DONE, HINT, IDLE, IN_GAME, NEEDS_PREP, PLAYING, PREP,
    PREPPING, READY, TASK_TYPES, WAITING,
)
from policies import POLICIES, BasePolicy, SmartPolicy
from simulation import DaySimulation, simulate_week
from stats import INDEPS, ROOM_NAMES, SKILLS, WeekStats, _t_crit

TASK_COLORS = {BRIEFING: "#55A868", HINT: "#C44E52", PREP: "#8172B2"}

ROOM_HE = {
    "bank": "שודדי הבנקים",
    "mansion": "תעלומת האחוזה",
    "prison": "הבריחה מכלא תנינים",
    "lab": "המעבדה הסודית",
    "gauss": "הקללה של גאוס",
}
DIFF_HE = {"easy": "קלה", "medium": "בינונית", "hard": "קשה"}
SKILL_HE = {"beginner": "מתחילים", "experienced": "מנוסים", "expert": "מומחים"}
INDEP_HE = {"low": "נמוכה", "medium": "בינונית", "high": "גבוהה"}
DAY_HE = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]


def _r2(x: float) -> float:
    return round(float(x), 2)


class Trace:
    """Collects intervals, snapshots and transitions of one simulated day."""

    def __init__(self):
        # Fields used by static draw() PNG
        self.op_tasks = []       # (op label, task, start, end)
        self.room_bars = []      # (room name, kind, start, end, label)
        self.snaps = []          # (t, waiting brief, waiting room, prep_q, hint requests, playing)
        self.games = []          # (start, delay, success)
        self.shifts = {}         # op label -> (start, end)

        # Rich structured data for interactive HTML dashboard
        self.rich_op_tasks = []  # [op_id, shift, task, start, end, target_label]
        self.rich_room_bars = [] # [room_idx, kind, start, end, label, gid, delay]
        self.rich_snaps = []     # full state snapshots sorted by t
        self.event_log = []      # [t, kind, hebrew_text]
        self.day_end = float(C.CLOSE)

        self._prev_playing: dict[int, int] = {}
        self._prev_interruptions = 0
        self._prev_evening_on = False
        self._prev_morning_done = False
        self._last_shift_end: dict[int, tuple[float, float]] = {}

    def task(self, op, t):
        label = f"op{op.id} ({op.shift})"
        self.op_tasks.append((label, op.task, op.task_start, t))
        if op.task == PREP:
            self.room_bars.append((op.task_obj.name, "prep", op.task_start, t, ""))
            self.rich_room_bars.append([op.task_obj.idx, "prep", _r2(op.task_start), _r2(t), "", None, 0.0])
            target = ROOM_HE.get(op.task_obj.name, op.task_obj.name)
        else:
            target = f"#{op.task_obj.id}"
        self.rich_op_tasks.append([op.id, op.shift, op.task, _r2(op.task_start), _r2(t), target])

    def game(self, g):
        kind = "win" if g.success else "lose"
        delay = max(0.0, g.game_start - g.slot_time)
        self.room_bars.append((g.room.name, kind, g.game_start, g.game_end, f"g{g.id}"))
        self.games.append((g.game_start, delay, g.success))
        self.rich_room_bars.append([
            g.room.idx, kind, _r2(g.game_start), _r2(g.game_end), f"g{g.id}", g.id, _r2(delay),
        ])
        rname = ROOM_HE.get(g.room.name, g.room.name)
        res_txt = "ניצחון" if g.success else "תם הזמן (60 דק')"
        self.event_log.append([
            _r2(g.game_end),
            kind,
            f"קבוצה #{g.id} סיימה ב{rname} ({res_txt}, שלב {g.stage}/3)",
        ])

    def _compute_kpis(self, sim, t_eval: float) -> list[float]:
        st = sim.stats
        busy_live = {k: st.busy[k] for k in TASK_TYPES}
        on_shift_live = st.on_shift
        for o in sim.ops:
            if o.on_shift:
                on_shift_live += max(0.0, t_eval - o.shift_start)
                if o.task in busy_live:
                    busy_live[o.task] += max(0.0, t_eval - o.task_start)
        util_b = (100.0 * busy_live[BRIEFING] / on_shift_live) if on_shift_live > 0 else 0.0
        util_h = (100.0 * busy_live[HINT] / on_shift_live) if on_shift_live > 0 else 0.0
        util_p = (100.0 * busy_live[PREP] / on_shift_live) if on_shift_live > 0 else 0.0

        games_started = int(st.delay_n.sum())
        avg_delay = float(st.delay_sum.sum() / games_started) if games_started > 0 else 0.0
        hw_n = sum(st.hint_wait_n.values())
        avg_hw = float(sum(st.hint_wait_sum.values()) / hw_n) if hw_n > 0 else 0.0
        games_done = int(st.games.sum())
        wins = int(st.wins.sum())
        playing_now = sum(1 for r in sim.rooms if r.status == PLAYING)
        return [
            games_started,
            games_done,
            wins,
            playing_now,
            _r2(avg_delay),
            _r2(avg_hw),
            _r2(util_b),
            _r2(util_h),
            _r2(util_p),
            int(st.prep_interruptions),
            _r2(max(0.0, t_eval - C.CLOSE)),
        ]

    def _capture_snapshot(self, sim, t_eval: float, is_close: bool = False):
        if not is_close:
            # Transition logging vs previous snapshot
            if sim.stats.prep_interruptions > self._prev_interruptions:
                diff = sim.stats.prep_interruptions - self._prev_interruptions
                self._prev_interruptions = sim.stats.prep_interruptions
                self.event_log.append([
                    _r2(t_eval),
                    "interrupt",
                    f"קטיעת הכנת חדר (+1 דק' לראש התור)" + (f" (x{diff})" if diff > 1 else ""),
                ])

            if not self._prev_evening_on and any(o.on_shift and o.shift == "evening" for o in sim.ops):
                self._prev_evening_on = True
                self.event_log.append([_r2(t_eval), "shift", "משמרת ערב נכנסה לעבודה (חפיפה עד 17:00)"])

            if (not self._prev_morning_done and t_eval >= 420.0
                    and any(o.shift == "morning" for o in sim.ops)):
                self._prev_morning_done = True
                self.event_log.append([_r2(t_eval), "shift", "סיום משמרת בוקר (17:00) והעברת קבוצות למשמרת ערב"])

            for r in sim.rooms:
                cur_gid = r.group.id if (r.status == PLAYING and r.group is not None) else None
                prev_gid = self._prev_playing.get(r.idx)
                if cur_gid is not None and cur_gid != prev_gid:
                    g = r.group
                    rname = ROOM_HE.get(r.name, r.name)
                    delay = max(0.0, g.game_start - g.slot_time)
                    dtxt = f"עיכוב {_r2(delay)} דק'" if delay > 0.05 else "בזמן"
                    self.event_log.append([
                        _r2(t_eval),
                        "start",
                        f"קבוצה #{g.id} ({g.size} שחקנים) החלה ב{rname} ({dtxt})",
                    ])
                if cur_gid is not None:
                    self._prev_playing[r.idx] = cur_gid
                else:
                    self._prev_playing.pop(r.idx, None)

        rooms_snap = []
        for r in sim.rooms:
            nxt = r.next_group()
            if r.status == PLAYING and r.group is not None:
                g = r.group
                rooms_snap.append([
                    r.status, g.id, g.stage, 1 if g.in_hint else 0,
                    1 if (g.pending_hint is not None) else 0,
                    _r2(g.game_start), _r2(g.slot_time), g.size, g.skill, g.indep,
                    g.operator.id if g.operator else -1,
                    -1, 0.0, 0.0,
                    r.waiting.id if r.waiting else None,
                    nxt.id if nxt else None, _r2(nxt.slot_time) if nxt else None,
                ])
            else:
                prep_done = (t_eval - r.prep_start) if r.status == PREPPING else 0.0
                prep_left = max(0.0, r.prep_remaining - prep_done) if r.status in (PREPPING, NEEDS_PREP) else 0.0
                rooms_snap.append([
                    r.status, None, 0, 0, 0,
                    0.0, 0.0, 0, "", "", -1,
                    r.prep_op.id if r.prep_op else -1,
                    _r2(r.prep_remaining), _r2(r.prep_start),
                    r.waiting.id if r.waiting else None,
                    nxt.id if nxt else None, _r2(nxt.slot_time) if nxt else None,
                    _r2(prep_left),
                ])

        ops_snap = []
        for o in sim.ops:
            if o.task == PREP and o.task_obj is not None:
                tgt = ROOM_HE.get(o.task_obj.name, o.task_obj.name)
            elif o.task in (BRIEFING, HINT) and o.task_obj is not None:
                tgt = f"קבוצה #{o.task_obj.id}"
            else:
                tgt = ""
            ops_snap.append([
                o.id, o.shift, 1 if o.on_shift else 0, 1 if o.leaving else 0,
                o.task, tgt, [g.id for g in o.groups], len(o.hint_q),
            ])

        queues_snap = [
            [g.id for g in sim.brief_q],
            [g.id for g in sim.groups if g.status == BRIEFED],
            [r.idx for r in sim.prep_q],
            int(sum(len(o.hint_q) for o in sim.ops)),
        ]

        snap_obj = {
            "t": _r2(t_eval),
            "r": rooms_snap,
            "o": ops_snap,
            "q": queues_snap,
            "k": self._compute_kpis(sim, t_eval),
        }
        if self.rich_snaps:
            prev = self.rich_snaps[-1]
            if prev["t"] == snap_obj["t"]:
                self.rich_snaps[-1] = snap_obj
            elif (not is_close and prev["r"] == snap_obj["r"] and prev["o"] == snap_obj["o"]
                  and prev["q"] == snap_obj["q"] and prev["k"][:10] == snap_obj["k"][:10]):
                return
            else:
                self.rich_snaps.append(snap_obj)
        else:
            self.rich_snaps.append(snap_obj)

    def snapshot(self, sim):
        self.snaps.append((
            sim.t,
            sum(g.status == WAITING for g in sim.groups),
            sum(g.status == BRIEFED for g in sim.groups),
            len(sim.prep_q),
            sum(len(o.hint_q) for o in sim.ops),
            sum(g.status == IN_GAME for g in sim.groups),
        ))
        for o in sim.ops:
            if o.on_shift:
                span = (o.shift_start, sim.t)
                self.shifts[f"op{o.id} ({o.shift})"] = span
                self._last_shift_end[o.id] = (o.shift, *span)
        self._capture_snapshot(sim, sim.t, is_close=False)

    def close_day(self, sim, end):
        self.day_end = float(end)
        for o in sim.ops:
            if o.on_shift:
                span = (o.shift_start, end)
                self.shifts[f"op{o.id} ({o.shift})"] = span
                self._last_shift_end[o.id] = (o.shift, *span)
        if end > sim.t:
            self.snaps.append((end, 0, 0, 0, 0, 0))
        if end > C.CLOSE + 0.5:
            self.event_log.append([_r2(end), "close", f"סגירת המתחם בפועל (חריגה של {_r2(end - C.CLOSE)} דק' אחרי 22:30)"])
        self._capture_snapshot(sim, end, is_close=True)

    def to_payload_dict(self, day: int) -> dict:
        shifts_list = [
            [oid, sh, _r2(s), _r2(e)]
            for oid, (sh, s, e) in sorted(self._last_shift_end.items())
        ]
        min_t = min([0.0] + [s["t"] for s in self.rich_snaps])
        max_t = max([float(C.CLOSE), self.day_end] + [s["t"] for s in self.rich_snaps])
        return {
            "day": day,
            "min_t": _r2(min_t),
            "max_t": _r2(max_t),
            "op_tasks": self.rich_op_tasks,
            "room_bars": self.rich_room_bars,
            "shifts": shifts_list,
            "snaps": self.rich_snaps,
            "events": self.event_log,
        }


def clock(m, _=None):
    m = int(round(m))
    return f"{10 + m // 60:02d}:{m % 60:02d}"


def draw(trace: Trace, title: str, path: Path):
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    from matplotlib.ticker import FuncFormatter, MultipleLocator

    fig, axes = plt.subplots(4, 1, figsize=(15, 13), sharex=True,
                             gridspec_kw={"height_ratios": [2.2, 2.2, 1.6, 1.4]})
    fmt = FuncFormatter(clock)

    # 1. rooms
    ax = axes[0]
    rooms = [r[0] for r in C.ROOMS]
    colors = {"win": "#4C72B0", "lose": "#DD8452", "prep": "#8172B2"}
    for name, kind, s, e, label in trace.room_bars:
        y = rooms.index(name)
        ax.barh(y, e - s, left=s, height=.6, color=colors[kind], edgecolor="white")
        if label and e - s > 25:
            ax.text((s + e) / 2, y, label, ha="center", va="center", fontsize=6, color="white")
    for s in C.SLOTS:
        ax.axvline(s, color="grey", lw=.5, ls=":")
    ax.set_yticks(range(len(rooms)), [f"{r[0]} ({r[1]})" for r in C.ROOMS])
    ax.invert_yaxis()
    ax.set_title("Rooms (dotted lines = booked slots)")
    ax.legend(handles=[Patch(color=c, label=k) for k, c in
                       {"game - success": colors["win"], "game - failed": colors["lose"],
                        "preparation": colors["prep"]}.items()], loc="upper right", fontsize=8)

    # 2. operators
    ax = axes[1]
    ops = sorted(trace.shifts)
    for label, (s, e) in trace.shifts.items():
        ax.barh(ops.index(label), e - s, left=s, height=.8, color="#EEEEEE")
    for label, task, s, e in trace.op_tasks:
        ax.barh(ops.index(label), e - s, left=s, height=.6, color=TASK_COLORS[task])
    ax.set_yticks(range(len(ops)), ops)
    ax.invert_yaxis()
    ax.set_title("Operators (grey = on shift)")
    ax.legend(handles=[Patch(color=c, label=k) for k, c in TASK_COLORS.items()],
              loc="upper right", fontsize=8)

    # 3. queues
    ax = axes[2]
    t = [s[0] for s in trace.snaps]
    for i, label in enumerate(["groups waiting for briefing", "briefed groups waiting for room",
                               "rooms waiting for prep", "hint requests waiting"], start=1):
        ax.step(t, [s[i] for s in trace.snaps], where="post", label=label)
    ax.set_title("Queues")
    ax.legend(fontsize=8, loc="upper left")
    ax.grid(alpha=.3)

    # 4. running KPIs
    ax = axes[3]
    games = sorted(trace.games)
    xs = [g[0] for g in games]
    avg_delay = [sum(g[1] for g in games[:i + 1]) / (i + 1) for i in range(len(games))]
    ax.plot(xs, avg_delay, "-o", ms=3, label="avg start delay so far (min)")
    ax2 = ax.twinx()
    ends = sorted((e, kind == "win") for _, kind, _, e, _ in trace.room_bars if kind != "prep")
    rate = [100 * sum(w for _, w in ends[:i + 1]) / (i + 1) for i in range(len(ends))]
    ax2.plot([e for e, _ in ends], rate, "-", color="#55A868", label="success rate so far (%)")
    ax2.set_ylim(0, 100)
    ax.set_title("Running KPIs")
    lines = ax.get_legend_handles_labels(), ax2.get_legend_handles_labels()
    ax.legend(lines[0][0] + lines[1][0], lines[0][1] + lines[1][1], fontsize=8, loc="upper left")
    ax.grid(alpha=.3)

    axes[-1].xaxis.set_major_formatter(fmt)
    axes[-1].xaxis.set_major_locator(MultipleLocator(60))
    for ax in axes:
        ax.axvline(C.CLOSE, color="black", lw=1)
    fig.suptitle(title, fontsize=14)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


# ==============================================================================
# Interactive HTML Dashboard Builder
# ==============================================================================
def simulate_week_traced(week: int, policy_cls, seed: int = C.SEED) -> list[dict]:
    """Run all 7 days of one week with identical CRN streams and return per-day Trace payloads."""
    booking_rng = np.random.default_rng([seed, week, 0])
    sim_rng = np.random.default_rng([seed, week, 1])
    days, _, _ = generate_week(booking_rng)
    for g in (x for d in days for x in d):
        g.rng = np.random.default_rng([seed, week, 2, g.id])
    out = []
    for day in range(C.DAYS):
        tr = Trace()
        day_stats = WeekStats()
        DaySimulation(day, days[day], policy_cls(), sim_rng, day_stats, tr).run()
        out.append(tr.to_payload_dict(day))
    return out


def _paired_summary_row(label: str, unit: str, a: np.ndarray, b: np.ndarray, scale: float = 1.0) -> dict:
    aa = a * scale
    bb = b * scale
    diff = bb - aa
    n = int(np.sum(~np.isnan(diff)))
    if n < 2:
        return {"label": label, "unit": unit, "base": 0.0, "base_ci": 0.0,
                "smart": 0.0, "smart_ci": 0.0, "diff": 0.0, "diff_ci": 0.0, "sig": False}
    tcrit = _t_crit(n - 1)
    ma, mb = float(np.nanmean(aa)), float(np.nanmean(bb))
    ca = float(tcrit * np.nanstd(aa, ddof=1) / math.sqrt(np.sum(~np.isnan(aa))))
    cb = float(tcrit * np.nanstd(bb, ddof=1) / math.sqrt(np.sum(~np.isnan(bb))))
    md = float(np.nanmean(diff))
    cd = float(tcrit * np.nanstd(diff, ddof=1) / math.sqrt(n))
    sig = (md - cd > 0.0) or (md + cd < 0.0)
    return {
        "label": label, "unit": unit,
        "base": round(ma, 3), "base_ci": round(ca, 3),
        "smart": round(mb, 3), "smart_ci": round(cb, 3),
        "diff": round(md, 3), "diff_ci": round(cd, 3),
        "sig": bool(sig),
    }


def _bar_series(labels: list[str], arr_b: np.ndarray, arr_s: np.ndarray, scale: float = 1.0) -> list[dict]:
    items = []
    for i, lbl in enumerate(labels):
        vb = arr_b[:, i] * scale
        vs = arr_s[:, i] * scale
        nb = int(np.sum(~np.isnan(vb)))
        ns = int(np.sum(~np.isnan(vs)))
        mb = float(np.nanmean(vb)) if nb > 0 else 0.0
        ms = float(np.nanmean(vs)) if ns > 0 else 0.0
        cb = float(_t_crit(nb - 1) * np.nanstd(vb, ddof=1) / math.sqrt(nb)) if nb >= 2 else 0.0
        cs = float(_t_crit(ns - 1) * np.nanstd(vs, ddof=1) / math.sqrt(ns)) if ns >= 2 else 0.0
        items.append({"label": lbl, "base": round(mb, 2), "base_ci": round(cb, 2),
                      "smart": round(ms, 2), "smart_ci": round(cs, 2)})
    return items


def compute_50w_summary(weeks: int, seed: int) -> dict | None:
    if weeks <= 1:
        return None
    base_m = [simulate_week(w, BasePolicy, seed).measures() for w in range(weeks)]
    smart_m = [simulate_week(w, SmartPolicy, seed).measures() for w in range(weeks)]

    util_b = np.stack([m["util"] for m in base_m])
    util_s = np.stack([m["util"] for m in smart_m])
    dd_b = np.stack([m["delay_day"] for m in base_m])
    dd_s = np.stack([m["delay_day"] for m in smart_m])
    ds_b = np.stack([m["delay_slot"] for m in base_m])
    ds_s = np.stack([m["delay_slot"] for m in smart_m])
    occ_b = np.stack([m["occ_room"] for m in base_m])
    occ_s = np.stack([m["occ_room"] for m in smart_m])
    hw_b = np.stack([m["hint_wait"] for m in base_m])
    hw_s = np.stack([m["hint_wait"] for m in smart_m])
    sd_b = np.stack([m["success_diff"] for m in base_m])
    sd_s = np.stack([m["success_diff"] for m in smart_m])
    ss_b = np.stack([m["success_skill"] for m in base_m])
    ss_s = np.stack([m["success_skill"] for m in smart_m])
    sum_b = np.stack([m["summary"] for m in base_m])
    sum_s = np.stack([m["summary"] for m in smart_m])

    paired_rows = [
        _paired_summary_row("ניצולת מפעילים כוללת", "%", util_b[:, 3], util_s[:, 3], 100.0),
        _paired_summary_row("ניצולת – תדרוך", "%", util_b[:, 0], util_s[:, 0], 100.0),
        _paired_summary_row("ניצולת – מתן רמזים", "%", util_b[:, 1], util_s[:, 1], 100.0),
        _paired_summary_row("ניצולת – הכנת חדרים", "%", util_b[:, 2], util_s[:, 2], 100.0),
        _paired_summary_row("עיכוב ממוצע בהתחלת משחק", "דק'", sum_b[:, 4], sum_s[:, 4], 1.0),
        _paired_summary_row("עיכוב בסלוט השיא (21:15)", "דק'", ds_b[:, 9], ds_s[:, 9], 1.0),
        _paired_summary_row("המתנה ממוצעת לרמז (כלל)", "דק'", hw_b[:, 3], hw_s[:, 3], 1.0),
        _paired_summary_row("אחוז הצלחה במשחק", "%", sum_b[:, 3], sum_s[:, 3], 100.0),
        _paired_summary_row("קטיעות הכנת חדר ליום", "פעמים", sum_b[:, 7], sum_s[:, 7], 1.0),
        _paired_summary_row("שעות נוספות מעבר ל-22:30 ליום", "דק'", sum_b[:, 8], sum_s[:, 8], 1.0),
    ]

    return {
        "weeks": weeks,
        "paired": paired_rows,
        "charts": {
            "util": _bar_series(["תדרוך", "מתן רמזים", "הכנת חדר", "סה\"כ ניצולת"], util_b, util_s, 100.0),
            "delay_day": _bar_series(DAY_HE, dd_b, dd_s, 1.0),
            "delay_slot": _bar_series(C.SLOT_LABELS, ds_b, ds_s, 1.0),
            "occ_room": _bar_series([ROOM_HE[r] for r in ROOM_NAMES], occ_b, occ_s, 100.0),
            "hint_wait": _bar_series([INDEP_HE[i] for i in INDEPS] + ["כולל"], hw_b, hw_s, 1.0),
            "success_diff": _bar_series([DIFF_HE[d] for d in C.DIFFICULTIES], sd_b, sd_s, 100.0),
            "success_skill": _bar_series([SKILL_HE[s] for s in SKILLS], ss_b, ss_s, 100.0),
        },
    }


def build_interactive_dashboard(
    week: int = 0,
    seed: int = C.SEED,
    out_path: Path | None = None,
    default_day: int = 5,
    default_policy: str = "smart",
    summary_weeks: int = C.N_WEEKS,
) -> Path:
    """Build a single offline interactive HTML dashboard file and return its Path."""
    if out_path is None:
        out_path = Path(__file__).parent / "results" / "dashboard.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "meta": {
            "week": week,
            "seed": seed,
            "default_day": default_day,
            "default_policy": default_policy,
            "days": DAY_HE,
            "slots": C.SLOTS,
            "slot_labels": C.SLOT_LABELS,
            "close": float(C.CLOSE),
            "rooms": [
                {
                    "idx": i,
                    "key": r[0],
                    "name": ROOM_HE[r[0]],
                    "diff": r[1],
                    "diff_he": DIFF_HE[r[1]],
                    "cap": f"{r[2]}–{r[3]}",
                }
                for i, r in enumerate(C.ROOMS)
            ],
            "skills_he": SKILL_HE,
            "indep_he": INDEP_HE,
        },
        "days": {
            "base": simulate_week_traced(week, BasePolicy, seed),
            "smart": simulate_week_traced(week, SmartPolicy, seed),
        },
        "summary": compute_50w_summary(summary_weeks, seed),
    }

    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html_text = _HTML_TEMPLATE.replace("__DASHBOARD_PAYLOAD__", data_json)
    out_path.write_text(html_text, encoding="utf-8")
    return out_path


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>עניין של זמן · סימולציית מתחם חדרי הבריחה</title>
<style>
  :root {
    --bg: #f7f7f5;
    --surface: #ffffff;
    --sunken: #f3f3f0;
    --line: #e7e6e2;
    --line-strong: #d6d5d0;
    --ink: #18181b;
    --ink-2: #3f3f46;
    --muted: #71717a;
    --faint: #a1a1aa;

    /* one colour per activity, used everywhere (cards, gantt, queues, legend) */
    --win: #3e8e63;
    --lose: #d2a04a;
    --prep: #8c82c2;
    --brief: #4a86c5;
    --hint: #cf5149;

    /* the two policies: ink vs stone */
    --pol-alt: #27272a;
    --pol-base: #b4b0aa;

    --good: #2f7d55;
    --bad: #b8463f;

    --radius: 10px;
    --radius-sm: 7px;
    --ease-out: cubic-bezier(0.23, 1, 0.32, 1);
  }
  * { box-sizing: border-box; }
  html { -webkit-text-size-adjust: 100%; }
  body {
    margin: 0;
    font-family: system-ui, -apple-system, "Segoe UI", Arial, sans-serif;
    font-size: 13px;
    line-height: 1.45;
    background: var(--bg);
    color: var(--ink);
    -webkit-font-smoothing: antialiased;
    font-variant-numeric: tabular-nums;
  }
  .num { direction: ltr; unicode-bidi: isolate; display: inline-block; }
  .wrap { max-width: 1440px; margin: 0 auto; padding: 20px 24px 48px; }

  /* ---------- header ---------- */
  header.top { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
  .title h1 { margin: 0; font-size: 18px; font-weight: 600; letter-spacing: -0.01em; }
  .title p { margin: 2px 0 0; color: var(--muted); }
  .subbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
  .legend { display: flex; flex-wrap: wrap; gap: 14px; color: var(--muted); font-size: 12px; }
  .legend span { display: inline-flex; align-items: center; gap: 6px; }

  /* ---------- controls ---------- */
  button { font: inherit; color: inherit; }
  .seg {
    display: inline-flex; padding: 2px; gap: 2px;
    background: var(--sunken); border: 1px solid var(--line); border-radius: 9px;
  }
  .seg button {
    border: 0; background: transparent; color: var(--muted);
    padding: 5px 11px; border-radius: var(--radius-sm); font-weight: 500; cursor: pointer;
    transition: background-color 150ms ease, color 150ms ease, transform 160ms var(--ease-out);
  }
  .seg button.on { background: var(--surface); color: var(--ink); box-shadow: 0 1px 2px rgba(24,24,27,.08), 0 0 0 1px var(--line); }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    height: 32px; padding: 0 12px; border-radius: 8px; cursor: pointer;
    border: 1px solid var(--line); background: var(--surface); color: var(--ink-2); font-weight: 500;
    transition: background-color 150ms ease, border-color 150ms ease, transform 160ms var(--ease-out);
  }
  .btn.icon { width: 32px; padding: 0; }
  .btn.primary { background: var(--ink); border-color: var(--ink); color: #fff; min-width: 84px; }
  .btn.ghost { border-color: transparent; background: transparent; color: var(--muted); height: 28px; padding: 0 8px; }
  .btn svg { width: 14px; height: 14px; fill: currentColor; }
  .btn:active, .seg button:active { transform: scale(0.97); }
  @media (hover: hover) and (pointer: fine) {
    .seg button:not(.on):hover { color: var(--ink); }
    .btn:hover { background: var(--sunken); }
    .btn.primary:hover { background: #2e2e33; }
    .btn.ghost:hover { background: var(--sunken); color: var(--ink); }
  }
  :focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; border-radius: 6px; }

  .toolbar {
    position: sticky; top: 10px; z-index: 30;
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
    background: rgba(255,255,255,.92); backdrop-filter: saturate(1.4) blur(10px);
    border: 1px solid var(--line); border-radius: 12px; padding: 8px 10px; margin-bottom: 16px;
    box-shadow: 0 1px 2px rgba(24,24,27,.04), 0 8px 24px -12px rgba(24,24,27,.12);
  }
  .clock { display: flex; align-items: baseline; gap: 8px; padding: 0 6px; min-width: 150px; }
  .clock b { font-size: 22px; font-weight: 600; letter-spacing: -0.02em; }
  .clock span { color: var(--muted); font-size: 12px; }
  .clock span.over { color: var(--bad); }
  .scrub { flex: 1 1 240px; min-width: 200px; display: flex; align-items: center; }
  input[type=range] { -webkit-appearance: none; appearance: none; width: 100%; height: 20px; background: transparent; cursor: pointer; direction: ltr; }
  input[type=range]::-webkit-slider-runnable-track { height: 4px; border-radius: 4px; background: linear-gradient(to right, var(--ink) var(--p, 0%), var(--line) var(--p, 0%)); }
  input[type=range]::-moz-range-track { height: 4px; border-radius: 4px; background: var(--line); }
  input[type=range]::-moz-range-progress { height: 4px; border-radius: 4px; background: var(--ink); }
  input[type=range]::-webkit-slider-thumb { -webkit-appearance: none; width: 14px; height: 14px; margin-top: -5px; border-radius: 50%; background: var(--surface); border: 1.5px solid var(--ink); box-shadow: 0 1px 3px rgba(0,0,0,.15); }
  input[type=range]::-moz-range-thumb { width: 12px; height: 12px; border-radius: 50%; background: var(--surface); border: 1.5px solid var(--ink); }
  .tb-group { display: flex; align-items: center; gap: 4px; }
  .tb-label { color: var(--faint); font-size: 12px; margin-inline-end: 2px; }
  .divider { width: 1px; height: 20px; background: var(--line); }

  /* ---------- surfaces ---------- */
  .card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); }
  .panel { padding: 14px 16px; }
  .h2 { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin: 0 0 10px; font-size: 13px; font-weight: 600; }
  .h2 small { font-weight: 400; color: var(--muted); font-size: 12px; }
  .muted { color: var(--muted); }
  .faint { color: var(--faint); }
  .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex: none; background: var(--faint); }
  .view { animation: view-in 200ms var(--ease-out); }
  @keyframes view-in { from { opacity: 0; transform: translateY(4px); } }

  /* ---------- KPI strip ---------- */
  .kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); margin-bottom: 16px; }
  .kpi { padding: 12px 16px; border-inline-start: 1px solid var(--line); min-width: 0; }
  .kpi:first-child { border-inline-start: 0; }
  .kpi-l { color: var(--muted); font-size: 12px; }
  .kpi-v { margin-top: 4px; font-size: 24px; font-weight: 600; letter-spacing: -0.02em; line-height: 1.15; }
  .kpi-v small { font-size: 12px; font-weight: 400; color: var(--muted); letter-spacing: 0; margin-inline-start: 2px; }
  .kpi-s { margin-top: 4px; font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .delta.good { color: var(--good); }
  .delta.bad { color: var(--bad); }
  .split { display: flex; height: 4px; border-radius: 4px; overflow: hidden; background: var(--sunken); margin-top: 8px; }
  @media (max-width: 1180px) {
    .kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    .kpi:nth-child(4) { border-inline-start: 0; }
    .kpi:nth-child(n+4) { border-top: 1px solid var(--line); }
  }
  @media (max-width: 640px) {
    .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .kpi { border-inline-start: 0 !important; border-top: 1px solid var(--line); }
    .kpi:nth-child(-n+2) { border-top: 0; }
  }

  /* ---------- rooms ---------- */
  .rooms { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin-bottom: 16px; }
  @media (max-width: 1180px) { .rooms { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
  @media (max-width: 720px) { .rooms { grid-template-columns: 1fr; } }
  .room { padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; min-height: 168px; }
  .room-h { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
  .room-n { font-weight: 600; }
  .room-m { color: var(--muted); font-size: 12px; }
  .status { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ink-2); white-space: nowrap; }
  .row { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
  .stages { display: grid; grid-template-columns: repeat(3, 1fr); gap: 3px; }
  .stages i { height: 3px; border-radius: 2px; background: var(--line); }
  .stages i.done { background: var(--ink-2); }
  .stages i.cur { background: var(--faint); }
  .bar { height: 4px; border-radius: 4px; background: var(--sunken); overflow: hidden; }
  .bar > div { height: 100%; width: 100%; transform-origin: right; border-radius: 4px; }
  .note { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ink-2); }
  .room-f { margin-top: auto; padding-top: 8px; border-top: 1px solid var(--line); font-size: 12px; color: var(--muted); }

  /* ---------- operators & queues ---------- */
  .three { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr) minmax(0, 1.25fr); gap: 10px; }
  @media (max-width: 1100px) { .three { grid-template-columns: 1fr 1fr; } .three > :last-child { grid-column: 1 / -1; } }
  @media (max-width: 720px) { .three { grid-template-columns: 1fr; } }
  .list.ops > div { display: grid; grid-template-columns: minmax(90px, auto) 1fr auto; }
  .list > div { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 0; border-top: 1px solid var(--line); }
  .list > div:first-child { border-top: 0; padding-top: 2px; }
  .list .who { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
  .list .who b { font-weight: 500; }
  .list .off { opacity: .45; }
  .q-count { font-size: 18px; font-weight: 600; min-width: 24px; text-align: left; }
  .chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
  .chip { font-size: 11px; padding: 1px 7px; border-radius: 5px; background: var(--sunken); border: 1px solid var(--line); color: var(--ink-2); }

  /* ---------- timeline & feed ---------- */
  svg.chart { width: 100%; height: auto; display: block; direction: ltr; user-select: none; }
  svg.scrubbable { cursor: col-resize; }
  .feed { max-height: 330px; overflow-y: auto; margin: -4px 0; }
  .feed > div { display: grid; grid-template-columns: 44px 10px 1fr; align-items: baseline; gap: 6px; padding: 6px 0; border-top: 1px solid var(--line); font-size: 12px; }
  .feed > div:first-child { border-top: 0; }
  .feed time { color: var(--muted); }
  .feed .dot { transform: translateY(-1px); }

  .tooltip {
    position: fixed; z-index: 60; pointer-events: none; display: none;
    background: var(--ink); color: #fafafa; padding: 6px 9px; border-radius: 7px;
    font-size: 12px; max-width: 320px; box-shadow: 0 8px 24px -8px rgba(0,0,0,.35);
  }

  /* ---------- compare ---------- */
  .cmp { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 16px; }
  @media (max-width: 980px) { .cmp { grid-template-columns: 1fr; } }
  .cmp .rooms { grid-template-columns: repeat(2, minmax(0, 1fr)); margin-bottom: 10px; }
  .pol-tag { display: inline-flex; align-items: center; gap: 6px; }
  .pol-tag i { width: 10px; height: 10px; border-radius: 3px; display: inline-block; }

  /* ---------- summary ---------- */
  table.tbl { width: 100%; border-collapse: collapse; }
  .tbl th, .tbl td { padding: 9px 10px; text-align: right; border-top: 1px solid var(--line); }
  .tbl thead th { border-top: 0; color: var(--muted); font-weight: 500; font-size: 12px; }
  .tbl td.n { text-align: left; }
  .tbl th.n { text-align: left; }
  .sig { font-size: 12px; }
  .charts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 10px; }
  .charts .wide { grid-column: 1 / -1; }
  @media (max-width: 980px) { .charts { grid-template-columns: 1fr; } }

  .hidden { display: none !important; }
  @media (prefers-reduced-motion: reduce) {
    .view { animation: none; }
    .btn, .seg button { transition: background-color 150ms ease, color 150ms ease; }
    .btn:active, .seg button:active { transform: none; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="title">
      <h1>עניין של זמן</h1>
      <p id="subtitle"></p>
    </div>
    <div class="seg" id="viewTabs" role="tablist">
      <button data-view="smart">מדיניות חלופית</button>
      <button data-view="base">מדיניות בסיס</button>
      <button data-view="compare">השוואה</button>
      <button data-view="summary" id="tabSummary">סיכום 50 שבועות</button>
    </div>
  </header>

  <div class="subbar" id="subbar">
    <div class="seg" id="dayBar"></div>
    <div class="legend">
      <span><i class="dot" style="background:var(--win)"></i>משחק שהצליח</span>
      <span><i class="dot" style="background:var(--lose)"></i>תם הזמן</span>
      <span><i class="dot" style="background:var(--prep)"></i>הכנת חדר</span>
      <span><i class="dot" style="background:var(--brief)"></i>תדרוך</span>
      <span><i class="dot" style="background:var(--hint)"></i>רמז</span>
    </div>
  </div>

  <div class="toolbar" id="playbackBar">
    <button class="btn primary" id="btnPlay"></button>
    <div class="tb-group">
      <button class="btn icon" id="btnPrev" title="האירוע הקודם (→)" aria-label="האירוע הקודם"><svg viewBox="0 0 16 16"><path d="M4 3h2v10H4zM7 8l6-5v10z"/></svg></button>
      <button class="btn icon" id="btnNext" title="האירוע הבא (←)" aria-label="האירוע הבא"><svg viewBox="0 0 16 16"><path d="M10 3h2v10h-2zM9 8L3 13V3z"/></svg></button>
    </div>
    <div class="clock"><b class="num" id="clockTxt">10:00</b><span id="phaseTxt"></span></div>
    <div class="scrub"><input type="range" id="scrubber" min="0" max="750" step="0.5" value="0" aria-label="זמן"></div>
    <div class="tb-group">
      <span class="tb-label">מהירות</span>
      <div class="seg" id="speedSeg">
        <button data-spd="2">2×</button><button data-spd="10" class="on">10×</button><button data-spd="30">30×</button><button data-spd="60">60×</button>
      </div>
    </div>
    <span class="divider"></span>
    <div class="tb-group">
      <button class="btn ghost jmp" data-t="0">10:00</button>
      <button class="btn ghost jmp" data-t="300">15:00</button>
      <button class="btn ghost jmp" data-t="420">17:00</button>
      <button class="btn ghost jmp" data-t="750">22:30</button>
    </div>
  </div>

  <!-- one policy, one day -->
  <div id="liveView" class="view">
    <div class="card kpis" id="kpiGrid"></div>
    <div class="h2"><span>חדרים</span><small id="roomsNote"></small></div>
    <div class="rooms" id="roomsGrid"></div>
    <div class="card panel" style="margin-bottom:16px;">
      <div class="h2"><span>ציר זמן</span><small>לחצו או גררו כדי לנוע בזמן</small></div>
      <svg class="chart scrubbable" id="ganttSvg" viewBox="0 0 1100 540"></svg>
    </div>
    <div class="three">
      <div class="card panel">
        <div class="h2"><span>מפעילים</span></div>
        <div class="list ops" id="opsGrid"></div>
      </div>
      <div class="card panel">
        <div class="h2"><span>תורים</span></div>
        <div class="list" id="queuesBox"></div>
      </div>
      <div class="card panel">
        <div class="h2"><span>יומן אירועים</span></div>
        <div class="feed" id="eventFeed"></div>
      </div>
    </div>
  </div>

  <!-- both policies, same day, same minute -->
  <div id="compareView" class="view hidden">
    <div class="card kpis" id="cmpKpiGrid"></div>
    <div class="cmp">
      <div class="card panel">
        <div class="h2"><span class="pol-tag"><i style="background:var(--pol-base)"></i>מדיניות בסיס</span></div>
        <div id="cmpBaseBody"></div>
      </div>
      <div class="card panel">
        <div class="h2"><span class="pol-tag"><i style="background:var(--pol-alt)"></i>מדיניות חלופית</span></div>
        <div id="cmpSmartBody"></div>
      </div>
    </div>
    <div class="card panel">
      <div class="h2"><span>החדרים בשתי המדיניות</span><small>אותן הזמנות בדיוק · לחצו כדי לנוע בזמן</small></div>
      <svg class="chart scrubbable" id="cmpSvg" viewBox="0 0 1100 360"></svg>
    </div>
  </div>

  <!-- 50 weeks -->
  <div id="summaryView" class="view hidden">
    <div class="card panel">
      <div class="h2"><span id="sumHeader"></span><small>הפרש = חלופית פחות בסיס, שבוע מול שבוע · רווח סמך 95%</small></div>
      <div style="overflow-x:auto;"><table class="tbl" id="pairedTbl"></table></div>
    </div>
    <div class="charts" id="summaryCharts"></div>
  </div>
</div>

<div class="tooltip" id="tooltip"></div>

<script>
const DATA = __DASHBOARD_PAYLOAD__;
const META = DATA.meta;

const state = {
  view: META.default_policy || "smart",   // smart | base | compare | summary
  day: META.default_day ?? 5,
  t: 0,
  playing: false,
  speed: 10, // simulated minutes per second
  lastTs: null,
};

const COL = {
  win: "#3e8e63", lose: "#d2a04a", prep: "#8c82c2", brief: "#4a86c5", hint: "#cf5149",
  ink: "#18181b", muted: "#71717a", faint: "#a1a1aa", line: "#e7e6e2", sunken: "#f3f3f0",
  polAlt: "#27272a", polBase: "#b4b0aa",
};
const POL_HE = { smart: "חלופית", base: "בסיס" };
const ICON_PLAY = '<svg viewBox="0 0 16 16"><path d="M4 2.5v11l9-5.5z"/></svg>';
const ICON_PAUSE = '<svg viewBox="0 0 16 16"><path d="M4 2.5h3v11H4zM9 2.5h3v11H9z"/></svg>';

// ---------- formatting ----------
function fmtClock(m) {
  const total = Math.round(m);
  const absMin = 600 + total;
  const hh = Math.floor(absMin / 60);
  const mm = ((absMin % 60) + 60) % 60;
  return String(hh).padStart(2, "0") + ":" + String(mm).padStart(2, "0");
}
// numbers are wrapped in an LTR isolate so signs and "±" stay in place inside RTL text
const num = (s) => `<span class="num">${s}</span>`;
function signed(x, d = 2) {
  const v = Number(x);
  const s = Math.abs(v).toFixed(d);
  return v > 0 ? "+" + s : (v < 0 ? "−" + s : s);
}
function deltaText(diff, lowerIsBetter, unit, vsLabel, d = 2) {
  if (Math.abs(diff) < Math.pow(10, -d) / 2) return `<span class="faint">כמו ${vsLabel}</span>`;
  const good = lowerIsBetter ? diff < 0 : diff > 0;
  return `<span class="delta ${good ? "good" : "bad"}">${num(signed(diff, d))}${unit}</span> <span class="faint">לעומת ${vsLabel}</span>`;
}

// ---------- data access ----------
function getSnapAt(dayObj, t) {
  const snaps = dayObj.snaps;
  let lo = 0, hi = snaps.length - 1, ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (snaps[mid].t <= t + 1e-6) { ans = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  return { snap: snaps[ans], idx: ans };
}
function interpKpis(dayObj, t) {
  const { snap } = getSnapAt(dayObj, t);
  const k = snap.k.slice();
  k[10] = Math.max(0, t - META.close);   // overtime runs with the clock after 22:30
  return { snap, k };
}
function taskLabel(t) {
  if (t === "briefing") return "מתדרך";
  if (t === "hint") return "נותן רמז";
  if (t === "prep") return "מכין חדר";
  return "פנוי";
}
function taskColor(t) {
  if (t === "briefing") return "var(--brief)";
  if (t === "hint") return "var(--hint)";
  if (t === "prep") return "var(--prep)";
  return "var(--line-strong)";
}
function roomStatus(st) {
  if (st === "ready") return ["מוכן", "var(--win)"];
  if (st === "playing") return ["במשחק", "var(--ink)"];
  if (st === "prepping") return ["בהכנה", "var(--prep)"];
  return ["ממתין להכנה", "var(--lose)"];
}
function getDayBounds() {
  const b = DATA.days.base[state.day];
  const s = DATA.days.smart[state.day];
  return { min_t: Math.min(b.min_t, s.min_t), max_t: Math.max(b.max_t, s.max_t) };
}

// ---------- setup ----------
function initUI() {
  const sumTxt = DATA.summary ? ` · ${DATA.summary.weeks} שבועות בסיכום` : "";
  document.getElementById("subtitle").textContent =
    `סימולציית מתחם חדרי הבריחה · שבוע לדוגמה ${META.week}${sumTxt}`;
  if (!DATA.summary) document.getElementById("tabSummary").classList.add("hidden");

  const dayBar = document.getElementById("dayBar");
  META.days.forEach((dname, i) => {
    const b = document.createElement("button");
    b.textContent = dname;
    b.onclick = () => { state.day = i; state.playing = false; resetTimeForDay(); render(); };
    dayBar.appendChild(b);
  });

  document.querySelectorAll("#viewTabs button").forEach(b => {
    b.onclick = () => {
      if (state.view === b.dataset.view) return;
      state.view = b.dataset.view;
      if (state.view === "summary") state.playing = false;
      render(true);
    };
  });

  document.getElementById("btnPlay").onclick = togglePlay;
  document.getElementById("btnPrev").onclick = () => stepSnap(-1);
  document.getElementById("btnNext").onclick = () => stepSnap(1);

  document.querySelectorAll("#speedSeg button").forEach(b => {
    b.onclick = () => {
      state.speed = Number(b.dataset.spd);
      document.querySelectorAll("#speedSeg button").forEach(x => x.classList.toggle("on", x === b));
    };
  });
  document.querySelectorAll(".jmp").forEach(b => {
    b.onclick = () => {
      state.playing = false;
      const bounds = getDayBounds();
      state.t = Math.max(bounds.min_t, Math.min(bounds.max_t, Number(b.dataset.t)));
      render();
    };
  });

  const scr = document.getElementById("scrubber");
  scr.oninput = () => { state.playing = false; state.t = Number(scr.value); render(); };

  window.addEventListener("keydown", (e) => {
    if (state.view === "summary") return;
    if (e.target && e.target.tagName === "INPUT") return;
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    else if (e.code === "ArrowRight") stepSnap(-1);
    else if (e.code === "ArrowLeft") stepSnap(1);
  });

  resetTimeForDay();
  if (DATA.summary) renderSummary();
  render();
  requestAnimationFrame(tick);
}

function resetTimeForDay() {
  const b = getDayBounds();
  state.t = 0;
  const scr = document.getElementById("scrubber");
  scr.min = b.min_t;
  scr.max = b.max_t;
  scr.value = state.t;
}
function togglePlay() {
  const b = getDayBounds();
  if (!state.playing && state.t >= b.max_t - 0.1) state.t = b.min_t;
  state.playing = !state.playing;
  state.lastTs = null;
  renderPlaybackHeader();
}
function stepSnap(dir) {
  state.playing = false;
  const pol = state.view === "base" ? "base" : "smart";
  const dObj = DATA.days[pol][state.day];
  const { idx } = getSnapAt(dObj, state.t);
  const ni = Math.max(0, Math.min(dObj.snaps.length - 1, idx + dir));
  state.t = dObj.snaps[ni].t;
  render();
}
function tick(ts) {
  if (state.playing && state.view !== "summary") {
    if (state.lastTs !== null) {
      const dtSec = Math.min(0.1, (ts - state.lastTs) / 1000);
      const b = getDayBounds();
      state.t = Math.min(b.max_t, state.t + dtSec * state.speed);
      if (state.t >= b.max_t) state.playing = false;
      renderDynamic();
    }
    state.lastTs = ts;
  } else {
    state.lastTs = null;
  }
  requestAnimationFrame(tick);
}

// ---------- rendering ----------
function renderPlaybackHeader() {
  const btn = document.getElementById("btnPlay");
  btn.innerHTML = state.playing ? `${ICON_PAUSE}<span>השהיה</span>` : `${ICON_PLAY}<span>הפעלה</span>`;
  document.getElementById("clockTxt").textContent = fmtClock(state.t);

  const scr = document.getElementById("scrubber");
  scr.value = state.t;
  const p = (100 * (state.t - Number(scr.min))) / Math.max(1, Number(scr.max) - Number(scr.min));
  scr.style.setProperty("--p", p.toFixed(2) + "%");

  const ph = document.getElementById("phaseTxt");
  ph.className = "";
  if (state.t < 0) ph.textContent = "לפני הפתיחה";
  else if (state.t < 300) ph.textContent = "משמרת בוקר";
  else if (state.t < 420) ph.textContent = "חפיפת משמרות";
  else if (state.t <= META.close) ph.textContent = "משמרת ערב";
  else { ph.textContent = `אחרי הסגירה · +${(state.t - META.close).toFixed(0)} דק'`; ph.className = "over"; }
}

function render(viewChanged = false) {
  document.querySelectorAll("#viewTabs button").forEach(b => b.classList.toggle("on", b.dataset.view === state.view));
  document.querySelectorAll("#dayBar button").forEach((b, i) => b.classList.toggle("on", i === state.day));

  const isSum = state.view === "summary";
  document.getElementById("playbackBar").classList.toggle("hidden", isSum);
  document.getElementById("subbar").classList.toggle("hidden", isSum);
  const views = { liveView: !isSum && state.view !== "compare", compareView: state.view === "compare", summaryView: isSum };
  Object.entries(views).forEach(([id, show]) => document.getElementById(id).classList.toggle("hidden", !show));
  renderDynamic();
}

function renderRoomCardsHTML(snap, t) {
  return META.rooms.map((rm, idx) => {
    const rs = snap.r[idx];
    const [status, gid, stage, inHint, pendHint, gStart, gSlot, gSize, gSkill, gIndep, gOp, pOp, pRem, pStart, wGid, nGid, nSlot] = rs;
    const [stHe, stCol] = roomStatus(status);

    let body = "";
    if (status === "playing") {
      const elapsed = Math.max(0, t - gStart);
      const frac = Math.min(1, elapsed / 60.0);
      const stages = [1, 2, 3].map(s => `<i class="${s < stage ? "done" : (s === stage ? "cur" : "")}"></i>`).join("");
      const who = inHint
        ? `<div class="note"><i class="dot" style="background:var(--hint)"></i>מפעיל ${gOp} נותן רמז</div>`
        : (pendHint
            ? `<div class="note"><i class="dot" style="background:var(--lose)"></i>ממתינה לרמז ממפעיל ${gOp}</div>`
            : `<div class="note muted">באחריות מפעיל ${gOp}</div>`);
      body = `
        <div class="row"><span>קבוצה ${gid} · ${gSize} משתתפים</span><span class="muted">${num(elapsed.toFixed(0))}/60</span></div>
        <div class="room-m">${META.skills_he[gSkill] || gSkill} · עצמאות ${META.indep_he[gIndep] || gIndep} · מועד ${num(fmtClock(gSlot))}</div>
        <div class="stages" title="שלב ${stage} מתוך 3">${stages}</div>
        <div class="bar"><div style="transform:scaleX(${frac.toFixed(4)});background:${inHint ? "var(--hint)" : "var(--ink-2)"}"></div></div>
        ${who}`;
    } else if (status === "prepping") {
      const done = Math.max(0, t - pStart);
      const frac = pRem > 0 ? Math.min(1, done / pRem) : 1;
      body = `
        <div class="row"><span>מפעיל ${pOp} מכין את החדר</span><span class="muted">${num(Math.max(0, pRem - done).toFixed(1))} דק'</span></div>
        <div class="bar"><div style="transform:scaleX(${frac.toFixed(4)});background:var(--prep)"></div></div>`;
    } else if (status === "needs_prep") {
      body = `<div class="note muted">צריך הכנה של ${num(pRem.toFixed(1))} דק'</div>`;
    }

    const foot = wGid !== null
      ? `<span style="color:var(--ink-2)">קבוצה ${wGid} תודרכה וממתינה</span>`
      : (nGid !== null ? `הבאה: קבוצה ${nGid} · ${num(fmtClock(nSlot))}` : "אין הזמנות נוספות היום");

    return `
      <div class="card room">
        <div class="room-h">
          <div><div class="room-n">${rm.name}</div><div class="room-m">${rm.diff_he} · ${rm.cap} משתתפים</div></div>
          <span class="status"><i class="dot" style="background:${stCol}"></i>${stHe}</span>
        </div>
        ${body}
        <div class="room-f">${foot}</div>
      </div>`;
  }).join("");
}

function renderOpsHTML(snap) {
  return snap.o.map(op => {
    const [oid, shift, onShift, leaving, task, tgt, groups, hq] = op;
    const shHe = shift === "morning" ? "בוקר" : "ערב";
    const st = !onShift ? "לא במשמרת" : (leaving ? `מסיים ויוצא` : taskLabel(task));
    const col = !onShift ? "var(--line-strong)" : taskColor(task);
    const target = onShift && tgt ? ` · ${String(tgt).replace("#", "")}` : "";
    const load = onShift ? `${groups.length} קבוצות${hq > 0 ? ` · <span style="color:var(--hint)">${hq} רמז בתור</span>` : ""}` : "";
    return `
      <div class="${onShift ? "" : "off"}">
        <div class="who"><b>מפעיל ${oid}</b><span class="faint">${shHe}</span></div>
        <span class="status"><i class="dot" style="background:${col}"></i>${st}<span class="faint">${target}</span></span>
        <span class="muted" style="font-size:12px;">${load}</span>
      </div>`;
  }).join("");
}

function renderQueuesHTML(snap) {
  const empty = '<span class="faint" style="font-size:12px;">ריק</span>';
  const rows = [
    ["ממתינות לתדרוך", snap.q[0].length, snap.q[0].map(g => `<span class="chip">${g}</span>`).join("")],
    ["תודרכו וממתינות לחדר", snap.q[1].length, snap.q[1].map(g => `<span class="chip">${g}</span>`).join("")],
    ["חדרים להכנה", snap.q[2].length, snap.q[2].map(r => `<span class="chip">${META.rooms[r].name}</span>`).join("")],
    ["בקשות רמז", snap.q[3], snap.o.filter(o => o[7] > 0).map(o => `<span class="chip">מפעיל ${o[0]}: ${o[7]}</span>`).join("")],
  ];
  return rows.map(([lbl, n, chips]) => `
    <div style="align-items:flex-start;">
      <div style="min-width:0;"><div>${lbl}</div><div class="chips">${chips || empty}</div></div>
      <span class="q-count ${n ? "" : "faint"}">${n}</span>
    </div>`).join("");
}

function renderDynamic() {
  if (state.view === "summary") return;
  renderPlaybackHeader();
  if (state.view === "compare") { renderCompareView(); return; }

  const pol = state.view;
  const other = pol === "smart" ? "base" : "smart";
  const dObj = DATA.days[pol][state.day];
  const oObj = DATA.days[other][state.day];
  const { snap, k } = interpKpis(dObj, state.t);
  const { k: ok } = interpKpis(oObj, state.t);
  const [gStart, gDone, wins, playingNow, avgDelay, avgHw, ub, uh, up, prepInt] = k;
  const utilTot = ub + uh + up;
  const winPct = gDone > 0 ? ((100 * wins) / gDone).toFixed(0) : "0";
  const qTot = snap.q[0].length + snap.q[1].length + snap.q[2].length + snap.q[3];
  const vs = POL_HE[other];

  document.getElementById("kpiGrid").innerHTML = `
    <div class="kpi"><div class="kpi-l">משחקים שהסתיימו</div>
      <div class="kpi-v">${num(gDone)}<small>${playingNow} במשחק</small></div>
      <div class="kpi-s">${num(winPct + "%")} הצליחו</div></div>
    <div class="kpi"><div class="kpi-l">עיכוב ממוצע בתחילת משחק</div>
      <div class="kpi-v">${num(avgDelay.toFixed(1))}<small>דק'</small></div>
      <div class="kpi-s">${deltaText(avgDelay - ok[4], true, " דק'", vs, 1)}</div></div>
    <div class="kpi"><div class="kpi-l">ניצולת מפעילים</div>
      <div class="kpi-v">${num(utilTot.toFixed(0) + "%")}</div>
      <div class="split" title="תדרוך ${ub.toFixed(1)}% · רמזים ${uh.toFixed(1)}% · הכנה ${up.toFixed(1)}%">
        <div style="width:${ub}%;background:var(--brief)"></div><div style="width:${uh}%;background:var(--hint)"></div><div style="width:${up}%;background:var(--prep)"></div>
      </div></div>
    <div class="kpi"><div class="kpi-l">המתנה ממוצעת לרמז</div>
      <div class="kpi-v">${num((avgHw * 60).toFixed(0))}<small>שנ'</small></div>
      <div class="kpi-s">${deltaText((avgHw - ok[5]) * 60, true, " שנ'", vs, 0)}</div></div>
    <div class="kpi"><div class="kpi-l">קטיעות הכנה</div>
      <div class="kpi-v">${num(prepInt)}</div>
      <div class="kpi-s">${deltaText(prepInt - ok[9], true, "", vs, 0)}</div></div>
    <div class="kpi"><div class="kpi-l">בתורים כעת</div>
      <div class="kpi-v ${qTot ? "" : "faint"}">${num(qTot)}</div>
      <div class="kpi-s">${playingNow} חדרים במשחק</div></div>`;

  const hints = snap.r.filter(r => r[0] === "playing" && (r[3] || r[4])).length;
  document.getElementById("roomsNote").textContent = hints ? `${hints} קבוצות ברמז או ממתינות לרמז` : "";
  document.getElementById("roomsGrid").innerHTML = renderRoomCardsHTML(snap, state.t);
  document.getElementById("opsGrid").innerHTML = renderOpsHTML(snap);
  document.getElementById("queuesBox").innerHTML = renderQueuesHTML(snap);
  renderMainGanttSVG(dObj);
  renderEventFeed(dObj);
}

// ---------- timeline ----------
function axisSVG(xOf, maxT, y1, y2, H) {
  let out = "";
  for (let t = 0; t <= maxT; t += 60) {
    const x = xOf(t);
    out += `<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" stroke="${COL.line}"/>`;
    out += `<text x="${x}" y="${H - 6}" font-size="11" fill="${COL.muted}" text-anchor="middle">${fmtClock(t)}</text>`;
  }
  return out;
}
function playheadSVG(x, y1, y2) {
  return `<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" stroke="${COL.ink}" stroke-width="1.5"/>`
       + `<path d="M${x - 5},${y1 - 7} h10 l-5,6 z" fill="${COL.ink}"/>`;
}
function barColor(kind) { return kind === "win" ? COL.win : (kind === "lose" ? COL.lose : COL.prep); }

function renderMainGanttSVG(dObj) {
  const svg = document.getElementById("ganttSvg");
  const W = 1100, H = 540, L = 132, R = 16, PW = W - L - R;
  const minT = Math.min(-20, dObj.min_t), maxT = Math.max(META.close + 20, dObj.max_t);
  const xOf = (t) => L + ((t - minT) / (maxT - minT)) * PW;
  const lbl = (x, y, s) => `<text x="${x}" y="${y}" font-size="11" fill="${COL.muted}" text-anchor="end">${s}</text>`;
  const head = (y, s) => `<text x="${L - 8}" y="${y}" font-size="11" font-weight="600" fill="${COL.ink}" text-anchor="end">${s}</text>`;

  let out = axisSVG(xOf, maxT, 18, H - 22, H);
  const xClose = xOf(META.close);
  out += `<line x1="${xClose}" y1="18" x2="${xClose}" y2="${H - 22}" stroke="${COL.faint}" stroke-dasharray="3,3"/>`;
  out += `<text x="${xClose - 4}" y="12" font-size="10" fill="${COL.muted}" text-anchor="end">סגירה</text>`;

  // rooms
  out += head(16, "חדרים");
  META.slots.forEach(s => { const x = xOf(s); out += `<line x1="${x}" y1="26" x2="${x}" y2="172" stroke="${COL.faint}" stroke-width="1" stroke-dasharray="1,3"/>`; });
  META.rooms.forEach((rm, i) => {
    const y = 28 + i * 29;
    out += lbl(L - 8, y + 14, rm.name);
    out += `<rect x="${L}" y="${y}" width="${PW}" height="20" fill="${COL.sunken}" rx="4"/>`;
  });
  dObj.room_bars.forEach(([rIdx, kind, s, e, label, gid, dly]) => {
    const x = xOf(s), w = Math.max(1.5, xOf(e) - x), y = 28 + rIdx * 29;
    const tip = kind === "prep"
      ? `${META.rooms[rIdx].name} · הכנה · ${fmtClock(s)}–${fmtClock(e)} (${(e - s).toFixed(0)} דק')`
      : `${META.rooms[rIdx].name} · קבוצה ${gid} ${kind === "win" ? "הצליחה" : "לא הצליחה"} · ${fmtClock(s)}–${fmtClock(e)} · עיכוב ${dly} דק'`;
    out += `<rect x="${x}" y="${y + 2}" width="${w}" height="16" rx="3" fill="${barColor(kind)}" data-tip="${tip.replace(/"/g, "&quot;")}"/>`;
    if (w > 30 && label) out += `<text x="${x + w / 2}" y="${y + 13.5}" font-size="9" fill="#fff" fill-opacity=".9" text-anchor="middle" pointer-events="none">${label.replace("g", "")}</text>`;
  });

  // operators
  out += head(198, "מפעילים");
  const rowOf = {};
  dObj.shifts.forEach(([oid, sh, ss, se], row) => {
    rowOf[oid] = row;
    const y = 206 + row * 26;
    out += lbl(L - 8, y + 13, `מפעיל ${oid} · ${sh === "morning" ? "בוקר" : "ערב"}`);
    out += `<rect x="${xOf(ss)}" y="${y}" width="${Math.max(2, xOf(se) - xOf(ss))}" height="18" rx="4" fill="${COL.sunken}"/>`;
  });
  const x17 = xOf(420);
  out += `<line x1="${x17}" y1="202" x2="${x17}" y2="${206 + dObj.shifts.length * 26}" stroke="${COL.faint}" stroke-dasharray="3,3"/>`;
  dObj.op_tasks.forEach(([oid, sh, task, s, e, tgt]) => {
    const row = rowOf[oid];
    if (row === undefined) return;
    const y = 208 + row * 26, x = xOf(s), w = Math.max(1.5, xOf(e) - x);
    const col = task === "briefing" ? COL.brief : (task === "hint" ? COL.hint : COL.prep);
    const tip = `מפעיל ${oid} · ${taskLabel(task)} ${tgt} · ${fmtClock(s)}–${fmtClock(e)} (${(e - s).toFixed(1)} דק')`;
    out += `<rect x="${x}" y="${y}" width="${w}" height="14" rx="2" fill="${col}" data-tip="${tip.replace(/"/g, "&quot;")}"/>`;
  });

  // queues
  out += head(394, "תורים");
  const qTop = 402, qH = 104;
  out += `<rect x="${L}" y="${qTop}" width="${PW}" height="${qH}" fill="${COL.sunken}" rx="4"/>`;
  const snaps = dObj.snaps;
  let maxQ = 1;
  snaps.forEach(sn => { maxQ = Math.max(maxQ, sn.q[0].length, sn.q[1].length, sn.q[2].length, sn.q[3]); });
  const yQ = (v) => qTop + qH - 4 - (v / maxQ) * (qH - 12);
  [[s => s.q[0].length, COL.brief], [s => s.q[1].length, COL.lose], [s => s.q[2].length, COL.prep], [s => s.q[3], COL.hint]]
    .forEach(([get, col]) => {
      let pts = "";
      for (let i = 0; i < snaps.length; i++) {
        const y1 = yQ(get(snaps[i]));
        pts += `${xOf(snaps[i].t).toFixed(1)},${y1.toFixed(1)} `;
        if (i + 1 < snaps.length) pts += `${xOf(snaps[i + 1].t).toFixed(1)},${y1.toFixed(1)} `;
      }
      out += `<polyline fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round" points="${pts}"/>`;
    });
  out += lbl(L - 8, qTop + 12, maxQ) + lbl(L - 8, qTop + qH - 2, 0);
  [["ממתינות לתדרוך", COL.brief], ["ממתינות לחדר", COL.lose], ["חדרים להכנה", COL.prep], ["בקשות רמז", COL.hint]]
    .forEach(([name, col], i) => {
      const x = W - R - 12 - i * 112;
      out += `<line x1="${x - 14}" y1="${qTop + 13}" x2="${x}" y2="${qTop + 13}" stroke="${col}" stroke-width="2"/>`;
      out += `<text x="${x - 20}" y="${qTop + 17}" font-size="10" fill="${COL.muted}" text-anchor="end">${name}</text>`;
    });

  out += playheadSVG(xOf(state.t), 18, H - 22);
  svg.innerHTML = out;
  attachScrubAndTooltips(svg, L, PW, minT, maxT);
}

function attachScrubAndTooltips(svg, L, PW, minT, maxT) {
  const tipEl = document.getElementById("tooltip");
  let dragging = false;
  const scrubAt = (clientX) => {
    const rect = svg.getBoundingClientRect();
    const viewX = ((clientX - rect.left) / rect.width) * 1100;
    const frac = Math.max(0, Math.min(1, (viewX - L) / PW));
    state.playing = false;
    state.t = minT + frac * (maxT - minT);
    renderDynamic();
  };
  svg.onpointerdown = (e) => { dragging = true; svg.setPointerCapture(e.pointerId); scrubAt(e.clientX); };
  svg.onpointerup = () => { dragging = false; };
  svg.onpointermove = (e) => {
    if (dragging) { tipEl.style.display = "none"; scrubAt(e.clientX); return; }
    const tip = e.target && e.target.dataset ? e.target.dataset.tip : null;
    if (tip) {
      tipEl.textContent = tip;
      tipEl.style.display = "block";
      const w = tipEl.offsetWidth;
      tipEl.style.left = Math.min(window.innerWidth - w - 8, e.clientX + 12) + "px";
      tipEl.style.top = (e.clientY + 14) + "px";
    } else tipEl.style.display = "none";
  };
  svg.onpointerleave = () => { if (!dragging) tipEl.style.display = "none"; };
}

function renderEventFeed(dObj) {
  const kindCol = { win: COL.win, lose: COL.lose, interrupt: COL.hint, shift: COL.prep, start: COL.brief, close: COL.ink };
  const events = dObj.events.filter(ev => ev[0] <= state.t + 1e-6).slice(-60).reverse();
  document.getElementById("eventFeed").innerHTML = events.map(([t, kind, txt]) => `
    <div><time class="num">${fmtClock(t)}</time><i class="dot" style="background:${kindCol[kind] || COL.faint}"></i><span>${txt}</span></div>`
  ).join("") || '<div class="faint" style="display:block;">עוד לא התרחשו אירועים.</div>';
}

// ---------- compare ----------
function renderCompareView() {
  const bObj = DATA.days.base[state.day], sObj = DATA.days.smart[state.day];
  const { snap: bs, k: bk } = interpKpis(bObj, state.t);
  const { snap: ss, k: sk } = interpKpis(sObj, state.t);
  const pair = (label, b, s, diff, lowerBetter, unit, d) => `
    <div class="kpi"><div class="kpi-l">${label}</div>
      <div class="kpi-v">${num(s)}<small>${unit}</small></div>
      <div class="kpi-s"><span class="faint">בסיס ${num(b)}</span> · ${deltaText(diff, lowerBetter, "", "בסיס", d).replace(/ <span class="faint">לעומת בסיס<\/span>/, "")}</div></div>`;
  const qb = bs.q[0].length + bs.q[1].length + bs.q[2].length + bs.q[3];
  const qs = ss.q[0].length + ss.q[1].length + ss.q[2].length + ss.q[3];
  const ub = bk[6] + bk[7] + bk[8], us = sk[6] + sk[7] + sk[8];
  document.getElementById("cmpKpiGrid").innerHTML =
      pair("משחקים שהסתיימו", bk[1], sk[1], sk[1] - bk[1], false, "", 0)
    + pair("עיכוב ממוצע בתחילת משחק", bk[4].toFixed(1), sk[4].toFixed(1), sk[4] - bk[4], true, "דק'", 1)
    + pair("קטיעות הכנה", bk[9], sk[9], sk[9] - bk[9], true, "", 0)
    + pair("ניצולת מפעילים", ub.toFixed(0) + "%", us.toFixed(0) + "%", us - ub, true, "", 0)
    + pair("המתנה ממוצעת לרמז", (bk[5] * 60).toFixed(0), (sk[5] * 60).toFixed(0), (sk[5] - bk[5]) * 60, true, "שנ'", 0)
    + pair("בתורים כעת", qb, qs, qs - qb, true, "", 0);

  const side = (snap) => `<div class="rooms">${renderRoomCardsHTML(snap, state.t)}</div><div class="list">${renderOpsHTML(snap)}</div>`;
  document.getElementById("cmpBaseBody").innerHTML = side(bs);
  document.getElementById("cmpSmartBody").innerHTML = side(ss);

  const svg = document.getElementById("cmpSvg");
  const W = 1100, H = 360, L = 132, R = 16, PW = W - L - R;
  const minT = Math.min(-20, bObj.min_t, sObj.min_t), maxT = Math.max(META.close + 20, bObj.max_t, sObj.max_t);
  const xOf = (t) => L + ((t - minT) / (maxT - minT)) * PW;
  let out = axisSVG(xOf, maxT, 14, H - 22, H);
  const half = (obj, yOff, title, sw) => {
    out += `<rect x="${L - 70}" y="${yOff - 9}" width="9" height="9" rx="2" fill="${sw}"/>`;
    out += `<text x="${L - 8}" y="${yOff}" font-size="11" font-weight="600" fill="${COL.ink}" text-anchor="end">${title}</text>`;
    META.rooms.forEach((rm, i) => {
      const y = yOff + 8 + i * 26;
      out += `<text x="${L - 8}" y="${y + 13}" font-size="11" fill="${COL.muted}" text-anchor="end">${rm.name}</text>`;
      out += `<rect x="${L}" y="${y}" width="${PW}" height="18" fill="${COL.sunken}" rx="4"/>`;
    });
    obj.room_bars.forEach(([rIdx, kind, s, e]) => {
      const y = yOff + 8 + rIdx * 26, x = xOf(s), w = Math.max(1.5, xOf(e) - x);
      out += `<rect x="${x}" y="${y + 2}" width="${w}" height="14" rx="3" fill="${barColor(kind)}"/>`;
    });
  };
  half(bObj, 16, "בסיס", COL.polBase);
  half(sObj, 186, "חלופית", COL.polAlt);
  const xc = xOf(META.close);
  out += `<line x1="${xc}" y1="14" x2="${xc}" y2="${H - 22}" stroke="${COL.faint}" stroke-dasharray="3,3"/>`;
  out += playheadSVG(xOf(state.t), 14, H - 22);
  svg.innerHTML = out;
  attachScrubAndTooltips(svg, L, PW, minT, maxT);
}

// ---------- 50-week summary ----------
function niceStep(maxV) {
  const raw = maxV / 4, p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}
function renderSummary() {
  const s = DATA.summary;
  if (!s) return;
  document.getElementById("sumHeader").textContent = `${s.weeks} שבועות, אותם שבועות לשתי המדיניות`;
  const f2 = v => Number(v).toFixed(2);
  const pm = (v, ci) => num(`${f2(v)} ± ${f2(ci)}`);
  document.getElementById("pairedTbl").innerHTML = `
    <thead><tr><th>מדד</th><th class="n">בסיס</th><th class="n">חלופית</th><th class="n">הפרש</th><th>מובהקות</th></tr></thead>
    <tbody>${s.paired.map(r => `
      <tr>
        <td>${r.label} <span class="faint">(${r.unit})</span></td>
        <td class="n">${pm(r.base, r.base_ci)}</td>
        <td class="n">${pm(r.smart, r.smart_ci)}</td>
        <td class="n"><b style="font-weight:600">${num(`${signed(r.diff, 2)} ± ${f2(r.diff_ci)}`)}</b></td>
        <td class="sig">${r.sig ? '<span class="status"><i class="dot" style="background:var(--ink)"></i>מובהק</span>' : '<span class="faint">לא מובהק</span>'}</td>
      </tr>`).join("")}</tbody>`;

  const specs = [
    ["util", "ניצולת מפעילים לפי משימה", "%", ""],
    ["delay_day", "עיכוב ממוצע לפי יום", "דק'", ""],
    ["delay_slot", "עיכוב ממוצע לפי מועד", "דק'", "wide"],
    ["occ_room", "אחוז זמן משחק בחדר", "%", ""],
    ["hint_wait", "המתנה לרמז לפי עצמאות", "דק'", ""],
    ["success_diff", "אחוז הצלחה לפי קושי", "%", ""],
    ["success_skill", "אחוז הצלחה לפי מיומנות", "%", ""],
  ];
  document.getElementById("summaryCharts").innerHTML = specs.map(([key, title, unit, cls]) => {
    const items = s.charts[key];
    const W = cls ? 1100 : 540, H = 220, L = 40, R = 12, B = 34, T = 12, PW = W - L - R, PH = H - T - B;
    const top = Math.max(...items.map(it => Math.max(it.base + it.base_ci, it.smart + it.smart_ci)));
    const step = niceStep(top), maxV = Math.ceil(top / step) * step || 1;
    const n = items.length, grpW = PW / n, bw = Math.min(20, grpW * 0.3);
    const yOf = v => T + PH - (v / maxV) * PH;
    let g = "";
    for (let v = 0; v <= maxV + 1e-9; v += step) {
      const y = yOf(v);
      g += `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}" stroke="${COL.line}"/>`;
      g += `<text x="${L - 6}" y="${y + 3.5}" font-size="10" fill="${COL.muted}" text-anchor="end">${+v.toFixed(2)}</text>`;
    }
    items.forEach((it, i) => {
      const cx = L + grpW * (n - 1 - i + 0.5);   // right-to-left category order
      const bar = (val, ci, x0, col) => {
        const y = yOf(val);
        g += `<rect x="${x0}" y="${y}" width="${bw}" height="${Math.max(0, T + PH - y)}" fill="${col}" rx="2"/>`;
        g += `<line x1="${x0 + bw / 2}" y1="${yOf(val + ci)}" x2="${x0 + bw / 2}" y2="${yOf(Math.max(0, val - ci))}" stroke="${COL.muted}" stroke-width="1"/>`;
      };
      bar(it.base, it.base_ci, cx + 1, COL.polBase);
      bar(it.smart, it.smart_ci, cx - bw - 1, COL.polAlt);
      g += `<text x="${cx}" y="${H - 12}" font-size="11" fill="${COL.ink}" fill-opacity=".75" text-anchor="middle">${it.label}</text>`;
    });
    return `
      <div class="card panel ${cls}">
        <div class="h2"><span>${title} <span class="faint" style="font-weight:400">(${unit})</span></span>
          <small class="legend" style="gap:10px"><span><i class="dot" style="background:var(--pol-base);border-radius:2px"></i>בסיס</span><span><i class="dot" style="background:var(--pol-alt);border-radius:2px"></i>חלופית</span></small></div>
        <svg class="chart" viewBox="0 0 ${W} ${H}">${g}</svg>
      </div>`;
  }).join("");
}

initUI();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", default="base", choices=list(POLICIES))
    ap.add_argument("--week", type=int, default=0)
    ap.add_argument("--day", type=int, default=5)
    ap.add_argument("--summary-weeks", type=int, default=C.N_WEEKS,
                    help="Weeks to aggregate in summary tab (0 skips)")
    ap.add_argument("--no-png", action="store_true")
    ap.add_argument("--no-html", action="store_true")
    args = ap.parse_args()

    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)

    if not args.no_png:
        trace = Trace()
        simulate_week(args.week, POLICIES[args.policy], trace_day=args.day, trace=trace)
        path = out / f"dashboard_{args.policy}_w{args.week}_{C.DAY_NAMES[args.day]}.png"
        draw(trace, f"Escape rooms - {C.DAY_NAMES[args.day]}, week {args.week}, "
                    f"policy: {args.policy}", path)
        print(f"saved {path}")

    if not args.no_html:
        html_path = build_interactive_dashboard(
            week=args.week,
            seed=C.SEED,
            out_path=out / "dashboard.html",
            default_day=args.day,
            default_policy=args.policy,
            summary_weeks=args.summary_weeks,
        )
        print(f"saved {html_path}")


if __name__ == "__main__":
    main()
