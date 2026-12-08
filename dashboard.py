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
<title>עניין של זמן: סימולציית מתחם חדרי הבריחה</title>
<meta name="description" content="יום אחד במתחם חדרי הבריחה, דקה אחר דקה, והשוואה בין מדיניות הבסיס למדיניות החלופית על פני 50 שבועות.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Host+Grotesk:wght@400;500&family=Heebo:wght@400;500&family=Atkinson+Hyperlegible+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
/* Hallmark · shape: app screen · genre: modern-minimal · theme: Console (deal 2/3, seed simulation-dashboard-escape-room-complex-4d62·a284ef94·2026-12-04·r0) · redesign: full
 * nav: top bar, view tabs and day tabs over a sticky clock strip · signature: the day clock and the timeline trace with an amber playhead · states: full (data is baked into the file; no loading or error path exists) · console: paper
 * axes: dark/grotesk-sans/chromatic-amber · posture: restrained · contrast: pass · v2.0.0 */
/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 · weakest: H, six readings still compete; the clock is set large and the readings sit one step down in one hairline strip */
:root {
  color-scheme: light;
  --space-3xs: 2px; --space-2xs: 4px; --space-xs: 8px; --space-sm: 12px; --space-md: 16px; --space-lg: 24px; --space-xl: 40px; --space-2xl: 64px;
  --text-xs: 0.75rem; --text-sm: 0.875rem; --text-md: 1rem; --text-lg: 1.2rem; --text-xl: 1.44rem; --text-2xl: 1.728rem; --text-3xl: 2.074rem; --text-clock: 3.5rem;
  --ease-out: cubic-bezier(0.16, 1, 0.3, 1); --ease-in-out: cubic-bezier(0.65, 0, 0.35, 1);
  --dur-micro: 120ms; --dur-short: 220ms;
  --container: 1440px; --gutter: 32px;
  --z-raised: 10; --z-sticky: 200; --z-tooltip: 600;
  --color-paper: oklch(96.5% 0.006 85); --color-paper-2: oklch(99.3% 0.004 85); --color-paper-3: oklch(94% 0.008 85);
  --color-ink: oklch(19% 0.010 60); --color-ink-2: oklch(34% 0.010 60); --color-muted: oklch(48% 0.010 60);
  --color-rule: oklch(89% 0.008 75); --color-rule-2: oklch(80% 0.010 75);
  --color-accent: oklch(54% 0.14 70); --color-accent-ink: oklch(98.5% 0.005 85); --color-accent-soft: oklch(93% 0.045 80); --color-focus: oklch(54% 0.14 70);
  --color-accent-hover: oklch(49% 0.14 70);
  --color-cool: oklch(52% 0.14 250); --color-cool-soft: oklch(93% 0.035 250);
  --color-ok: oklch(50% 0.13 150); --color-ok-soft: oklch(94% 0.04 150); --color-bad: oklch(52% 0.17 25); --color-bad-soft: oklch(94% 0.035 25);
  /* what the operators do is amber (a person), strongest when a group is waiting on them; games are cool (the rooms, measured) */
  --act-hint: oklch(58% 0.15 70); --act-brief: oklch(72% 0.12 75); --act-prep: oklch(84% 0.07 78);
  --act-win: oklch(52% 0.14 250); --act-lose: oklch(68% 0.07 250);
  --pol-alt: oklch(19% 0.010 60); --pol-base: oklch(76% 0.012 75);
  --tooltip-shadow: oklch(20% 0.01 60 / 0.12);
  --font-display: "Host Grotesk", "Heebo", ui-sans-serif, system-ui, sans-serif; --font-body: var(--font-display);
  --font-outlier: "Atkinson Hyperlegible Mono", ui-monospace, monospace;
  --radius-card: 10px; --radius-pill: 6px; --radius-chip: 4px; --rule-hair: 1px;
  --tracking-display: -0.03em;
}
*, *::before, *::after { box-sizing: border-box; }
html, body { overflow-x: clip; }
html { scrollbar-color: var(--color-rule-2) var(--color-paper); }
body { margin: 0; background: var(--color-paper); color: var(--color-ink); font-family: var(--font-body); font-size: var(--text-md); line-height: 1.5; -webkit-font-smoothing: antialiased; caret-color: var(--color-accent); }
::selection { background: color-mix(in oklab, var(--color-accent) 25%, transparent); }
:focus-visible { outline: 2px solid var(--color-focus); outline-offset: 2px; }
h1, h2 { margin: 0; font-family: var(--font-display); font-weight: 500; font-synthesis: none; letter-spacing: var(--tracking-display); line-height: 1.1; overflow-wrap: break-word; min-width: 0; text-wrap: balance; }
p { margin: 0; text-wrap: pretty; }
svg { display: block; }
button { font: inherit; color: inherit; }
.hidden, [hidden] { display: none !important; }
.num { direction: ltr; unicode-bidi: isolate; display: inline-block; font-family: var(--font-outlier); font-variant-numeric: tabular-nums slashed-zero; }
.muted { color: var(--color-muted); }
.ink2 { color: var(--color-ink-2); }

.wrap { width: 100%; max-width: var(--container); margin-inline: auto; padding: var(--space-lg) var(--gutter) var(--space-2xl); }

/* ---------- top bar ---------- */
.top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-md); padding-bottom: var(--space-md); border-bottom: var(--rule-hair) solid var(--color-rule); }
.brand h1 { font-size: var(--text-xl); }
.brand p { margin-top: var(--space-2xs); font-size: var(--text-sm); color: var(--color-muted); }

