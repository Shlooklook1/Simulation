"""
Export an exact, event-level replay of the simulation for the Live Simulation viewer.

The viewer must replay the real simulation, so everything it shows comes from here:
which events happened, in which order, and the full model state after every batch of
simultaneous events. Nothing in the browser re-simulates anything.

How it works without changing the model
---------------------------------------
`ReplaySimulation` subclasses `simulation.DaySimulation` and wraps the methods that change
state. Every wrapper calls the original method unchanged and only *reads* state to log an
event. It never draws a random number, never schedules or cancels an event and never
changes an attribute of the model. The week loop is not copied either: `simulate_week()`
from simulation.py is run with `DaySimulation` temporarily replaced by this subclass, so
the seeds and the common-random-number streams are exactly those of `run.py`.

`export()` then checks that the traced run produced the same `WeekStats` as an untraced
`simulate_week()`, field by field, and refuses to write the file otherwise.

Output
------
`viewer/data/replay.js` (a .js file so the viewer works when opened straight from disk):

    window.REPLAY_DATA = { meta, runs: { base: [day0..day6], smart: [...] } }

Each day: static entities (groups, operators, rooms) and a list of batches. A batch is one
moment of the simulation clock: the events handled at that time, in the order Python
handled them (handler phase first, then dispatch()), and the state that changed, as full
entity records (`d`). Applying the deltas in order rebuilds the exact Python state after
every batch.

Run:  python3 export_replay.py [--week 0] [--out viewer/data/replay.js]
"""
from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
from pathlib import Path

import numpy as np

import config as C
import simulation as S
from entities import IN_GAME, PREPPING
from policies import POLICIES

ROOT = Path(__file__).parent
DEFAULT_OUT = ROOT / "viewer" / "data" / "replay.js"
FORMAT_VERSION = 1

# FEL priority of each handler, as defined in simulation.py (used by tests and the log)
KIND_NAMES = {
    S.END_HINT: "end_hint", S.END_BRIEFING: "end_briefing", S.END_PREP: "end_prep",
    S.END_STAGE: "end_stage", S.GAME_TIMEOUT: "game_timeout", S.HINT_REQUEST: "hint_request",
    S.OFFER_CHECK: "offer_check", S.SHIFT_END: "shift_end", S.SHIFT_START: "shift_start",
    S.ARRIVAL: "arrival",
}


def r4(x):
    return None if x is None else round(float(x), 4)


def _jsonable(state):
    return {k: ({str(i): v for i, v in val.items()} if isinstance(val, dict) else val)
            for k, val in state.items()}


def _gid(g):
    return None if g is None else g.id


def _oid(o):
    return None if o is None else o.id


# ---------------------------------------------------------------------------
# Recording simulation
# ---------------------------------------------------------------------------
class _Recorder:
    """Stands in for the dashboard Trace: DaySimulation calls snapshot() after the
    dispatch() of every batch and close_day() at the end. Read-only."""

    def __init__(self, sim: "ReplaySimulation"):
        self.sim = sim

    def snapshot(self, sim):
        sim._flush_batch()

    def task(self, op, t):
        pass

    def game(self, g):
        pass

    def close_day(self, sim, end):
        sim._log("day_end", end=r4(end), overtime=r4(end - C.CLOSE),
                 ops=[o.id for o in sim.ops if o.on_shift])
        sim._flush_batch(t=end, closing=True)


