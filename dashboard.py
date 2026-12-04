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
<title>עניין של זמן — לוח מחוונים אינטראקטיבי לסימולציה</title>
<style>
  :root {
    --bg: #f1f5f9;
    --card: #ffffff;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --blue: #2563eb;
    --blue-bg: #eff6ff;
    --green: #16a34a;
    --green-bg: #f0fdf4;
    --amber: #d97706;
    --amber-bg: #fffbeb;
    --purple: #7c3aed;
    --purple-bg: #f5f3ff;
    --red: #dc2626;
    --red-bg: #fef2f2;
    --slate-bg: #f8fafc;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: "Segoe UI", "Arial", "David", system-ui, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.4;
    font-variant-numeric: tabular-nums;
  }
  .wrap { max-width: 1500px; margin: 0 auto; padding: 14px 18px 36px; }
  header.top {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 18px;
    box-shadow: 0 1px 3px rgba(15,23,42,.06);
    margin-bottom: 12px;
  }
  .top-row {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  }
  .title-block h1 { margin: 0; font-size: 20px; font-weight: 700; color: var(--text); }
  .title-block p { margin: 2px 0 0; font-size: 13px; color: var(--muted); }
  .tabs, .days-bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .btn {
    border: 1px solid var(--border);
    background: var(--slate-bg);
    color: var(--text);
    padding: 6px 12px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: all .12s;
  }
  .btn:hover { background: #e2e8f0; }
  .btn.active { background: var(--blue); color: #fff; border-color: var(--blue); }
  .btn.active-smart { background: #ea580c; color: #fff; border-color: #ea580c; }
  .btn.play { background: var(--green); color: #fff; border-color: var(--green); min-width: 82px; }
  .btn.play.paused { background: var(--amber); border-color: var(--amber); }
  .controls {
    position: sticky; top: 8px; z-index: 30;
    background: rgba(255,255,255,.96);
    backdrop-filter: blur(6px);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 10px 14px;
    margin-bottom: 12px;
    box-shadow: 0 4px 12px rgba(15,23,42,.08);
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  }
  .clock-box {
    display: flex; align-items: center; gap: 8px;
    background: #0f172a; color: #fff; padding: 6px 14px; border-radius: 10px;
    font-size: 21px; font-weight: 700; letter-spacing: .5px;
  }
  .phase-pill {
    font-size: 12px; font-weight: 600; padding: 4px 10px; border-radius: 999px;
    background: var(--blue-bg); color: var(--blue); border: 1px solid #bfdbfe;
  }
  .phase-pill.overtime { background: var(--red-bg); color: var(--red); border-color: #fecaca; }
  .phase-pill.overlap { background: var(--purple-bg); color: var(--purple); border-color: #ddd6fe; }
  .scrubber-wrap { flex: 1 1 260px; display: flex; align-items: center; gap: 8px; min-width: 220px; }
  input[type=range] { width: 100%; accent-color: var(--blue); cursor: pointer; height: 6px; }
  .kpi-grid {
    display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px;
  }
  @media (max-width: 1180px) { .kpi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
  @media (max-width: 680px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .kpi {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 10px 12px; box-shadow: 0 1px 2px rgba(15,23,42,.04);
  }
  .kpi-lbl { font-size: 12px; color: var(--muted); font-weight: 600; margin-bottom: 3px; }
  .kpi-val { font-size: 22px; font-weight: 700; color: var(--text); }
  .kpi-sub { font-size: 11px; color: var(--muted); margin-top: 3px; display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .delta { font-size: 11px; font-weight: 700; padding: 1px 6px; border-radius: 6px; }
  .delta.good { background: var(--green-bg); color: var(--green); }
  .delta.warn { background: var(--red-bg); color: var(--red); }
  .delta.neutral { background: var(--slate-bg); color: var(--muted); }
  .split-bar { height: 7px; border-radius: 999px; background: #e2e8f0; overflow: hidden; display: flex; margin-top: 6px; }
  .section-title { font-size: 15px; font-weight: 700; margin: 12px 0 8px; display: flex; justify-content: space-between; align-items: center; }
  .rooms-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
  @media (max-width: 1180px) { .rooms-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
  @media (max-width: 720px) { .rooms-grid { grid-template-columns: repeat(1, minmax(0, 1fr)); } }
  .room-card {
    background: var(--card); border: 2px solid var(--border); border-radius: 12px; padding: 11px;
    display: flex; flex-direction: column; gap: 7px; min-height: 165px; position: relative;
    transition: border-color .15s;
  }
  .room-card.st-ready { border-color: #86efac; }
  .room-card.st-playing { border-color: #60a5fa; background: #fafcff; }
  .room-card.st-prepping { border-color: #c4b5fd; background: #fcfaff; }
  .room-card.st-needs_prep { border-color: #fcd34d; background: #fffdf5; }
  .rc-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; }
  .rc-name { font-weight: 700; font-size: 14px; }
  .rc-meta { font-size: 11px; color: var(--muted); }
  .badge { font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
  .b-ready { background: var(--green-bg); color: var(--green); }
  .b-play { background: var(--blue-bg); color: var(--blue); }
  .b-prep { background: var(--purple-bg); color: var(--purple); }
  .b-wait { background: var(--amber-bg); color: var(--amber); }
  .b-hint { background: var(--red-bg); color: var(--red); border: 1px solid #fca5a5; }
  .pbar { height: 8px; border-radius: 999px; background: #e2e8f0; overflow: hidden; }
  .pbar > div { height: 100%; border-radius: 999px; transition: width .08s linear; }
  .stages { display: flex; gap: 4px; }
  .stage-dot { flex: 1; font-size: 10px; text-align: center; padding: 2px 0; border-radius: 5px; background: #e2e8f0; color: #475569; font-weight: 700; }
  .stage-dot.done { background: #bbf7d0; color: #166534; }
  .stage-dot.cur { background: #2563eb; color: #fff; }
  .two-col { display: grid; grid-template-columns: 1.5fr 1fr; gap: 12px; margin-bottom: 12px; }
  @media (max-width: 980px) { .two-col { grid-template-columns: 1fr; } }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }
  .ops-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
  @media (max-width: 720px) { .ops-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .op-card { border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px; background: var(--slate-bg); font-size: 12px; }
  .op-card.off { opacity: .48; }
  .op-head { display: flex; justify-content: space-between; align-items: center; font-weight: 700; margin-bottom: 4px; }
  .q-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .q-box { background: var(--slate-bg); border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px; min-height: 76px; }
  .q-title { font-size: 12px; font-weight: 700; color: var(--muted); display: flex; justify-content: space-between; margin-bottom: 5px; }
  .chips { display: flex; flex-wrap: wrap; gap: 4px; }
  .chip { font-size: 11px; padding: 2px 7px; border-radius: 6px; background: #fff; border: 1px solid #cbd5e1; font-weight: 600; }
  .chip.hint { background: var(--red-bg); border-color: #fca5a5; color: var(--red); }
  .chip.prep { background: var(--purple-bg); border-color: #ddd6fe; color: var(--purple); }
  .chip.brief { background: var(--green-bg); border-color: #bbf7d0; color: var(--green); }
  .timeline-panel svg, #summaryCharts svg { width: 100%; height: auto; display: block; cursor: crosshair; user-select: none; direction: ltr; }
  #summaryCharts svg { cursor: default; }
  .tooltip {
    position: fixed; pointer-events: none; z-index: 60;
    background: #0f172a; color: #fff; padding: 6px 10px; border-radius: 8px;
    font-size: 12px; box-shadow: 0 6px 18px rgba(0,0,0,.22); display: none;
  }
  .feed { max-height: 220px; overflow-y: auto; display: flex; flex-direction: column; gap: 5px; font-size: 12px; }
  .feed-item { display: flex; gap: 8px; align-items: center; padding: 4px 8px; border-radius: 7px; background: var(--slate-bg); border-right: 3px solid var(--border); }
  .feed-item.k-win { border-right-color: var(--blue); }
  .feed-item.k-lose { border-right-color: var(--amber); }
  .feed-item.k-interrupt { border-right-color: var(--red); }
  .feed-item.k-shift { border-right-color: var(--purple); }
  .feed-item.k-start { border-right-color: var(--green); }
  .cmp-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  @media (max-width: 980px) { .cmp-grid { grid-template-columns: 1fr; } }
  table.stat-tbl { width: 100%; border-collapse: collapse; font-size: 13px; }
  table.stat-tbl th, table.stat-tbl td { border-bottom: 1px solid var(--border); padding: 7px 10px; text-align: right; }
  table.stat-tbl th { background: var(--slate-bg); font-weight: 700; color: var(--muted); }
  .chart-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 12px; }
  @media (max-width: 980px) { .chart-grid { grid-template-columns: 1fr; } }
  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="top-row">
      <div class="title-block">
        <h1>מתחם חדרי הבריחה "עניין של זמן" — לוח מחוונים אינטראקטיבי</h1>
        <p id="subtitle"></p>
      </div>
      <div class="tabs" id="viewTabs">
        <button class="btn" data-view="smart">תצוגה חיה: מדיניות חכמה (Smart)</button>
        <button class="btn" data-view="base">תצוגה חיה: מדיניות בסיס (Base)</button>
        <button class="btn" data-view="compare">השוואה חיה ראש-בראש (Base מול Smart)</button>
        <button class="btn" data-view="summary" id="tabSummary">סיכום 50 שבועות + CI 95%</button>
      </div>
    </div>
    <div class="top-row" style="margin-top:10px; border-top:1px solid var(--border); padding-top:10px;">
      <div class="days-bar" id="dayBar">
        <span style="font-size:12px;color:var(--muted);font-weight:700;">יום בשבוע:</span>
      </div>
      <div style="font-size:12px;color:var(--muted);display:flex;gap:12px;flex-wrap:wrap;align-items:center;">
        <span>מקרא:</span>
        <span><b style="color:#2563eb;">■</b> משחק הצליח</span>
        <span><b style="color:#d97706;">■</b> תם הזמן (60 דק')</span>
        <span><b style="color:#7c3aed;">■</b> הכנת חדר</span>
        <span><b style="color:#16a34a;">■</b> תדרוך</span>
        <span><b style="color:#dc2626;">■</b> מתן רמז</span>
      </div>
    </div>
  </header>

  <div class="controls" id="playbackBar">
    <button class="btn play" id="btnPlay">▶ הפעל</button>
    <button class="btn" id="btnPrev" title="אירוע קודם (חץ שמאל)">⏮</button>
    <button class="btn" id="btnNext" title="אירוע הבא (חץ ימין)">⏭</button>
    <div class="clock-box">
      <span id="clockTxt">10:00</span>
    </div>
    <span class="phase-pill" id="phasePill">בוקר</span>
    <div class="scrubber-wrap">
      <input type="range" id="scrubber" min="0" max="750" step="0.5" value="0">
    </div>
    <div style="display:flex;gap:4px;align-items:center;">
      <span style="font-size:11px;color:var(--muted);font-weight:700;">מהירות:</span>
      <button class="btn spd" data-spd="2">2×</button>
      <button class="btn spd active" data-spd="10">10×</button>
      <button class="btn spd" data-spd="30">30×</button>
      <button class="btn spd" data-spd="60">60×</button>
    </div>
    <div style="display:flex;gap:4px;align-items:center;">
      <span style="font-size:11px;color:var(--muted);font-weight:700;">קפיצה:</span>
      <button class="btn jmp" data-t="0">10:00</button>
      <button class="btn jmp" data-t="300">15:00</button>
      <button class="btn jmp" data-t="420">17:00</button>
      <button class="btn jmp" data-t="750">22:30</button>
    </div>
  </div>

  <!-- DETAILED LIVE VIEW (Base OR Smart) -->
  <div id="liveView">
    <div class="kpi-grid" id="kpiGrid"></div>
    <div class="section-title">
      <span>תוכנית קומה חיה — 5 חדרי הבריחה</span>
      <span style="font-size:12px;color:var(--muted);font-weight:400;" id="roomHintCount"></span>
    </div>
    <div class="rooms-grid" id="roomsGrid"></div>

    <div class="two-col">
      <div class="panel">
        <div class="section-title" style="margin-top:0;">צוות מפעילים (משמרות ותורים אישיים)</div>
        <div class="ops-grid" id="opsGrid"></div>
      </div>
      <div class="panel">
        <div class="section-title" style="margin-top:0;">תורי המתנה בזמן אמת</div>
        <div class="q-list" id="queuesBox"></div>
      </div>
    </div>

    <div class="two-col">
      <div class="panel timeline-panel">
        <div class="section-title" style="margin-top:0;">
          <span>ציר זמן אינטראקטיבי (גאנט חדרים, מפעילים ותורים — לחץ/גרור לסריקה)</span>
        </div>
        <svg id="ganttSvg" viewBox="0 0 1100 540"></svg>
      </div>
      <div class="panel">
        <div class="section-title" style="margin-top:0;">יומן אירועים חי (עד השעה הנוכחית)</div>
        <div class="feed" id="eventFeed"></div>
      </div>
    </div>
  </div>

  <!-- HEAD-TO-HEAD SYNCHRONIZED COMPARISON VIEW -->
  <div id="compareView" class="hidden">
    <div class="panel" style="margin-bottom:12px;">
      <div class="section-title" style="margin-top:0;">מדדים חיים מסונכרנים — Base מול Smart באותה דקה בדיוק (CRN זהים)</div>
      <div class="kpi-grid" id="cmpKpiGrid" style="margin-bottom:0;"></div>
    </div>
    <div class="cmp-grid">
      <div class="panel">
        <div class="section-title" style="margin-top:0;color:#2563eb;">מדיניות בסיס (BasePolicy)</div>
        <div id="cmpBaseBody"></div>
      </div>
      <div class="panel">
        <div class="section-title" style="margin-top:0;color:#ea580c;">מדיניות חכמה (SmartPolicy)</div>
        <div id="cmpSmartBody"></div>
      </div>
    </div>
    <div class="panel timeline-panel" style="margin-top:12px;">
      <div class="section-title" style="margin-top:0;">השוואת גאנט חדרים מסונכרנת (לחץ על הציר לקפיצה לשעה)</div>
      <svg id="cmpSvg" viewBox="0 0 1100 360"></svg>
    </div>
  </div>

  <!-- 50-WEEK SUMMARY VIEW -->
  <div id="summaryView" class="hidden">
    <div class="panel" style="margin-bottom:12px;">
      <div class="section-title" style="margin-top:0;" id="sumHeader">השוואה מזווגת על פני 50 שבועות (CRN, רווח סמך 95% Student-t)</div>
      <div style="overflow-x:auto;">
        <table class="stat-tbl" id="pairedTbl"></table>
      </div>
    </div>
    <div class="chart-grid" id="summaryCharts"></div>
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
  speed: 10, // sim minutes per second
  lastTs: null,
};

function fmtClock(m) {
  const total = Math.round(m);
  const absMin = 600 + total;
  const hh = Math.floor(absMin / 60);
  const mm = ((absMin % 60) + 60) % 60;
  return String(hh).padStart(2, "0") + ":" + String(mm).padStart(2, "0");
}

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
  const dt = Math.max(0, t - snap.t);
  // Adjust live utilization & overtime smoothly between event snapshots
  let completedShift = 0, completedBusy = [0, 0, 0];
  // Compute completed from rich_op_tasks + shifts if at end, otherwise use snap.k cleanly
  // snap.k holds exact live KPIs at snap.t; for overtime show live clock past 22:30
  const k = snap.k.slice();
  k[10] = Math.max(0, t - META.close);
  return { snap, k };
}

function taskLabel(t) {
  if (t === "briefing") return "מתדרך";
  if (t === "hint") return "נותן רמז";
  if (t === "prep") return "מכין חדר";
  return "פנוי";
}

function roomStatusBadge(st) {
  if (st === "ready") return ['מוכן', 'b-ready', 'st-ready'];
  if (st === "playing") return ['במשחק', 'b-play', 'st-playing'];
  if (st === "prepping") return ['בהכנה', 'b-prep', 'st-prepping'];
  return ['ממתין להכנה', 'b-wait', 'st-needs_prep'];
}

function initUI() {
  document.getElementById("subtitle").textContent =
    `שבוע מדגם #${META.week} (Seed ${META.seed}) · שעות פעילות 10:00–22:30 · ${DATA.summary ? DATA.summary.weeks + ' שבועות סיכום סטטיסטי' : 'מצב תצוגת יום מהירה'}`;

  if (!DATA.summary) {
    document.getElementById("tabSummary").classList.add("hidden");
  }

  const dayBar = document.getElementById("dayBar");
  META.days.forEach((dname, i) => {
    const b = document.createElement("button");
    b.className = "btn" + (i === state.day ? " active" : "");
    b.textContent = dname;
    b.onclick = () => { state.day = i; resetTimeForDay(); render(); };
    dayBar.appendChild(b);
  });

  document.querySelectorAll("#viewTabs .btn").forEach(b => {
    b.onclick = () => {
      state.view = b.dataset.view;
      if (state.view === "summary") state.playing = false;
      render();
    };
  });

  const btnPlay = document.getElementById("btnPlay");
  btnPlay.onclick = togglePlay;
  document.getElementById("btnPrev").onclick = () => stepSnap(-1);
  document.getElementById("btnNext").onclick = () => stepSnap(1);

  document.querySelectorAll(".spd").forEach(b => {
    b.onclick = () => {
      state.speed = Number(b.dataset.spd);
      document.querySelectorAll(".spd").forEach(x => x.classList.toggle("active", x === b));
    };
  });

  document.querySelectorAll(".jmp").forEach(b => {
    b.onclick = () => {
      state.playing = false;
      const target = Number(b.dataset.t);
      const bounds = getDayBounds();
      state.t = Math.max(bounds.min_t, Math.min(bounds.max_t, target));
      render();
    };
  });

  const scr = document.getElementById("scrubber");
  scr.oninput = () => {
    state.playing = false;
    state.t = Number(scr.value);
    render();
  };

  window.addEventListener("keydown", (e) => {
    if (state.view === "summary") return;
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    else if (e.code === "ArrowRight") stepSnap(-1);
    else if (e.code === "ArrowLeft") stepSnap(1);
  });

  resetTimeForDay();
  if (DATA.summary) renderSummary();
  render();
  requestAnimationFrame(tick);
}

function getDayBounds() {
  const b = DATA.days.base[state.day];
  const s = DATA.days.smart[state.day];
  return {
    min_t: Math.min(b.min_t, s.min_t),
    max_t: Math.max(b.max_t, s.max_t),
  };
}

function resetTimeForDay() {
  const b = getDayBounds();
  state.t = 0; // start at 10:00 (or scrubber goes down to min_t for pre-10:00 arrivals)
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
  const snaps = DATA.days[pol][state.day].snaps;
  const { idx } = getSnapAt(DATA.days[pol][state.day], state.t);
  const ni = Math.max(0, Math.min(snaps.length - 1, idx + dir));
  state.t = snaps[ni].t;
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

function renderPlaybackHeader() {
  const btnPlay = document.getElementById("btnPlay");
  btnPlay.textContent = state.playing ? "⏸ השהה" : "▶ הפעל";
  btnPlay.classList.toggle("paused", state.playing);

  document.getElementById("clockTxt").textContent = fmtClock(state.t);
  document.getElementById("scrubber").value = state.t;

  const pp = document.getElementById("phasePill");
  pp.className = "phase-pill";
  if (state.t < 0) pp.textContent = "טרום פתיחה (הגעה מוקדמת)";
  else if (state.t < 300) pp.textContent = "משמרת בוקר (10:00–15:00)";
  else if (state.t < 420) { pp.textContent = "חפיפת משמרות (15:00–17:00)"; pp.classList.add("overlap"); }
  else if (state.t <= META.close) pp.textContent = "משמרת ערב (17:00–22:30)";
  else { pp.textContent = `שעות נוספות (+${(state.t - META.close).toFixed(0)} דק')`; pp.classList.add("overtime"); }
}

function render() {
  document.querySelectorAll("#viewTabs .btn").forEach(b => {
    const active = b.dataset.view === state.view;
    b.classList.toggle("active", active && b.dataset.view !== "smart");
    b.classList.toggle("active-smart", active && b.dataset.view === "smart");
  });
  document.querySelectorAll("#dayBar .btn").forEach((b, i) => b.classList.toggle("active", i === state.day));

  const isSum = state.view === "summary";
  document.getElementById("playbackBar").classList.toggle("hidden", isSum);
  document.getElementById("liveView").classList.toggle("hidden", isSum || state.view === "compare");
  document.getElementById("compareView").classList.toggle("hidden", state.view !== "compare");
  document.getElementById("summaryView").classList.toggle("hidden", !isSum);

  renderDynamic();
}

function deltaChip(diff, lowerIsBetter = true, unit = "") {
  if (Math.abs(diff) < 0.01) return `<span class="delta neutral">0${unit}</span>`;
  const good = lowerIsBetter ? (diff < 0) : (diff > 0);
  const sign = diff > 0 ? "+" : "";
  return `<span class="delta ${good ? "good" : "warn"}">${sign}${diff.toFixed(2)}${unit}</span>`;
}

function renderRoomCardsHTML(snap, t) {
  return META.rooms.map((rm, idx) => {
    const rs = snap.r[idx];
    const [status, gid, stage, inHint, pendHint, gStart, gSlot, gSize, gSkill, gIndep, gOp, pOp, pRem, pStart, wGid, nGid, nSlot, pLeft] = rs;
    const [stHe, bCls, cCls] = roomStatusBadge(status);

    let body = "";
    if (status === "playing") {
      const elapsed = Math.max(0, t - gStart);
      const pct = Math.min(100, (elapsed / 60.0) * 100);
      const hintBadge = inHint
        ? `<span class="badge b-hint">מפעיל #${gOp} נותן רמז עכשיו!</span>`
        : (pendHint ? `<span class="badge b-wait">ממתינה לרמז (מפעיל #${gOp})</span>` : `<span class="rc-meta">מפעיל אחראי: #${gOp}</span>`);
      const stageDots = [1, 2, 3].map(s =>
        `<div class="stage-dot ${s < stage ? "done" : (s === stage ? "cur" : "")}">שלב ${s}</div>`
      ).join("");
      body = `
        <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;">
          <b>קבוצה #${gid} (${gSize} משתתפים)</b>
          <span>${elapsed.toFixed(1)} / 60 דק'</span>
        </div>
        <div class="rc-meta">${META.skills_he[gSkill] || gSkill} · עצמאות ${META.indep_he[gIndep] || gIndep} · סלוט ${fmtClock(gSlot)}</div>
        <div class="stages">${stageDots}</div>
        <div class="pbar"><div style="width:${pct}%;background:${inHint ? '#dc2626' : '#2563eb'};"></div></div>
        <div>${hintBadge}</div>
      `;
    } else if (status === "prepping") {
      const done = Math.max(0, t - pStart);
      const pct = pRem > 0 ? Math.min(100, (done / pRem) * 100) : 100;
      const remNow = Math.max(0, pRem - done);
      body = `
        <div style="font-size:12px;"><b>מפעיל #${pOp} מסדר את החדר</b></div>
        <div class="rc-meta">נותרו ~${remNow.toFixed(1)} דק' (מתוך ${pRem.toFixed(1)})</div>
        <div class="pbar"><div style="width:${pct}%;background:#7c3aed;"></div></div>
      `;
    } else if (status === "needs_prep") {
      body = `
        <div style="font-size:12px;color:#b45309;font-weight:600;">ממתין להכנת חדר (נותרו ${pRem.toFixed(1)} דק')</div>
      `;
    } else {
      body = `<div style="font-size:12px;color:#15803d;font-weight:600;">החדר ערוך ומוכן לקבוצה הבאה</div>`;
    }

    const waitBanner = wGid !== null
      ? `<div class="chip brief" style="margin-top:auto;">בכניסה: קבוצה #${wGid} תודרכה וממתינה לחדר</div>`
      : (nGid !== null ? `<div class="rc-meta" style="margin-top:auto;">הזמנה הבאה: קבוצה #${nGid} (${fmtClock(nSlot)})</div>`
                       : `<div class="rc-meta" style="margin-top:auto;">אין עוד הזמנות להיום</div>`);

    return `
      <div class="room-card ${cCls}">
        <div class="rc-head">
          <div>
            <div class="rc-name">${rm.name}</div>
            <div class="rc-meta">${rm.diff_he} · ${rm.cap} משתתפים</div>
          </div>
          <span class="badge ${bCls}">${stHe}</span>
        </div>
        ${body}
        ${waitBanner}
      </div>
    `;
  }).join("");
}

function renderOpsHTML(snap) {
  return snap.o.map(op => {
    const [oid, shift, onShift, leaving, task, tgt, groups, hq] = op;
    const shHe = shift === "morning" ? "בוקר" : "ערב";
    const statusHe = !onShift ? "לא במשמרת" : (leaving ? `מסיים ויוצא (${taskLabel(task)})` : taskLabel(task));
    const badgeCls = !onShift ? "" : (task === "hint" ? "b-hint" : (task === "prep" ? "b-prep" : (task === "briefing" ? "b-ready" : "b-play")));
    return `
      <div class="op-card ${onShift ? "" : "off"}">
        <div class="op-head">
          <span>מפעיל #${oid} (${shHe})</span>
          <span class="badge ${badgeCls}">${statusHe}</span>
        </div>
        <div style="color:var(--muted);font-size:11px;">
          ${tgt ? `משימה: <b>${tgt}</b> · ` : ""}אחראי על ${groups.length} קב' ${hq > 0 ? `· <b style="color:var(--red);">רמזים בתור: ${hq}</b>` : ""}
        </div>
      </div>
    `;
  }).join("");
}

function renderDynamic() {
  if (state.view === "summary") return;
  renderPlaybackHeader();

  if (state.view === "compare") {
    renderCompareView();
    return;
  }

  const pol = state.view;
  const otherPol = pol === "smart" ? "base" : "smart";
  const dObj = DATA.days[pol][state.day];
  const oObj = DATA.days[otherPol][state.day];
  const { snap, k } = interpKpis(dObj, state.t);
  const { k: ok } = interpKpis(oObj, state.t);
  const [gStart, gDone, wins, playingNow, avgDelay, avgHw, ub, uh, up, prepInt, ot] = k;
  const utilTot = ub + uh + up;
  const winPct = gDone > 0 ? ((100 * wins) / gDone).toFixed(1) : "0.0";
  const qTot = snap.q[0].length + snap.q[1].length + snap.q[2].length + snap.q[3];

  const polHe = pol === "smart" ? "חכמה (Smart)" : "בסיס (Base)";
  const otherHe = otherPol === "smart" ? "Smart" : "Base";

  document.getElementById("kpiGrid").innerHTML = `
    <div class="kpi">
      <div class="kpi-lbl">משחקים היום (${polHe})</div>
      <div class="kpi-val">${gDone} <span style="font-size:13px;color:var(--muted);font-weight:500;">הושלמו (${playingNow} פעילים)</span></div>
      <div class="kpi-sub">אחוז הצלחה מצטבר: <b>${winPct}%</b> (${wins}/${gDone})</div>
    </div>
    <div class="kpi">
      <div class="kpi-lbl">עיכוב ממוצע בהתחלה</div>
      <div class="kpi-val">${avgDelay.toFixed(2)} <span style="font-size:13px;color:var(--muted);">דק'</span></div>
      <div class="kpi-sub">מול ${otherHe}: ${deltaChip(avgDelay - ok[4], true, " דק'")}</div>
    </div>
    <div class="kpi">
      <div class="kpi-lbl">ניצולת מפעילים כוללת</div>
      <div class="kpi-val">${utilTot.toFixed(1)}%</div>
      <div class="split-bar">
        <div style="width:${ub}%;background:#55A868;" title="תדרוך ${ub.toFixed(1)}%"></div>
        <div style="width:${uh}%;background:#C44E52;" title="רמז ${uh.toFixed(1)}%"></div>
        <div style="width:${up}%;background:#8172B2;" title="הכנת חדר ${up.toFixed(1)}%"></div>
      </div>
      <div class="kpi-sub">תדרוך ${ub.toFixed(0)}% · רמז ${uh.toFixed(0)}% · הכנה ${up.toFixed(0)}%</div>
    </div>
    <div class="kpi">
      <div class="kpi-lbl">המתנה ממוצעת לרמז</div>
      <div class="kpi-val">${avgHw.toFixed(2)} <span style="font-size:13px;color:var(--muted);">דק'</span></div>
      <div class="kpi-sub">מול ${otherHe}: ${deltaChip(avgHw - ok[5], true, " דק'")}</div>
    </div>
    <div class="kpi">
      <div class="kpi-lbl">קטיעות הכנת חדר</div>
      <div class="kpi-val">${prepInt}</div>
      <div class="kpi-sub">מול ${otherHe}: ${deltaChip(prepInt - ok[9], true, "")}</div>
    </div>
    <div class="kpi">
      <div class="kpi-lbl">עומס תורים כרגע</div>
      <div class="kpi-val">${qTot}</div>
      <div class="kpi-sub">תדרוך ${snap.q[0].length} · חדר ${snap.q[1].length} · הכנה ${snap.q[2].length} · רמז ${snap.q[3]}</div>
    </div>
  `;

  document.getElementById("roomsGrid").innerHTML = renderRoomCardsHTML(snap, state.t);
  document.getElementById("opsGrid").innerHTML = renderOpsHTML(snap);

  const briefChips = snap.q[0].map(gid => `<span class="chip brief">קבוצה #${gid}</span>`).join("") || '<span class="rc-meta">ריק</span>';
  const waitChips = snap.q[1].map(gid => `<span class="chip">קבוצה #${gid}</span>`).join("") || '<span class="rc-meta">ריק</span>';
  const prepChips = snap.q[2].map(ridx => `<span class="chip prep">${META.rooms[ridx].name}</span>`).join("") || '<span class="rc-meta">ריק</span>';
  const hintChips = snap.o.filter(o => o[7] > 0).map(o => `<span class="chip hint">מפעיל #${o[0]}: ${o[7]} בתור</span>`).join("") || '<span class="rc-meta">אין בקשות ממתינות</span>';

  document.getElementById("queuesBox").innerHTML = `
    <div class="q-box"><div class="q-title"><span>תור לתדרוך</span><span>${snap.q[0].length}</span></div><div class="chips">${briefChips}</div></div>
    <div class="q-box"><div class="q-title"><span>תודרכו וממתינות לחדר</span><span>${snap.q[1].length}</span></div><div class="chips">${waitChips}</div></div>
    <div class="q-box"><div class="q-title"><span>תור הכנת חדרים (Q_prep)</span><span>${snap.q[2].length}</span></div><div class="chips">${prepChips}</div></div>
    <div class="q-box"><div class="q-title"><span>בקשות רמז ממתינות</span><span>${snap.q[3]}</span></div><div class="chips">${hintChips}</div></div>
  `;

  renderMainGanttSVG(dObj);
  renderEventFeed(dObj);
}

function renderMainGanttSVG(dObj) {
  const svg = document.getElementById("ganttSvg");
  const W = 1100, H = 540, L = 125, R = 25, PW = W - L - R;
  const minT = Math.min(-20, dObj.min_t), maxT = Math.max(META.close + 20, dObj.max_t);
  const xOf = (t) => L + ((t - minT) / (maxT - minT)) * PW;

  let out = '';
  // Grid hours (60m intervals)
  for (let t = 0; t <= maxT; t += 60) {
    const x = xOf(t);
    out += `<line x1="${x}" y1="22" x2="${x}" y2="${H - 22}" stroke="#e2e8f0" stroke-width="1"/>`;
    out += `<text x="${x}" y="${H - 6}" font-size="11" fill="#64748b" text-anchor="middle">${fmtClock(t)}</text>`;
  }
  // Booked slot dotted guides
  META.slots.forEach(s => {
    const x = xOf(s);
    out += `<line x1="${x}" y1="22" x2="${x}" y2="178" stroke="#cbd5e1" stroke-width="1" stroke-dasharray="2,3"/>`;
  });
  // 17:00 shift change & 22:30 close
  const x17 = xOf(420), xClose = xOf(META.close);
  out += `<line x1="${x17}" y1="200" x2="${x17}" y2="375" stroke="#7c3aed" stroke-width="1.5" stroke-dasharray="4,3"/>`;
  out += `<line x1="${xClose}" y1="18" x2="${xClose}" y2="${H - 22}" stroke="#0f172a" stroke-width="1.5"/>`;
  out += `<text x="${xClose}" y="14" font-size="11" font-weight="700" fill="#0f172a" text-anchor="middle">סגירה 22:30</text>`;

  // Band 1: Rooms (y: 26..176)
  out += `<text x="10" y="16" font-size="12" font-weight="700" fill="#0f172a">חדרי בריחה</text>`;
  META.rooms.forEach((rm, i) => {
    const y = 30 + i * 29;
    out += `<text x="${L - 8}" y="${y + 15}" font-size="11" fill="#334155" text-anchor="end">${rm.name}</text>`;
    out += `<rect x="${L}" y="${y}" width="${PW}" height="21" fill="#f8fafc" rx="3"/>`;
  });
  dObj.room_bars.forEach(bar => {
    const [rIdx, kind, s, e, lbl, gid, dly] = bar;
    const x = xOf(s), w = Math.max(1.5, xOf(e) - x), y = 30 + rIdx * 29;
    const col = kind === "win" ? "#2563eb" : (kind === "lose" ? "#d97706" : "#7c3aed");
    const tip = kind === "prep"
      ? `${META.rooms[rIdx].name}: הכנה (${fmtClock(s)}–${fmtClock(e)}, ${(e-s).toFixed(1)} דק')`
      : `${META.rooms[rIdx].name}: קבוצה #${gid} (${kind === "win" ? "הצליחה" : "נכשלה"}, ${fmtClock(s)}–${fmtClock(e)}, עיכוב ${dly} דק')`;
    out += `<rect x="${x}" y="${y + 1}" width="${w}" height="19" rx="3" fill="${col}" data-tip="${tip.replace(/"/g,'&quot;')}" />`;
    if (w > 24 && lbl) {
      out += `<text x="${x + w / 2}" y="${y + 14}" font-size="9" fill="#fff" text-anchor="middle" pointer-events="none">${lbl}</text>`;
    }
  });

  // Band 2: Operators (y: 204..372)
  out += `<text x="10" y="196" font-size="12" font-weight="700" fill="#0f172a">מפעילים</text>`;
  const shifts = dObj.shifts;
  shifts.forEach(([oid, sh, ss, se], row) => {
    const y = 205 + row * 27;
    const shLbl = `מפעיל #${oid} (${sh === "morning" ? "בוקר" : "ערב"})`;
    out += `<text x="${L - 8}" y="${y + 14}" font-size="11" fill="#334155" text-anchor="end">${shLbl}</text>`;
    const sx = xOf(ss), sw = Math.max(2, xOf(se) - sx);
    out += `<rect x="${sx}" y="${y}" width="${sw}" height="20" rx="3" fill="#e2e8f0"/>`;
  });
  const opRowMap = {};
  shifts.forEach(([oid], row) => { opRowMap[oid] = row; });
  dObj.op_tasks.forEach(([oid, sh, task, s, e, tgt]) => {
    const row = opRowMap[oid];
    if (row === undefined) return;
    const y = 207 + row * 27, x = xOf(s), w = Math.max(1.5, xOf(e) - x);
    const col = task === "briefing" ? "#16a34a" : (task === "hint" ? "#dc2626" : "#7c3aed");
    const tip = `מפעיל #${oid}: ${taskLabel(task)} ${tgt} (${fmtClock(s)}–${fmtClock(e)}, ${(e-s).toFixed(1)} דק')`;
    out += `<rect x="${x}" y="${y}" width="${w}" height="16" rx="2" fill="${col}" data-tip="${tip.replace(/"/g,'&quot;')}" />`;
  });

  // Band 3: Queues step chart (y: 396..512)
  out += `<text x="10" y="392" font-size="12" font-weight="700" fill="#0f172a">תורים</text>`;
  out += `<rect x="${L}" y="400" width="${PW}" height="110" fill="#f8fafc" stroke="#e2e8f0" rx="4"/>`;
  const snaps = dObj.snaps;
  let maxQ = 1;
  snaps.forEach(sn => {
    maxQ = Math.max(maxQ, sn.q[0].length, sn.q[1].length, sn.q[2].length, sn.q[3]);
  });
  const yQ = (v) => 506 - (v / maxQ) * 96;
  const qStyles = [
    { get: s => s.q[0].length, col: "#16a34a", name: "תדרוך" },
    { get: s => s.q[1].length, col: "#d97706", name: "המתנה לחדר" },
    { get: s => s.q[2].length, col: "#7c3aed", name: "הכנת חדר" },
    { get: s => s.q[3],        col: "#dc2626", name: "רמזים" },
  ];
  qStyles.forEach(qs => {
    let pts = "";
    for (let i = 0; i < snaps.length; i++) {
      const x1 = xOf(snaps[i].t);
      const y1 = yQ(qs.get(snaps[i]));
      pts += `${x1.toFixed(1)},${y1.toFixed(1)} `;
      if (i + 1 < snaps.length) {
        const x2 = xOf(snaps[i + 1].t);
        pts += `${x2.toFixed(1)},${y1.toFixed(1)} `;
      }
    }
    out += `<polyline fill="none" stroke="${qs.col}" stroke-width="1.8" points="${pts}" />`;
  });
  out += `<text x="${L - 8}" y="410" font-size="10" fill="#64748b" text-anchor="end">${maxQ}</text>`;
  out += `<text x="${L - 8}" y="508" font-size="10" fill="#64748b" text-anchor="end">0</text>`;

  // Playhead
  const px = xOf(state.t);
  out += `<line x1="${px}" y1="18" x2="${px}" y2="${H - 22}" stroke="#dc2626" stroke-width="2" />`;
  out += `<circle cx="${px}" cy="22" r="5" fill="#dc2626" />`;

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

  svg.onmousedown = (e) => { dragging = true; scrubAt(e.clientX); };
  svg.onmousemove = (e) => {
    if (dragging) scrubAt(e.clientX);
    const tip = e.target && e.target.dataset ? e.target.dataset.tip : null;
    if (tip) {
      tipEl.style.display = "block";
      tipEl.textContent = tip;
      tipEl.style.left = (e.clientX + 12) + "px";
      tipEl.style.top = (e.clientY + 12) + "px";
    } else {
      tipEl.style.display = "none";
    }
  };
  svg.onmouseleave = () => { dragging = false; tipEl.style.display = "none"; };
  window.onmouseup = () => { dragging = false; };
}

function renderEventFeed(dObj) {
  const events = dObj.events.filter(ev => ev[0] <= state.t + 1e-6).slice(-45).reverse();
  const feed = document.getElementById("eventFeed");
  feed.innerHTML = events.map(([t, kind, txt]) => `
    <div class="feed-item k-${kind}">
      <b style="min-width:44px;">${fmtClock(t)}</b>
      <span>${txt}</span>
    </div>
  `).join("") || '<div class="rc-meta">טרם התרחשו אירועים עד שעה זו.</div>';
}

function renderCompareView() {
  const bObj = DATA.days.base[state.day];
  const sObj = DATA.days.smart[state.day];
  const { snap: bs, k: bk } = interpKpis(bObj, state.t);
  const { snap: ss, k: sk } = interpKpis(sObj, state.t);

  document.getElementById("cmpKpiGrid").innerHTML = `
    <div class="kpi"><div class="kpi-lbl">משחקים שהושלמו</div><div class="kpi-val">${bk[1]} / ${sk[1]}</div><div class="kpi-sub">הצלחות: Base ${bk[2]} · Smart ${sk[2]}</div></div>
    <div class="kpi"><div class="kpi-lbl">עיכוב ממוצע עד כה</div><div class="kpi-val">${bk[4].toFixed(1)} ← ${sk[4].toFixed(1)}</div><div class="kpi-sub">יתרון ל-Smart: ${deltaChip(sk[4]-bk[4], true, " דק'")}</div></div>
    <div class="kpi"><div class="kpi-lbl">קטיעות הכנת חדר</div><div class="kpi-val">${bk[9]} ← ${sk[9]}</div><div class="kpi-sub">הפרש: ${deltaChip(sk[9]-bk[9], true, "")}</div></div>
    <div class="kpi"><div class="kpi-lbl">ניצולת כוללת</div><div class="kpi-val">${(bk[6]+bk[7]+bk[8]).toFixed(1)}% / ${(sk[6]+sk[7]+sk[8]).toFixed(1)}%</div><div class="kpi-sub">Base מול Smart</div></div>
    <div class="kpi"><div class="kpi-lbl">המתנה לרמז</div><div class="kpi-val">${bk[5].toFixed(2)} / ${sk[5].toFixed(2)}</div><div class="kpi-sub">דק'</div></div>
    <div class="kpi"><div class="kpi-lbl">ממתינים בתור (כרגע)</div><div class="kpi-val">${bs.q[0].length+bs.q[1].length+bs.q[2].length} / ${ss.q[0].length+ss.q[1].length+ss.q[2].length}</div><div class="kpi-sub">Base מול Smart</div></div>
  `;

  document.getElementById("cmpBaseBody").innerHTML =
    `<div class="rooms-grid" style="grid-template-columns:repeat(2,minmax(0,1fr));">${renderRoomCardsHTML(bs, state.t)}</div>` +
    `<div class="ops-grid" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-top:8px;">${renderOpsHTML(bs)}</div>`;

  document.getElementById("cmpSmartBody").innerHTML =
    `<div class="rooms-grid" style="grid-template-columns:repeat(2,minmax(0,1fr));">${renderRoomCardsHTML(ss, state.t)}</div>` +
    `<div class="ops-grid" style="grid-template-columns:repeat(2,minmax(0,1fr));margin-top:8px;">${renderOpsHTML(ss)}</div>`;

  // Synchronized Room Gantt SVG (Base top, Smart bottom)
  const svg = document.getElementById("cmpSvg");
  const W = 1100, H = 360, L = 140, R = 25, PW = W - L - R;
  const minT = Math.min(-20, bObj.min_t, sObj.min_t), maxT = Math.max(META.close + 20, bObj.max_t, sObj.max_t);
  const xOf = (t) => L + ((t - minT) / (maxT - minT)) * PW;
  let out = '';
  for (let t = 0; t <= maxT; t += 60) {
    const x = xOf(t);
    out += `<line x1="${x}" y1="16" x2="${x}" y2="${H-22}" stroke="#e2e8f0"/>`;
    out += `<text x="${x}" y="${H-6}" font-size="11" fill="#64748b" text-anchor="middle">${fmtClock(t)}</text>`;
  }
  const drawHalf = (obj, yOff, title, titleCol) => {
    out += `<text x="10" y="${yOff}" font-size="12" font-weight="700" fill="${titleCol}">${title}</text>`;
    META.rooms.forEach((rm, i) => {
      const y = yOff + 8 + i * 26;
      out += `<text x="${L - 8}" y="${y + 14}" font-size="11" fill="#334155" text-anchor="end">${rm.name}</text>`;
      out += `<rect x="${L}" y="${y}" width="${PW}" height="19" fill="#f8fafc" rx="3"/>`;
    });
    obj.room_bars.forEach(([rIdx, kind, s, e, lbl]) => {
      const y = yOff + 8 + rIdx * 26, x = xOf(s), w = Math.max(1.5, xOf(e) - x);
      const col = kind === "win" ? "#2563eb" : (kind === "lose" ? "#d97706" : "#7c3aed");
      out += `<rect x="${x}" y="${y+1}" width="${w}" height="17" rx="3" fill="${col}" />`;
    });
  };
  drawHalf(bObj, 14, "מדיניות בסיס", "#2563eb");
  drawHalf(sObj, 186, "מדיניות חכמה", "#ea580c");
  const xc = xOf(META.close), px = xOf(state.t);
  out += `<line x1="${xc}" y1="14" x2="${xc}" y2="${H-22}" stroke="#0f172a" stroke-width="1.5"/>`;
  out += `<line x1="${px}" y1="14" x2="${px}" y2="${H-22}" stroke="#dc2626" stroke-width="2"/>`;
  svg.innerHTML = out;
  attachScrubAndTooltips(svg, L, PW, minT, maxT);
}

function renderSummary() {
  const s = DATA.summary;
  if (!s) return;
  document.getElementById("sumHeader").textContent =
    `השוואה מזווגת על פני ${s.weeks} שבועות (Common Random Numbers, רווח סמך 95% Student-t)`;

  document.getElementById("pairedTbl").innerHTML = `
    <thead>
      <tr><th>מדד ביצוע</th><th>Base (ממוצע ± CI)</th><th>Smart (ממוצע ± CI)</th><th>הפרש מזווג (Smart - Base)</th><th>מובהקות (95%)</th></tr>
    </thead>
    <tbody>
      ${s.paired.map(r => {
        const sign = r.diff > 0 ? "+" : "";
        return `<tr>
          <td><b>${r.label}</b> (${r.unit})</td>
          <td>${r.base} ± ${r.base_ci}</td>
          <td>${r.smart} ± ${r.smart_ci}</td>
          <td><b>${sign}${r.diff} ± ${r.diff_ci}</b></td>
          <td>${r.sig ? '<span class="badge b-ready">מובהק *</span>' : '<span class="badge">לא מובהק</span>'}</td>
        </tr>`;
      }).join("")}
    </tbody>
  `;

  const chartSpecs = [
    ["util", "1. ניצולת מפעילים לפי סוג משימה (%)", "%"],
    ["delay_day", "2א. עיכוב ממוצע בתחילת משחק לפי יום (דק')", " דק'"],
    ["delay_slot", "2ב. עיכוב ממוצע לפי סלוט הזמנה (דק')", " דק'"],
    ["occ_room", "3. אחוז זמן משחק בחדרים (10:00–22:30)", "%"],
    ["hint_wait", "4. המתנה ממוצעת לרמז לפי עצמאות (דק')", " דק'"],
    ["success_diff", "5א. אחוז הצלחה לפי קושי חדר (%)", "%"],
    ["success_skill", "5ב. אחוז הצלחה לפי מיומנות קבוצה (%)", "%"],
  ];

  document.getElementById("summaryCharts").innerHTML = chartSpecs.map(([k, title, unit]) => {
    const items = s.charts[k];
    const maxV = Math.max(1, ...items.map(it => Math.max(it.base + it.base_ci, it.smart + it.smart_ci))) * 1.12;
    const W = 540, H = 220, L = 42, R = 16, B = 42, T = 26, PW = W - L - R, PH = H - T - B;
    const grpW = PW / items.length, bw = Math.min(22, grpW * 0.36);
    const yOf = v => T + PH - (v / maxV) * PH;
    let svg = '';
    for (let g = 0; g <= 4; g++) {
      const val = (maxV * g) / 4, y = yOf(val);
      svg += `<line x1="${L}" y1="${y}" x2="${W-R}" y2="${y}" stroke="#e2e8f0"/>`;
      svg += `<text x="${L-6}" y="${y+4}" font-size="10" fill="#64748b" text-anchor="end">${val.toFixed(val>=10?0:1)}</text>`;
    }
    items.forEach((it, i) => {
      const cx = L + grpW * (i + 0.5);
      const drawBar = (val, ci, xOff, col) => {
        const y = yOf(val), h = T + PH - y;
        const yh = yOf(val + ci), yl = yOf(Math.max(0, val - ci));
        svg += `<rect x="${cx + xOff}" y="${y}" width="${bw}" height="${Math.max(0, h)}" fill="${col}" rx="2"/>`;
        svg += `<line x1="${cx+xOff+bw/2}" y1="${yh}" x2="${cx+xOff+bw/2}" y2="${yl}" stroke="#0f172a" stroke-width="1.2"/>`;
      };
      drawBar(it.base, it.base_ci, -bw - 1, "#2563eb");
      drawBar(it.smart, it.smart_ci, 1, "#ea580c");
      svg += `<text x="${cx}" y="${H - 14}" font-size="10" fill="#334155" text-anchor="middle">${it.label}</text>`;
    });
    return `
      <div class="panel">
        <div class="section-title" style="margin-top:0;">
          <span>${title}</span>
          <span style="font-size:11px;font-weight:600;"><b style="color:#2563eb;">■ Base</b> &nbsp; <b style="color:#ea580c;">■ Smart</b></span>
        </div>
        <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;">${svg}</svg>
      </div>
    `;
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