/* tabs: a row of plain text controls, the current one underlined in amber */
.tabs { display: flex; flex-wrap: wrap; gap: var(--space-2xs); }
.tabs button {
  min-height: 36px; padding: 0 var(--space-sm); border: 0; border-radius: var(--radius-pill); background: transparent;
  color: var(--color-muted); font-size: var(--text-sm); font-weight: 500; cursor: pointer;
  box-shadow: inset 0 -2px 0 transparent;
  transition: color var(--dur-micro) var(--ease-out), background-color var(--dur-micro) var(--ease-out), transform var(--dur-micro) var(--ease-out);
}
.tabs button.on { color: var(--color-ink); background: var(--color-paper-2); box-shadow: inset 0 -2px 0 var(--color-accent); }
.tabs button:active { transform: scale(0.97); }
.tabs button:disabled { opacity: 0.55; cursor: not-allowed; }
.tabs a.tab-link {
  display: inline-flex; align-items: center; min-height: 36px; padding: 0 var(--space-sm); border-radius: var(--radius-pill);
  color: var(--color-muted); font-size: var(--text-sm); font-weight: 500; text-decoration: none;
  transition: color var(--dur-micro) var(--ease-out), background-color var(--dur-micro) var(--ease-out);
}
.tabs a.tab-link:hover { color: var(--color-ink); background: var(--color-paper-2); }
.days { padding-block: var(--space-sm); }

/* ---------- the clock strip ---------- */
.deck {
  position: sticky; top: 0; z-index: var(--z-sticky);
  display: grid; grid-template-columns: auto auto minmax(0, 1fr) auto; align-items: center; gap: var(--space-lg);
  padding: var(--space-sm) var(--space-md); margin-bottom: var(--space-lg);
  background: var(--color-paper-3); border: var(--rule-hair) solid var(--color-rule); border-radius: var(--radius-card);
}
.clock { display: flex; align-items: baseline; gap: var(--space-sm); min-width: 15rem; }
.clock b { font-family: var(--font-outlier); font-size: var(--text-clock); font-weight: 400; letter-spacing: -0.04em; line-height: 1; color: var(--color-ink); }
.clock span { font-size: var(--text-sm); color: var(--color-muted); }
.clock span.over { color: var(--color-bad); }
.transport { display: flex; align-items: center; gap: var(--space-xs); }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: var(--space-xs);
  min-height: 36px; padding: 0 var(--space-sm); border: var(--rule-hair) solid var(--color-rule-2); border-radius: var(--radius-pill);
  background: var(--color-paper-2); color: var(--color-ink); font-size: var(--text-sm); font-weight: 500; cursor: pointer;
  transition: background-color var(--dur-micro) var(--ease-out), border-color var(--dur-micro) var(--ease-out), transform var(--dur-micro) var(--ease-out);
}
.btn svg { width: 14px; height: 14px; fill: currentColor; flex-shrink: 0; }
.btn.icon { width: 36px; padding: 0; }
.btn.primary { min-width: 104px; background: var(--color-accent); border-color: var(--color-accent); color: var(--color-accent-ink); }
.btn:active { transform: scale(0.97); }
.btn:disabled { opacity: 0.55; cursor: not-allowed; }
.scrub { display: grid; gap: var(--space-2xs); min-width: 0; }
.scrub input[type=range] { -webkit-appearance: none; appearance: none; width: 100%; height: 20px; margin: 0; background: transparent; cursor: pointer; }
.scrub input[type=range]::-webkit-slider-runnable-track { height: 2px; border-radius: 2px; background: linear-gradient(to left, var(--color-ink-2) var(--p, 0%), var(--color-rule-2) var(--p, 0%)); }
.scrub input[type=range]::-moz-range-track { height: 2px; background: var(--color-rule-2); }
.scrub input[type=range]::-moz-range-progress { height: 2px; background: var(--color-ink-2); }
.scrub input[type=range]::-webkit-slider-thumb { -webkit-appearance: none; width: 10px; height: 10px; margin-top: calc(-1 * var(--space-2xs)); border-radius: 50%; background: var(--color-accent); border: 0; }
.scrub input[type=range]::-moz-range-thumb { width: 10px; height: 10px; border-radius: 50%; background: var(--color-accent); border: 0; }
.jumps { display: flex; justify-content: space-between; }
.jumps button { border: 0; background: none; padding: 0 var(--space-2xs); min-height: 24px; color: var(--color-muted); font-family: var(--font-outlier); font-size: var(--text-xs); cursor: pointer; transition: color var(--dur-micro) var(--ease-out); }
.speed { display: flex; align-items: center; gap: var(--space-xs); }
.speed > span { font-size: var(--text-sm); color: var(--color-muted); }
.speed .tabs button { min-height: 32px; padding: 0 var(--space-xs); font-family: var(--font-outlier); font-weight: 400; }

/* ---------- surfaces: panels cut from one sheet with 1px seams ---------- */
.panels { display: grid; gap: var(--rule-hair); background: var(--color-rule); color: var(--color-ink); border: var(--rule-hair) solid var(--color-rule); border-radius: var(--radius-card); overflow: hidden; margin-bottom: var(--space-lg); }
.panels > * { background: var(--color-paper-2); color: var(--color-ink); padding: var(--space-md); min-width: 0; }
.card { background: var(--color-paper-2); color: var(--color-ink); border: var(--rule-hair) solid var(--color-rule); border-radius: var(--radius-card); padding: var(--space-md); margin-bottom: var(--space-lg); }
.h2 { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: var(--space-xs) var(--space-md); margin-bottom: var(--space-sm); }
.h2 h2 { font-size: var(--text-md); letter-spacing: -0.01em; }
.h2 small { font-size: var(--text-sm); color: var(--color-muted); }
.sec { display: flex; align-items: baseline; justify-content: space-between; gap: var(--space-md); margin: 0 0 var(--space-sm); }
.sec h2 { font-size: var(--text-lg); }
.sec small { font-size: var(--text-sm); color: var(--color-muted); }

/* readings */
.kpis { grid-template-columns: repeat(6, minmax(0, 1fr)); }
.kpi-l { font-size: var(--text-sm); color: var(--color-muted); }
.kpi-v { display: flex; align-items: baseline; gap: var(--space-xs); margin: var(--space-2xs) 0; }
.kpi-v .num { font-variant-numeric: tabular-nums slashed-zero; font-size: var(--text-3xl); line-height: 1.1; color: var(--color-ink); }
.kpi-v small { font-size: var(--text-sm); color: var(--color-muted); }
.kpi-s { font-size: var(--text-sm); color: var(--color-muted); }
.delta { font-family: var(--font-outlier); }
.delta.good { color: var(--color-ok); }
.delta.bad { color: var(--color-bad); }
.split { display: flex; height: 4px; margin-top: var(--space-xs); background: var(--color-rule); border-radius: 2px; overflow: hidden; direction: ltr; }