class ReplaySimulation(S.DaySimulation):
    """DaySimulation that logs every state change. Behaviour is identical (see module doc)."""

    sink: list | None = None          # set by traced_week(): receives one record per day
    keep_full = False                 # tests: also keep the full state after every batch

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.trace = _Recorder(self)   # read-only hooks; replaces the optional dashboard trace
        self._phase = "event"          # "event" (handlers) or "dispatch"
        self._handling = None          # FEL kind of the handler running now
        self._pending: list[dict] = []
        self._batches: list[dict] = []
        self._prev = None              # last full state, for deltas
        self._ev_seq = 0
        self._task_end: dict[int, float] = {}    # op id -> scheduled end of briefing/hint
        self._prep_total: dict[int, float] = {}  # room idx -> drawn prep duration of this cycle
        self._prep_int: dict[int, int] = {}      # room idx -> interruptions in this cycle
        self._gone: set[int] = set()             # operators that went home
        self._full_states: list[dict] = []
        self._wrap_handlers()

    # -- bookkeeping -----------------------------------------------------
    def _wrap_handlers(self):
        for kind, fn in list(self.handlers.items()):
            def wrapped(obj, ver, _fn=fn, _kind=kind):
                self._handling = _kind
                try:
                    _fn(obj, ver)
                finally:
                    self._handling = None
            self.handlers[kind] = wrapped

    def _log(self, k, **fields):
        ev = {"i": self._ev_seq, "k": k, "ph": "d" if self._phase == "dispatch" else "e"}
        if self._handling is not None and self._phase != "dispatch":
            ev["fel"] = self._handling
        ev.update({key: v for key, v in fields.items() if v is not None})
        self._ev_seq += 1
        self._pending.append(ev)
        return ev

    def schedule(self, t, kind, obj, ver=None):
        if kind in (S.END_BRIEFING, S.END_HINT):
            self._task_end[obj.id] = t
        super().schedule(t, kind, obj, ver)

    def dispatch(self):
        self._phase = "dispatch"
        try:
            super().dispatch()
        finally:
            self._phase = "event"

    # -- state capture ---------------------------------------------------
    def _group_state(self, g):
        in_game = g.status == IN_GAME
        return {
            "s": g.status, "st": g.stage, "op": _oid(g.operator), "h": int(g.in_hint),
            "ph": (None if g.pending_hint is None
                   else [r4(g.pending_hint.created), g.pending_hint.source]),
            "gs": r4(g.game_start), "ge": r4(g.game_end), "ok": g.success,
            "se": r4(g.stage_end) if in_game and not g.in_hint else None,
            "rem": r4(g.remaining) if in_game else None,
        }

    def _room_state(self, room):
        return {
            "s": room.status, "g": _gid(room.group), "w": _gid(room.waiting),
            "q": [g.id for g in room.queue],
            "pr": r4(room.prep_remaining), "ps": r4(room.prep_start),
            "po": _oid(room.prep_op),
            "pe": r4(room.prep_start + room.prep_remaining) if room.status == PREPPING else None,
            "ptot": r4(self._prep_total.get(room.idx)), "int": self._prep_int.get(room.idx, 0),
        }

    def _op_state(self, op):
        obj = op.task_obj
        obj_id = None if obj is None else (obj.idx if op.task == "prep" else obj.id)
        if op.task in ("briefing", "hint"):
            te = self._task_end.get(op.id)
        elif op.task == "prep":
            te = obj.prep_start + obj.prep_remaining
        else:
            te = None
        return {
            "on": int(op.on_shift), "lv": int(op.leaving), "gone": int(op.id in self._gone),
            "task": op.task, "obj": obj_id, "ts": r4(op.task_start) if op.task != "idle" else None,
            "te": r4(te), "gr": [g.id for g in op.groups], "hq": [r.group.id for r in op.hint_q],
        }

    def _full_state(self):
        return {
            "g": {g.id: self._group_state(g) for g in self.groups},
            "r": {r.idx: self._room_state(r) for r in self.rooms},
            "o": {o.id: self._op_state(o) for o in self.ops},
            "bq": [g.id for g in self.brief_q],
            "pq": [r.idx for r in self.prep_q],
        }

    def _init_day(self):
        super()._init_day()
        self._prev = self._full_state()     # state before the first event (all booked, off shift)
        self._init = _jsonable(self._prev)

    def _flush_batch(self, t=None, closing=False):
        """Record the batch that just ran: its events and the fields that changed.

        Batches in which nothing happened (the engine popped only cancelled, stale events)
        are dropped: they change no state, so dropping them loses nothing."""
        full = self._full_state()
        prev = self._prev
        delta = {}
        for key in ("g", "r", "o"):
            changed = {}
            for k, rec in full[key].items():
                old = prev[key][k]
                fields = {f: v for f, v in rec.items() if old.get(f) != v}
                if fields:
                    changed[str(k)] = fields
            if changed:
                delta[key] = changed
        for key in ("bq", "pq"):
            if prev[key] != full[key]:
                delta[key] = full[key]
        if self._pending or delta or closing:
            self._batches.append({"t": r4(self.t if t is None else t), "ev": self._pending,
                                  "d": delta, **({"close": 1} if closing else {})})
            if self.keep_full:
                self._full_states.append(_jsonable(full))
        self._pending = []
        self._prev = full

    def run(self):
        super().run()
        if self.sink is not None:
            self.sink.append(self._day_record())

    def _day_record(self):
        rooms = self.rooms
        return {
            "day": self.day,
            "policy": self.policy.name,
            "groups": [{
                "id": g.id, "size": g.size, "skill": g.skill, "indep": g.indep, "pref": g.pref,
                "room": g.room_idx, "slot": g.slot_idx, "slot_t": r4(g.slot_time),
                "arrival": r4(g.arrival),
            } for g in sorted(self.groups, key=lambda g: (g.arrival, g.id))],
            "ops": [{"id": o.id, "shift": o.shift, "planned_end": r4(o.planned_end),
                     "start": C.SHIFTS[o.shift][0]} for o in self.ops],
            "rooms": [{"idx": r.idx, "name": r.name, "difficulty": r.difficulty,
                       "min": r.min_p, "max": r.max_p} for r in rooms],
            "init": self._init,
            "t0": self._batches[0]["t"] if self._batches else 0,
            "t1": self._batches[-1]["t"] if self._batches else C.CLOSE,
            "batches": self._batches,
            **({"_full": self._full_states} if self.keep_full else {}),
        }

    # -- wrapped model methods ---------------------------------------------
    # Each wrapper reserves its event *before* calling the original method, so events
    # caused inside it (a briefing ending starts a game, which starts stage 1) are logged
    # after their cause. Values only known afterwards are filled in after the call.
    def _arrival(self, g, ver):
        self._log("arrive", g=g.id, late=r4(self.t - (g.slot_time - C.ARRIVE_BEFORE)))
        super()._arrival(g, ver)

    def _start_briefing(self, op, g):
        ev = self._log("brief_start", g=g.id, o=op.id, r=g.room.idx,
                       room_ready=int(g.room.status == "ready"))
        super()._start_briefing(op, g)
        ev["end"] = r4(self._task_end.get(op.id))

    def _end_briefing(self, op, ver):
        g = op.task_obj
        ev = self._log("brief_end", g=g.id, o=op.id, r=g.room.idx)
        super()._end_briefing(op, ver)
        ev["waits_room"] = int(g.room.waiting is g)

    def _start_game(self, g):
        self._log("game_start", g=g.id, r=g.room.idx, delay=r4(max(0.0, self.t - g.slot_time)))
        super()._start_game(g)

    def _start_stage(self, g, stage):
        ev = self._log("stage_start", g=g.id, stage=stage)
        super()._start_stage(g, stage)
        ev["end"] = r4(g.stage_end)

    def _end_game(self, g, success):
        room = g.room
        self._log("game_end", g=g.id, r=room.idx, ok=int(success),
                  played=r4(self.t - g.game_start))
        super()._end_game(g, success)
        self._prep_total[room.idx] = room.prep_remaining
        self._prep_int[room.idx] = 0

    def _create_hint(self, g, source):
        self._log("hint_request", g=g.id, o=g.operator.id, src=source, stage=g.stage)
        super()._create_hint(g, source)

    def _offer_check(self, g, ver):
        valid = ver == g.timer_ver and g.status == IN_GAME and g.pending_hint is None
        super()._offer_check(g, ver)
        if valid and g.pending_hint is None:
            self._log("offer_declined", g=g.id, stage=g.stage)

    def _cancel_pending_hint(self, g):
        req = g.pending_hint
        if req is not None and not g.in_hint:
            self._log("hint_cancel", g=g.id, o=_oid(g.operator), waited=r4(self.t - req.created))
        super()._cancel_pending_hint(g)

    def _start_hint(self, op, req):
        ev = self._log("hint_start", g=req.group.id, o=op.id, r=req.group.room.idx,
                       wait=r4(self.t - req.created))
        super()._start_hint(op, req)
        ev["end"] = r4(self._task_end.get(op.id))

    def _end_hint(self, op, ver):
        g = op.task_obj
        ev = self._log("hint_end", g=g.id, o=op.id, r=g.room.idx)
        super()._end_hint(op, ver)
        ev["in_game"] = int(g.status == IN_GAME)

    def _start_prep(self, op, room):
        ev = self._log("prep_start", r=room.idx, o=op.id,
                       resume=int(self._prep_int.get(room.idx, 0) > 0))
        super()._start_prep(op, room)
        ev["end"] = r4(room.prep_start + room.prep_remaining)

    def _interrupt_prep(self, op):
        room = op.task_obj
        ev = self._log("prep_interrupt", r=room.idx, o=op.id,
                       reason="hint" if self._phase == "dispatch" else "shift_end")
        super()._interrupt_prep(op)
        self._prep_int[room.idx] = self._prep_int.get(room.idx, 0) + 1
        ev["left"] = r4(room.prep_remaining)

    def _end_prep(self, room, ver):
        if ver == room.prep_ver:
            self._log("prep_end", r=room.idx, o=_oid(room.prep_op))
        super()._end_prep(room, ver)

    def _shift_start(self, op, ver):
        self._log("shift_start", o=op.id, shift=op.shift)
        super()._shift_start(op, ver)

    def _shift_end(self, op, ver):
        self._log("shift_end", o=op.id, task=op.task)
        super()._shift_end(op, ver)
        if op.on_shift and op.leaving:
            self._log("finish_task", o=op.id, task=op.task)
        elif op.on_shift:
            self._log("stay_on", o=op.id)

    def _leave(self, op):
        super()._leave(op)
        if not op.on_shift:
            self._gone.add(op.id)
            self._log("leave", o=op.id)
        else:
            self._log("stay_on", o=op.id)

    def _transfer(self, g, old, new):
        self._log("transfer", g=g.id, o=old.id, to=new.id)
        super()._transfer(g, old, new)


