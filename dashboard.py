"""
Bonus: a dashboard of one simulated day.

Panels:
  1. Rooms timeline   - when each room is played (colored by success/failure) or prepared
  2. Operators timeline - briefing / hint / prep, and shift boundaries
  3. Queues over time  - groups waiting for briefing or for their room, rooms waiting for
                         prep, hint requests waiting
  4. Running KPIs of the day - games started, average delay, success rate

Usage:
    python3 dashboard.py --policy base --week 0 --day 5     (day 0 = Sunday ... 6 = Saturday)
"""
from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

import config as C
from entities import BRIEFED, BRIEFING, HINT, IN_GAME, PREP, WAITING
from policies import POLICIES
from simulation import simulate_week

TASK_COLORS = {BRIEFING: "#55A868", HINT: "#C44E52", PREP: "#8172B2"}


class Trace:
    """Collects intervals and queue snapshots of one day for the dashboard."""

    def __init__(self):
        self.op_tasks = []       # (op label, task, start, end)
        self.room_bars = []      # (room name, kind, start, end, label)
        self.snaps = []          # (t, waiting brief, waiting room, prep_q, hint requests, playing)
        self.games = []          # (start, delay, success)
        self.shifts = {}         # op label -> (start, end)

    def task(self, op, t):
        label = f"op{op.id} ({op.shift})"
        self.op_tasks.append((label, op.task, op.task_start, t))
        if op.task == PREP:
            self.room_bars.append((op.task_obj.name, "prep", op.task_start, t, ""))

    def game(self, g):
        kind = "win" if g.success else "lose"
        self.room_bars.append((g.room.name, kind, g.game_start, g.game_end, f"g{g.id}"))
        self.games.append((g.game_start, max(0, g.game_start - g.slot_time), g.success))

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
                self.shifts[f"op{o.id} ({o.shift})"] = (o.shift_start, sim.t)

    def close_day(self, sim, end):
        for o in sim.ops:
            if o.on_shift:
                self.shifts[f"op{o.id} ({o.shift})"] = (o.shift_start, end)
        if end > sim.t:
            self.snaps.append((end, 0, 0, 0, 0, 0))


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", default="base", choices=list(POLICIES))
    ap.add_argument("--week", type=int, default=0)
    ap.add_argument("--day", type=int, default=5)
    args = ap.parse_args()

    trace = Trace()
    simulate_week(args.week, POLICIES[args.policy], trace_day=args.day, trace=trace)
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    path = out / f"dashboard_{args.policy}_w{args.week}_{C.DAY_NAMES[args.day]}.png"
    draw(trace, f"Escape rooms - {C.DAY_NAMES[args.day]}, week {args.week}, "
                f"policy: {args.policy}", path)
    print(f"saved {path}")


if __name__ == "__main__":
    main()