/* rooms */
.rooms { grid-template-columns: repeat(5, minmax(0, 1fr)); }
.room { display: flex; flex-direction: column; gap: var(--space-xs); min-height: 13rem; }
.room-h { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--space-xs); }
.room-n { font-weight: 500; }
.room-m { font-size: var(--text-sm); color: var(--color-muted); }
.row { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-xs); font-size: var(--text-sm); }
.chip { display: inline-flex; align-items: center; flex-shrink: 0; padding: 0 var(--space-xs); min-height: 22px; border: var(--rule-hair) solid var(--color-rule-2); border-radius: var(--radius-chip); font-size: var(--text-xs); font-weight: 500; color: var(--color-ink); white-space: nowrap; }
.chip.playing { background: var(--color-cool-soft); border-color: var(--color-cool-soft); }
.chip.ready { background: var(--color-ok-soft); border-color: var(--color-ok-soft); }
.chip.prepping { background: var(--color-accent-soft); border-color: var(--color-accent-soft); }
.chip.needs_prep { background: var(--color-bad-soft); border-color: var(--color-bad-soft); }
.chip.busy { background: var(--color-accent-soft); border-color: var(--color-accent-soft); }
.chip.off { color: var(--color-muted); border-color: var(--color-rule); }
.stages { display: grid; grid-template-columns: repeat(3, 1fr); gap: var(--space-2xs); direction: ltr; }
.stages i { height: 2px; border-radius: 1px; background: var(--color-rule-2); }
.stages i.done { background: var(--color-ink-2); }
.stages i.cur { background: var(--color-cool); }
.bar { height: 4px; border-radius: 2px; background: var(--color-rule); overflow: hidden; direction: ltr; }
.bar > div { height: 100%; transform-origin: left center; }
.note { font-size: var(--text-sm); color: var(--color-ink-2); }
.note.wait { color: var(--color-accent); }
.room-f { margin-top: auto; padding-top: var(--space-xs); border-top: var(--rule-hair) solid var(--color-rule); font-size: var(--text-sm); color: var(--color-muted); }

/* lower band: operators, queues, log */
.lower { grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr) minmax(0, 1.4fr); }
.list > div { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--space-xs) var(--space-sm); padding: var(--space-xs) 0; border-top: var(--rule-hair) solid var(--color-rule); }
.list > div:first-child { border-top: 0; padding-top: 0; }
.list.ops > div { grid-template-columns: minmax(6rem, auto) minmax(0, 1fr) auto; }
.list > div.off { color: var(--color-muted); }
.who b { font-weight: 500; }
.who span { margin-inline-start: var(--space-xs); font-size: var(--text-sm); color: var(--color-muted); }
.tgt { font-size: var(--text-sm); color: var(--color-muted); margin-inline-start: var(--space-xs); }
.load { font-size: var(--text-sm); color: var(--color-muted); }
.load .wait { color: var(--color-accent); }
.q-l { font-size: var(--text-sm); }
.q-ids { font-family: var(--font-outlier); font-size: var(--text-xs); color: var(--color-muted); margin-top: var(--space-3xs); direction: ltr; unicode-bidi: isolate; text-align: right; }
.q-n { font-family: var(--font-outlier); font-size: var(--text-xl); color: var(--color-ink); }
.q-n.zero { color: var(--color-muted); }
.feed { max-height: 22rem; overflow-y: auto; border-inline-start: var(--rule-hair) solid var(--color-rule-2); padding-inline-start: var(--space-sm); }
.feed > div { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: var(--space-sm); padding: var(--space-2xs) 0; font-size: var(--text-sm); color: var(--color-ink-2); }
.feed time { color: var(--color-cool); font-size: var(--text-xs); padding-top: var(--space-3xs); }
.feed .empty { display: block; color: var(--color-muted); }

/* charts */
.chart { width: 100%; height: auto; direction: ltr; }
.chart text { font-family: var(--font-body); }
.chart .m { font-family: var(--font-outlier); }
.scrubbable { cursor: crosshair; touch-action: none; }
.legend { display: flex; flex-wrap: wrap; gap: var(--space-xs) var(--space-md); font-size: var(--text-sm); color: var(--color-muted); }
.legend span { display: inline-flex; align-items: center; gap: var(--space-xs); }
.sw { width: 12px; height: 8px; border-radius: 2px; flex-shrink: 0; }
.tooltip {
  position: fixed; z-index: var(--z-tooltip); pointer-events: none; display: none; max-width: 20rem;
  padding: var(--space-xs) var(--space-sm); border: var(--rule-hair) solid var(--color-rule-2); border-radius: var(--radius-pill);
  background: var(--color-paper-3); color: var(--color-ink); font-size: var(--text-sm); white-space: pre-line;
  box-shadow: 0 4px 16px var(--tooltip-shadow);
}

/* compare */
.cmp { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-lg); margin-bottom: var(--space-lg); }
.pol-h { display: flex; align-items: center; gap: var(--space-xs); margin-bottom: var(--space-sm); }
.pol-h h2 { font-size: var(--text-lg); }
.rooms-rows { grid-template-columns: minmax(0, 1fr); }
.rooms-rows .room { min-height: 0; display: grid; grid-template-columns: minmax(7rem, 0.9fr) minmax(0, 1.6fr) auto; align-items: start; gap: var(--space-xs) var(--space-md); }
.rooms-rows .room-f { margin: 0; padding: 0; border: 0; grid-column: 2 / 3; }
.rooms-rows .room-body { display: grid; gap: var(--space-xs); }