@contextmanager
def _patched_day_simulation(sink):
    """Run simulation.simulate_week() with ReplaySimulation as its DaySimulation."""
    original = S.DaySimulation
    ReplaySimulation.sink = sink
    S.DaySimulation = ReplaySimulation
    try:
        yield
    finally:
        S.DaySimulation = original
        ReplaySimulation.sink = None


def traced_week(week: int, policy_name: str, seed: int = C.SEED, keep_full: bool = False):
    """Run one week exactly as run.py does and return (WeekStats, [day records])."""
    days: list[dict] = []
    ReplaySimulation.keep_full = keep_full
    try:
        with _patched_day_simulation(days):
            stats = S.simulate_week(week, POLICIES[policy_name], seed=seed)
    finally:
        ReplaySimulation.keep_full = False
    return stats, days


# ---------------------------------------------------------------------------
# Equality check against the untouched model
# ---------------------------------------------------------------------------
def stats_fingerprint(stats) -> dict:
    out = {}
    for key, val in vars(stats).items():
        if isinstance(val, np.ndarray):
            out[key] = val.tolist()
        elif isinstance(val, dict):
            out[key] = {k: float(v) for k, v in val.items()}
        else:
            out[key] = float(val)
    return out


def assert_same_as_model(week: int, policy_name: str, traced_stats, seed: int = C.SEED):
    plain = S.simulate_week(week, POLICIES[policy_name], seed=seed)
    a, b = stats_fingerprint(traced_stats), stats_fingerprint(plain)
    if a != b:
        diff = [k for k in a if a[k] != b[k]]
        raise AssertionError(f"traced run differs from the model ({policy_name}, week {week}): {diff}")