/* summary */
.tbl { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
.tbl th { text-align: right; font-weight: 500; color: var(--color-muted); padding: var(--space-xs) var(--space-sm); border-bottom: var(--rule-hair) solid var(--color-rule-2); white-space: nowrap; }
.tbl td { padding: var(--space-xs) var(--space-sm); border-bottom: var(--rule-hair) solid var(--color-rule); }
.tbl tr:last-child td { border-bottom: 0; }
.tbl .n { text-align: left; white-space: nowrap; }
.tbl .n .num { font-size: var(--text-sm); }
.tbl td.n.d .num { color: var(--color-ink); font-weight: 500; }
.tbl td.n:not(.d) .num { color: var(--color-ink-2); }
.tbl .u { color: var(--color-muted); }
.charts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.charts .wide { grid-column: 1 / -1; }

@media (hover: hover) and (pointer: fine) {
  .tabs button:hover:not(.on) { color: var(--color-ink); background: var(--color-paper-2); }
  .btn:hover { background: var(--color-paper); border-color: var(--color-muted); }
  .btn.primary:hover { background: var(--color-accent-hover); border-color: var(--color-accent-hover); }
  .jumps button:hover { color: var(--color-ink); }
}
@media (max-width: 1180px) {
  .deck { grid-template-columns: auto auto minmax(0, 1fr); }
  .speed { grid-column: 1 / -1; }
  .kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .rooms { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .lower { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .lower > :last-child { grid-column: 1 / -1; }
  .cmp { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 720px) {
  :root { --gutter: 16px; --text-clock: 2.5rem; }
  .deck { position: static; grid-template-columns: minmax(0, 1fr); }
  .kpis, .rooms, .lower, .charts { grid-template-columns: minmax(0, 1fr); }
  .lower > :last-child, .charts .wide { grid-column: auto; }
  .rooms-rows .room { grid-template-columns: minmax(0, 1fr); }
  .rooms-rows .room-f { grid-column: auto; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: 0.01ms !important; animation-duration: 0.01ms !important; }
  .tabs button:active, .btn:active { transform: none; }
}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="brand">
      <h1>עניין של זמן</h1>
      <p id="subtitle"></p>
    </div>
    <nav class="tabs" id="viewTabs" role="tablist" aria-label="תצוגה">
      <button type="button" data-view="smart">מדיניות חלופית</button>
      <button type="button" data-view="base">מדיניות בסיס</button>
      <button type="button" data-view="compare">השוואה</button>
      <button type="button" data-view="summary" id="tabSummary">סיכום 50 שבועות</button>
      <a class="tab-link" href="../viewer/index.html" lang="en" dir="ltr">Live Simulation</a>
    </nav>
  </header>

  <div class="days" id="subbar">
    <div class="tabs" id="dayBar" aria-label="יום"></div>
  </div>

  <div class="deck" id="playbackBar">
    <div class="clock"><b class="num" id="clockTxt">10:00</b><span id="phaseTxt"></span></div>
    <div class="transport">
      <button type="button" class="btn primary" id="btnPlay"></button>
      <button type="button" class="btn icon" id="btnPrev" title="האירוע הקודם (→)" aria-label="האירוע הקודם"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10 3h2v10h-2zM9 8L3 13V3z"/></svg></button>
      <button type="button" class="btn icon" id="btnNext" title="האירוע הבא (←)" aria-label="האירוע הבא"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 3h2v10H4zM7 8l6-5v10z"/></svg></button>
    </div>
    <div class="scrub">
      <input type="range" id="scrubber" min="0" max="750" step="0.5" value="0" aria-label="זמן">
      <div class="jumps" dir="ltr">
        <button type="button" class="jmp" data-t="0">10:00</button>
        <button type="button" class="jmp" data-t="300">15:00</button>
        <button type="button" class="jmp" data-t="420">17:00</button>
        <button type="button" class="jmp" data-t="750">22:30</button>
      </div>
    </div>
    <div class="speed">
      <span>מהירות</span>
      <div class="tabs" id="speedSeg" dir="ltr">
        <button type="button" data-spd="2">2×</button><button type="button" data-spd="10" class="on">10×</button><button type="button" data-spd="30">30×</button><button type="button" data-spd="60">60×</button>
      </div>
    </div>
  </div>

  <!-- one policy, one day -->
  <main id="liveView" class="view">
    <div class="panels kpis" id="kpiGrid"></div>

    <div class="sec"><h2>חדרים</h2><small id="roomsNote"></small></div>
    <div class="panels rooms" id="roomsGrid"></div>

    <section class="card">
      <div class="h2">
        <h2>ציר זמן</h2>
        <div class="legend">
          <span><i class="sw" style="background:var(--act-win)"></i>משחק שהצליח</span>
          <span><i class="sw" style="background:var(--act-lose)"></i>תם הזמן</span>
          <span><i class="sw" style="background:var(--act-brief)"></i>תדרוך</span>
          <span><i class="sw" style="background:var(--act-hint)"></i>רמז</span>
          <span><i class="sw" style="background:var(--act-prep)"></i>הכנת חדר</span>
        </div>
      </div>
      <svg class="chart scrubbable" id="ganttSvg" viewBox="0 0 1100 560" role="img" aria-label="ציר הזמן של היום: חדרים, מפעילים ותורים. לחצו או גררו כדי לנוע בזמן."></svg>
    </section>

    <div class="panels lower">
      <section><div class="h2"><h2>מפעילים</h2></div><div class="list ops" id="opsGrid"></div></section>
      <section><div class="h2"><h2>תורים</h2></div><div class="list" id="queuesBox"></div></section>
      <section><div class="h2"><h2>יומן אירועים</h2></div><div class="feed" id="eventFeed"></div></section>
    </div>
  </main>

  <!-- both policies, same day, same minute -->
  <main id="compareView" class="view hidden">
    <div class="panels kpis" id="cmpKpiGrid"></div>
    <div class="cmp">
      <section>
        <div class="pol-h"><i class="sw" style="background:var(--pol-base)"></i><h2>מדיניות בסיס</h2></div>
        <div id="cmpBaseBody"></div>
      </section>
      <section>
        <div class="pol-h"><i class="sw" style="background:var(--pol-alt)"></i><h2>מדיניות חלופית</h2></div>
        <div id="cmpSmartBody"></div>
      </section>
    </div>
    <section class="card">
      <div class="h2"><h2>החדרים בשתי המדיניות</h2><small>אותן הזמנות בדיוק. לחצו כדי לנוע בזמן.</small></div>
      <svg class="chart scrubbable" id="cmpSvg" viewBox="0 0 1100 360" role="img" aria-label="תפוסת החדרים בשתי המדיניות לאורך היום"></svg>
    </section>
  </main>

  <!-- 50 weeks -->
  <main id="summaryView" class="view hidden">
    <section class="card">
      <div class="h2"><h2 id="sumHeader"></h2><small>הפרש = חלופית פחות בסיס, שבוע מול שבוע, רווח סמך 95%</small></div>
      <div style="overflow-x:auto;"><table class="tbl" id="pairedTbl"></table></div>
    </section>
    <div class="panels charts" id="summaryCharts"></div>
  </main>
</div>

<div class="tooltip" id="tooltip" role="tooltip"></div>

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

// every colour comes from the CSS tokens, read once at start
const COL = {};
function readColours() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n) => cs.getPropertyValue(n).trim();
  Object.assign(COL, {
    win: v("--act-win"), lose: v("--act-lose"), prep: v("--act-prep"), brief: v("--act-brief"), hint: v("--act-hint"),
    ink: v("--color-ink"), ink2: v("--color-ink-2"), muted: v("--color-muted"), rule: v("--color-rule"), rule2: v("--color-rule-2"),
    track: v("--color-paper-3"), onBar: v("--color-paper-2"), accent: v("--color-accent"), cool: v("--color-cool"), coolSoft: v("--color-cool-soft"),
    polAlt: v("--pol-alt"), polBase: v("--pol-base"),
  });
}
const POL_HE = { smart: "חלופית", base: "בסיס" };
const ICON_PLAY = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M12 2.5v11L3 8z"/></svg>';
const ICON_PAUSE = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2.5h3v11H4zM9 2.5h3v11H9z"/></svg>';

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
  if (Math.abs(diff) < Math.pow(10, -d) / 2) return `כמו ${vsLabel}`;
  const good = lowerIsBetter ? diff < 0 : diff > 0;
  return `<span class="delta ${good ? "good" : "bad"}">${num(signed(diff, d))}${unit}</span> לעומת ${vsLabel}`;
}
const attr = (s) => s.replace(/"/g, "&quot;");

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
function roomStatus(st) {
  if (st === "ready") return "מוכן";
  if (st === "playing") return "במשחק";
  if (st === "prepping") return "בהכנה";
  return "ממתין להכנה";
}
function getDayBounds() {
  const b = DATA.days.base[state.day];
  const s = DATA.days.smart[state.day];
  return { min_t: Math.min(b.min_t, s.min_t), max_t: Math.max(b.max_t, s.max_t) };
}

// ---------- setup ----------
function initUI() {
  readColours();
  const nWeeks = DATA.summary ? DATA.summary.weeks : null;
  document.getElementById("subtitle").textContent =
    `סימולציית מתחם חדרי הבריחה, מוצג שבוע ${META.week + 1}${nWeeks ? ` מתוך ${nWeeks}` : ""}`;
  if (!DATA.summary) document.getElementById("tabSummary").classList.add("hidden");

  const dayBar = document.getElementById("dayBar");
  META.days.forEach((dname, i) => {
    const b = document.createElement("button");
    b.type = "button";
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
  else { ph.textContent = `אחרי הסגירה, +${(state.t - META.close).toFixed(0)} דק'`; ph.className = "over"; }
}

function render(viewChanged = false) {
  document.querySelectorAll("#viewTabs button").forEach(b => {
    const on = b.dataset.view === state.view;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  document.querySelectorAll("#dayBar button").forEach((b, i) => b.classList.toggle("on", i === state.day));

  const isSum = state.view === "summary";
  document.getElementById("playbackBar").classList.toggle("hidden", isSum);
  document.getElementById("subbar").classList.toggle("hidden", isSum);
  const views = { liveView: !isSum && state.view !== "compare", compareView: state.view === "compare", summaryView: isSum };
  Object.entries(views).forEach(([id, show]) => document.getElementById(id).classList.toggle("hidden", !show));
  renderDynamic();
}

// the inside of one room: what is happening in it now
function roomBody(rs, t) {
  const [status, gid, stage, inHint, pendHint, gStart, gSlot, gSize, gSkill, gIndep, gOp, pOp, pRem, pStart] = rs;
  if (status === "playing") {
    const elapsed = Math.max(0, t - gStart);
    const frac = Math.min(1, elapsed / 60.0);
    const stages = [1, 2, 3].map(s => `<i class="${s < stage ? "done" : (s === stage ? "cur" : "")}"></i>`).join("");
    const who = inHint
      ? `<div class="note wait">מפעיל ${gOp} נותן רמז</div>`
      : (pendHint
          ? `<div class="note wait">ממתינה לרמז ממפעיל ${gOp}</div>`
          : `<div class="note muted">באחריות מפעיל ${gOp}</div>`);
    return `
      <div class="row"><span>קבוצה ${gid}, ${gSize} משתתפים</span><span class="muted">${num(elapsed.toFixed(0) + "/60")}</span></div>
      <div class="room-m">${META.skills_he[gSkill] || gSkill}, עצמאות ${META.indep_he[gIndep] || gIndep}, מועד ${num(fmtClock(gSlot))}</div>
      <div class="stages" title="שלב ${stage} מתוך 3">${stages}</div>
      <div class="bar"><div style="transform:scaleX(${frac.toFixed(4)});background:${inHint ? "var(--act-hint)" : "var(--act-win)"}"></div></div>
      ${who}`;
  }
  if (status === "prepping") {
    const done = Math.max(0, t - pStart);
    const frac = pRem > 0 ? Math.min(1, done / pRem) : 1;
    return `
      <div class="row"><span>מפעיל ${pOp} מכין את החדר</span><span class="muted">${num(Math.max(0, pRem - done).toFixed(1))} דק'</span></div>
      <div class="bar"><div style="transform:scaleX(${frac.toFixed(4)});background:var(--act-prep)"></div></div>`;
  }
  if (status === "needs_prep") return `<div class="note muted">צריך הכנה של ${num(pRem.toFixed(1))} דק'</div>`;
  return "";
}
function roomFoot(rs) {
  const wGid = rs[14], nGid = rs[15], nSlot = rs[16];
  if (wGid !== null) return `<span class="ink2">קבוצה ${wGid} תודרכה וממתינה</span>`;
  if (nGid !== null) return `הבאה: קבוצה ${nGid} ב-${num(fmtClock(nSlot))}`;
  return "אין הזמנות נוספות היום";
}
function renderRoomCardsHTML(snap, t) {
  return META.rooms.map((rm, idx) => {
    const rs = snap.r[idx];
    return `
      <div class="room">
        <div class="room-h">
          <div><div class="room-n">${rm.name}</div><div class="room-m">${rm.diff_he}, ${num(rm.cap)} משתתפים</div></div>
          <span class="chip ${rs[0]}">${roomStatus(rs[0])}</span>
        </div>
        ${roomBody(rs, t)}
        <div class="room-f">${roomFoot(rs)}</div>
      </div>`;
  }).join("");
}
// the same rooms as rows, for the side-by-side comparison
function renderRoomRowsHTML(snap, t) {
  return META.rooms.map((rm, idx) => {
    const rs = snap.r[idx];
    return `
      <div class="room">
        <div><div class="room-n">${rm.name}</div><div class="room-m">${rm.diff_he}, ${num(rm.cap)} משתתפים</div></div>
        <div class="room-body">${roomBody(rs, t) || '<div class="note muted">אין משחק כעת</div>'}</div>
        <span class="chip ${rs[0]}">${roomStatus(rs[0])}</span>
        <div class="room-f">${roomFoot(rs)}</div>
      </div>`;
  }).join("");
}

function renderOpsHTML(snap) {
  return snap.o.map(op => {
    const [oid, shift, onShift, leaving, task, tgt, groups, hq] = op;
    const shHe = shift === "morning" ? "בוקר" : "ערב";
    const st = !onShift ? "לא במשמרת" : (leaving ? "מסיים ויוצא" : taskLabel(task));
    const cls = !onShift ? "off" : (task && task !== "idle" ? "busy" : "");
    const target = onShift && tgt ? `<span class="tgt">${String(tgt).replace("#", "")}</span>` : "";
    const load = onShift ? `${num(groups.length)} קבוצות${hq > 0 ? `, <span class="wait">${num(hq)} רמז בתור</span>` : ""}` : "";
    return `
      <div class="${onShift ? "" : "off"}">
        <div class="who"><b>מפעיל ${oid}</b><span>${shHe}</span></div>
        <div><span class="chip ${cls}">${st}</span>${target}</div>
        <span class="load">${load}</span>
      </div>`;
  }).join("");
}

function renderQueuesHTML(snap) {
  const rows = [
    ["ממתינות לתדרוך", snap.q[0].length, snap.q[0].join(", ")],
    ["תודרכו וממתינות לחדר", snap.q[1].length, snap.q[1].join(", ")],
    ["חדרים להכנה", snap.q[2].length, snap.q[2].map(r => META.rooms[r].name).join(", ")],
    ["בקשות רמז", snap.q[3], snap.o.filter(o => o[7] > 0).map(o => `מפעיל ${o[0]}: ${o[7]}`).join(", ")],
  ];
  return rows.map(([lbl, n, ids], i) => `
    <div>
      <div style="min-width:0;"><div class="q-l">${lbl}</div>${ids ? `<div class="${i < 2 ? "q-ids" : "room-m"}">${ids}</div>` : ""}</div>
      <span class="q-n num ${n ? "" : "zero"}">${n}</span>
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
    <div><div class="kpi-l">משחקים שהסתיימו</div>
      <div class="kpi-v">${num(gDone)}<small>${playingNow} במשחק</small></div>
      <div class="kpi-s">${num(winPct + "%")} הצליחו</div></div>
    <div><div class="kpi-l">עיכוב ממוצע בתחילת משחק</div>
      <div class="kpi-v">${num(avgDelay.toFixed(1))}<small>דק'</small></div>
      <div class="kpi-s">${deltaText(avgDelay - ok[4], true, " דק'", vs, 1)}</div></div>
    <div><div class="kpi-l">ניצולת מפעילים</div>
      <div class="kpi-v">${num(utilTot.toFixed(0) + "%")}</div>
      <div class="split" title="תדרוך ${ub.toFixed(1)}%, רמזים ${uh.toFixed(1)}%, הכנה ${up.toFixed(1)}%">
        <div style="width:${ub}%;background:var(--act-brief)"></div><div style="width:${uh}%;background:var(--act-hint)"></div><div style="width:${up}%;background:var(--act-prep)"></div>
      </div></div>
    <div><div class="kpi-l">המתנה ממוצעת לרמז</div>
      <div class="kpi-v">${num((avgHw * 60).toFixed(0))}<small>שנ'</small></div>
      <div class="kpi-s">${deltaText((avgHw - ok[5]) * 60, true, " שנ'", vs, 0)}</div></div>
    <div><div class="kpi-l">קטיעות הכנה</div>
      <div class="kpi-v">${num(prepInt)}</div>
      <div class="kpi-s">${deltaText(prepInt - ok[9], true, "", vs, 0)}</div></div>
    <div><div class="kpi-l">בתורים כעת</div>
      <div class="kpi-v">${num(qTot)}</div>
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
    out += `<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" stroke="${COL.rule}"/>`;
    out += `<text class="m" x="${x}" y="${H - 6}" font-size="11" fill="${COL.muted}" text-anchor="middle">${fmtClock(t)}</text>`;
  }
  return out;
}
// the playhead is the one amber line: where the day is now
function playheadSVG(x, y1, y2) {
  return `<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" stroke="${COL.accent}" stroke-width="1.5"/>`
       + `<path d="M${x - 5},${y1 - 7} h10 l-5,6 z" fill="${COL.accent}"/>`;
}
function barColor(kind) { return kind === "win" ? COL.win : (kind === "lose" ? COL.lose : COL.prep); }
function closeLine(x, y1, y2, withLabel) {
  let out = `<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" stroke="${COL.rule2}" stroke-dasharray="3,3"/>`;
  if (withLabel) out += `<text x="${x - 4}" y="${y1 - 4}" font-size="11" fill="${COL.muted}" text-anchor="end">סגירה</text>`;
  return out;
}

function renderMainGanttSVG(dObj) {
  const svg = document.getElementById("ganttSvg");
  const W = 1100, H = 560, L = 140, R = 16, PW = W - L - R;
  const minT = Math.min(-20, dObj.min_t), maxT = Math.max(META.close + 20, dObj.max_t);
  const xOf = (t) => L + ((t - minT) / (maxT - minT)) * PW;
  const lbl = (x, y, s) => `<text x="${x}" y="${y}" font-size="12" fill="${COL.muted}" text-anchor="end">${s}</text>`;
  const head = (y, s) => `<text x="${L - 8}" y="${y}" font-size="12" font-weight="500" fill="${COL.ink}" text-anchor="end">${s}</text>`;

  let out = axisSVG(xOf, maxT, 18, H - 22, H);
  out += closeLine(xOf(META.close), 18, H - 22, true);

  // rooms
  out += head(16, "חדרים");
  META.rooms.forEach((rm, i) => {
    const y = 28 + i * 29;
    out += lbl(L - 8, y + 14, rm.name);
    out += `<rect x="${L}" y="${y}" width="${PW}" height="20" fill="${COL.track}" rx="3"/>`;
  });
  dObj.room_bars.forEach(([rIdx, kind, s, e, label, gid, dly]) => {
    const x = xOf(s), w = Math.max(1.5, xOf(e) - x), y = 28 + rIdx * 29;
    const tip = kind === "prep"
      ? `${META.rooms[rIdx].name}: הכנה\n${fmtClock(s)}–${fmtClock(e)}, ${(e - s).toFixed(0)} דק'`
      : `${META.rooms[rIdx].name}: קבוצה ${gid} ${kind === "win" ? "הצליחה" : "לא הצליחה"}\n${fmtClock(s)}–${fmtClock(e)}, עיכוב ${dly} דק'`;
    out += `<rect x="${x}" y="${y + 2}" width="${w}" height="16" rx="2" fill="${barColor(kind)}" data-tip="${attr(tip)}"/>`;
    if (w > 30 && label) out += `<text class="m" x="${x + w / 2}" y="${y + 13.5}" font-size="10" fill="${COL.onBar}" text-anchor="middle" pointer-events="none">${label.replace("g", "")}</text>`;
  });

  // operators
  out += head(200, "מפעילים");
  const rowOf = {};
  dObj.shifts.forEach(([oid, sh, ss, se], row) => {
    rowOf[oid] = row;
    const y = 208 + row * 26;
    out += lbl(L - 8, y + 13, `מפעיל ${oid}, ${sh === "morning" ? "בוקר" : "ערב"}`);
    out += `<rect x="${xOf(ss)}" y="${y}" width="${Math.max(2, xOf(se) - xOf(ss))}" height="18" rx="3" fill="${COL.track}"/>`;
  });
  const x17 = xOf(420);
  out += `<line x1="${x17}" y1="204" x2="${x17}" y2="${208 + dObj.shifts.length * 26}" stroke="${COL.rule2}" stroke-dasharray="3,3"/>`;
  dObj.op_tasks.forEach(([oid, sh, task, s, e, tgt]) => {
    const row = rowOf[oid];
    if (row === undefined) return;
    const y = 210 + row * 26, x = xOf(s), w = Math.max(1.5, xOf(e) - x);
    const col = task === "briefing" ? COL.brief : (task === "hint" ? COL.hint : COL.prep);
    const tip = `מפעיל ${oid}: ${taskLabel(task)} ${tgt}\n${fmtClock(s)}–${fmtClock(e)}, ${(e - s).toFixed(1)} דק'`;
    out += `<rect x="${x}" y="${y}" width="${w}" height="14" rx="2" fill="${col}" data-tip="${attr(tip)}"/>`;
  });

  // queues: four small rows on one shared scale
  out += head(396, "תורים");
  const snaps = dObj.snaps;
  let maxQ = 1;
  snaps.forEach(sn => { maxQ = Math.max(maxQ, sn.q[0].length, sn.q[1].length, sn.q[2].length, sn.q[3]); });
  const rowsQ = [
    ["ממתינות לתדרוך", s => s.q[0].length],
    ["ממתינות לחדר", s => s.q[1].length],
    ["חדרים להכנה", s => s.q[2].length],
    ["בקשות רמז", s => s.q[3]],
  ];
  const qTop = 404, qH = 26, qGap = 6;
  rowsQ.forEach(([name, get], i) => {
    const top = qTop + i * (qH + qGap);
    const base = top + qH;
    const yQ = (v) => base - (v / maxQ) * (qH - 2);
    out += lbl(L - 8, top + 17, name);
    out += `<rect x="${L}" y="${top}" width="${PW}" height="${qH}" fill="${COL.track}" rx="3"/>`;
    let pts = `${xOf(snaps[0].t).toFixed(1)},${base} `;
    for (let j = 0; j < snaps.length; j++) {
      const y1 = yQ(get(snaps[j])).toFixed(1);
      pts += `${xOf(snaps[j].t).toFixed(1)},${y1} `;
      if (j + 1 < snaps.length) pts += `${xOf(snaps[j + 1].t).toFixed(1)},${y1} `;
    }
    pts += `${xOf(snaps[snaps.length - 1].t).toFixed(1)},${base}`;
    out += `<polygon points="${pts}" fill="${COL.coolSoft}" stroke="${COL.cool}" stroke-width="1" stroke-linejoin="round"/>`;
  });
  out += `<text class="m" x="${W - R}" y="${qTop - 8}" font-size="11" fill="${COL.ink2}" text-anchor="end">${maxQ}</text>`;
  out += `<text x="${W - R - 16}" y="${qTop - 8}" font-size="11" fill="${COL.muted}" text-anchor="end">גובה שורה מלא</text>`;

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
  const events = dObj.events.filter(ev => ev[0] <= state.t + 1e-6).slice(-60).reverse();
  document.getElementById("eventFeed").innerHTML = events.map(([t, kind, txt]) => `
    <div><time class="num">${fmtClock(t)}</time><span>${txt}</span></div>`
  ).join("") || '<div class="empty">עוד לא התרחשו אירועים. הפעילו את היום או גררו את ציר הזמן.</div>';
}

// ---------- compare ----------
function renderCompareView() {
  const bObj = DATA.days.base[state.day], sObj = DATA.days.smart[state.day];
  const { snap: bs, k: bk } = interpKpis(bObj, state.t);
  const { snap: ss, k: sk } = interpKpis(sObj, state.t);
  const pair = (label, b, s, diff, lowerBetter, unit, d) => `
    <div><div class="kpi-l">${label}</div>
      <div class="kpi-v">${num(s)}<small>${unit}</small></div>
      <div class="kpi-s">${deltaText(diff, lowerBetter, "", "בסיס", d)} (${num(b)})</div></div>`;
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

  const side = (snap) => `<div class="panels rooms-rows">${renderRoomRowsHTML(snap, state.t)}</div>
    <div class="card" style="margin:0"><div class="h2"><h2>מפעילים</h2></div><div class="list ops">${renderOpsHTML(snap)}</div></div>`;
  document.getElementById("cmpBaseBody").innerHTML = side(bs);
  document.getElementById("cmpSmartBody").innerHTML = side(ss);

  const svg = document.getElementById("cmpSvg");
  const W = 1100, H = 360, L = 140, R = 16, PW = W - L - R;
  const minT = Math.min(-20, bObj.min_t, sObj.min_t), maxT = Math.max(META.close + 20, bObj.max_t, sObj.max_t);
  const xOf = (t) => L + ((t - minT) / (maxT - minT)) * PW;
  let out = axisSVG(xOf, maxT, 14, H - 22, H);
  const half = (obj, yOff, title, sw) => {
    out += `<rect x="${L - 76}" y="${yOff - 9}" width="12" height="8" rx="2" fill="${sw}"/>`;
    out += `<text x="${L - 8}" y="${yOff}" font-size="12" font-weight="500" fill="${COL.ink}" text-anchor="end">${title}</text>`;
    META.rooms.forEach((rm, i) => {
      const y = yOff + 8 + i * 26;
      out += `<text x="${L - 8}" y="${y + 13}" font-size="12" fill="${COL.muted}" text-anchor="end">${rm.name}</text>`;
      out += `<rect x="${L}" y="${y}" width="${PW}" height="18" fill="${COL.track}" rx="3"/>`;
    });
    obj.room_bars.forEach(([rIdx, kind, s, e]) => {
      const y = yOff + 8 + rIdx * 26, x = xOf(s), w = Math.max(1.5, xOf(e) - x);
      out += `<rect x="${x}" y="${y + 2}" width="${w}" height="14" rx="2" fill="${barColor(kind)}"/>`;
    });
  };
  half(bObj, 16, "בסיס", COL.polBase);
  half(sObj, 186, "חלופית", COL.polAlt);
  out += closeLine(xOf(META.close), 14, H - 22, false);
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
        <td>${r.label} <span class="u">(${r.unit})</span></td>
        <td class="n">${pm(r.base, r.base_ci)}</td>
        <td class="n">${pm(r.smart, r.smart_ci)}</td>
        <td class="n d">${num(`${signed(r.diff, 2)} ± ${f2(r.diff_ci)}`)}</td>
        <td>${r.sig ? '<span class="chip playing">מובהק</span>' : '<span class="u">לא מובהק</span>'}</td>
      </tr>`).join("")}</tbody>`;

  const specs = [
    ["delay_slot", "עיכוב ממוצע לפי מועד", "דק'", "wide"],
    ["util", "ניצולת מפעילים לפי משימה", "%", ""],
    ["delay_day", "עיכוב ממוצע לפי יום", "דק'", ""],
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
      g += `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}" stroke="${COL.rule}"/>`;
      g += `<text class="m" x="${L - 6}" y="${y + 3.5}" font-size="10" fill="${COL.muted}" text-anchor="end">${+v.toFixed(2)}</text>`;
    }
    items.forEach((it, i) => {
      const cx = L + grpW * (n - 1 - i + 0.5);   // right-to-left category order
      const bar = (val, ci, x0, col) => {
        const y = yOf(val);
        g += `<rect x="${x0}" y="${y}" width="${bw}" height="${Math.max(0, T + PH - y)}" fill="${col}" rx="2"/>`;
        g += `<line x1="${x0 + bw / 2}" y1="${yOf(val + ci)}" x2="${x0 + bw / 2}" y2="${yOf(Math.max(0, val - ci))}" stroke="${COL.ink2}" stroke-width="1"/>`;
      };
      bar(it.base, it.base_ci, cx + 1, COL.polBase);
      bar(it.smart, it.smart_ci, cx - bw - 1, COL.polAlt);
      g += `<text x="${cx}" y="${H - 12}" font-size="12" fill="${COL.muted}" text-anchor="middle">${it.label}</text>`;
    });
    return `
      <section class="${cls}">
        <div class="h2"><h2>${title} <span class="u" style="font-weight:400">(${unit})</span></h2>
          <div class="legend"><span><i class="sw" style="background:var(--pol-base)"></i>בסיס</span><span><i class="sw" style="background:var(--pol-alt)"></i>חלופית</span></div></div>
        <svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${title}">${g}</svg>
      </section>`;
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