# ---------------------------------------------------------------------------
# Day summary (from the logged events; the viewer recomputes the same numbers)
# ---------------------------------------------------------------------------
def day_summary(day: dict) -> dict:
    evs = [e for b in day["batches"] for e in b["ev"]]
    starts = [e for e in evs if e["k"] == "game_start"]
    ends = [e for e in evs if e["k"] == "game_end"]
    hints = [e for e in evs if e["k"] == "hint_start"]
    return {
        "groups": len(day["groups"]),
        "games": len(ends),
        "wins": sum(e["ok"] for e in ends),
        "avg_delay": r4(sum(e["delay"] for e in starts) / len(starts)) if starts else 0,
        "prep_interruptions": sum(e["k"] == "prep_interrupt" for e in evs),
        "hints": len(hints),
        "avg_hint_wait": r4(sum(e["wait"] for e in hints) / len(hints)) if hints else 0,
        "end": day["t1"],
        "overtime": r4(max(0.0, day["t1"] - C.CLOSE)),
    }


def build_payload(week: int = 0, seed: int = C.SEED, policies=("base", "smart")) -> dict:
    runs, checks = {}, {}
    for name in policies:
        stats, days = traced_week(week, name, seed)
        assert_same_as_model(week, name, stats, seed)
        for d in days:
            d["summary"] = day_summary(d)
        runs[name] = days
        checks[name] = {"games": float(stats.games.sum()), "wins": float(stats.wins.sum()),
                        "prep_interruptions": stats.prep_interruptions,
                        "overtime": r4(stats.overtime)}
    return {
        "meta": {
            "format": FORMAT_VERSION, "week": week, "seed": seed,
            "policies": list(policies),
            "days": C.DAY_NAMES, "slots": C.SLOTS, "slot_labels": C.SLOT_LABELS,
            "open": C.OPEN, "close": C.CLOSE, "shifts": C.SHIFTS,
            "game_limit": C.GAME_LIMIT, "prep_penalty": C.PREP_RESUME_PENALTY,
            "rooms": [{"idx": i, "name": r[0], "difficulty": r[1], "min": r[2], "max": r[3]}
                      for i, r in enumerate(C.ROOMS)],
            "fel_order": [KIND_NAMES[k] for k in sorted(KIND_NAMES)],
            "week_check": checks,
            "verified_identical_to_model": True,
        },
        "runs": runs,
    }


def write_payload(payload: dict, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, separators=(",", ":"), sort_keys=False)
    out.write_text(
        "// Generated by export_replay.py. Do not edit: rerun the exporter instead.\n"
        f"window.REPLAY_DATA = {body};\n", encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--week", type=int, default=0)
    ap.add_argument("--seed", type=int, default=C.SEED)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    payload = build_payload(args.week, args.seed)
    path = write_payload(payload, args.out)
    size = path.stat().st_size / 1024
    print(f"saved {path} ({size:.0f} KB), week {args.week}; traced runs identical to the model")
    for name, days in payload["runs"].items():
        s = [d["summary"] for d in days]
        print(f"  {name:5s}: {sum(x['games'] for x in s)} games, "
              f"{sum(x['prep_interruptions'] for x in s)} prep interruptions")


if __name__ == "__main__":
    main()
