"""
Tests for the Live Simulation replay export (export_replay.py).

Run:  python3 tests/test_replay.py          (also collectable by pytest)

What is checked
  1. Tracing does not change the simulation: WeekStats of the traced run are identical,
     field by field, to an untraced simulate_week(), over several weeks and both policies.
  2. The exported deltas rebuild exactly the full Python state after every batch.
  3. Simultaneous events keep the engine's order: handler events follow the FEL priority,
     and dispatch() assignments come after all handlers of that moment.
  4. Every assignment in the log is the operator's task in the state after that batch.
  5. Shift changes never duplicate an operator: one start, at most one leave, nothing after.
  6. A group is in exactly one place in every state.
  7. Every interrupted preparation is resumed and finished.
  8. The export is deterministic (byte-identical when run twice).
  9. Per-day summaries add up to the week totals of the model.
It also writes tests/e2e/.fixtures/full_states.json, used by the Playwright tests to check
that the viewer rebuilds the same state as Python.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as C                                    # noqa: E402
import export_replay as X                             # noqa: E402
import simulation as S                                # noqa: E402

WEEKS = range(6)
POLICIES = ("base", "smart")


def _apply(state, delta):
    nxt = {k: {i: dict(v) for i, v in state[k].items()} for k in ("g", "r", "o")}
    nxt["bq"], nxt["pq"] = list(state["bq"]), list(state["pq"])
    for key in ("g", "r", "o"):
        for i, fields in delta.get(key, {}).items():
            nxt[key][i].update(fields)
    for key in ("bq", "pq"):
        if key in delta:
            nxt[key] = delta[key]
    return nxt


_CACHE: dict = {}


def traced(week, policy):
    if (week, policy) not in _CACHE:
        _CACHE[(week, policy)] = X.traced_week(week, policy, keep_full=True)
    return _CACHE[(week, policy)]


def all_days():
    for week in WEEKS[:3]:
        for pol in POLICIES:
            for day in traced(week, pol)[1]:
                yield week, pol, day


# ---------------------------------------------------------------------------
def test_tracing_does_not_change_the_model():
    for week in WEEKS:
        for pol in POLICIES:
            stats, _ = traced(week, pol)
            X.assert_same_as_model(week, pol, stats)
    assert S.DaySimulation is not X.ReplaySimulation, "DaySimulation was not restored"


def test_deltas_rebuild_full_state():
    for week, pol, day in all_days():
        state = json.loads(json.dumps(day["init"]))
        for b, full in zip(day["batches"], day["_full"]):
            state = _apply(state, json.loads(json.dumps(b["d"])))
            assert state == json.loads(json.dumps(full)), (week, pol, day["day"], b["t"])


def test_simultaneous_events_keep_engine_order():
    multi = 0
    for week, pol, day in all_days():
        for b in day["batches"]:
            evs = b["ev"]
            fel = [e["fel"] for e in evs if "fel" in e]
            assert fel == sorted(fel), (pol, day["day"], b["t"], fel)
            phases = [e["ph"] for e in evs]
            if "d" in phases:
                assert "e" not in phases[phases.index("d"):], (pol, day["day"], b["t"], phases)
            assert [e["i"] for e in evs] == sorted(e["i"] for e in evs)
            top = [e for e in evs if e["k"] in ("shift_start", "shift_end", "arrive", "hint_end",
                                                  "brief_end", "prep_end", "game_end")]
            multi += len(top) > 1
    assert multi > 0, "expected some batches with several simultaneous handler calls"


def test_assignments_match_state():
    for week, pol, day in all_days():
        for b, full in zip(day["batches"], day["_full"]):
            for e in b["ev"]:
                if e["k"] in ("brief_start", "hint_start"):
                    o = full["o"][str(e["o"])]
                    assert o["task"] == ("briefing" if e["k"] == "brief_start" else "hint"), e
                    assert o["obj"] == e["g"], e
                    if e["k"] == "brief_start":
                        assert full["g"][str(e["g"])]["op"] == e["o"]
                elif e["k"] == "prep_start":
                    o = full["o"][str(e["o"])]
                    assert o["task"] == "prep" and o["obj"] == e["r"], e
                    assert full["r"][str(e["r"])]["po"] == e["o"]


def test_shift_changes_do_not_duplicate_operators():
    for week, pol, day in all_days():
        ops = {o["id"]: o for o in day["ops"]}
        expected = C.OPERATORS[C.DAY_TYPE[day["day"]]]
        assert len(ops) == sum(expected.values())
        starts, leaves = {}, {}
        for b in day["batches"]:
            for e in b["ev"]:
                if e["k"] == "shift_start":
                    starts[e["o"]] = starts.get(e["o"], 0) + 1
                if e["k"] == "leave":
                    leaves[e["o"]] = leaves.get(e["o"], 0) + 1
                elif "o" in e and e["o"] in leaves and e["k"] != "transfer":
                    raise AssertionError(f"operator {e['o']} acts after leaving: {e}")
        assert all(v == 1 for v in starts.values()) and set(starts) == set(ops)
        assert all(v == 1 for v in leaves.values())
        for full in day["_full"]:
            on = [o for o in full["o"].values() if o["on"]]
            assert len(on) <= len(ops)
            for oid, o in full["o"].items():
                if o["gone"]:
                    assert not o["on"] and o["task"] == "idle" and not o["gr"]


def test_group_is_in_exactly_one_place():
    for week, pol, day in all_days():
        for full in day["_full"]:
            places = {}
            for gid in full["bq"]:
                places.setdefault(str(gid), []).append("brief_q")
            for r in full["r"].values():
                if r["g"] is not None:
                    places.setdefault(str(r["g"]), []).append("room")
                if r["w"] is not None:
                    places.setdefault(str(r["w"]), []).append("room_wait")
            for o in full["o"].values():
                if o["task"] == "briefing":
                    places.setdefault(str(o["obj"]), []).append("briefing")
            for gid, g in full["g"].items():
                where = places.get(gid, [])
                expect = {"waiting": ["brief_q"], "in_briefing": ["briefing"], "briefed": ["room_wait"],
                          "in_game": ["room"], "booked": [], "done": []}[g["s"]]
                assert where == expect, (pol, day["day"], gid, g["s"], where)


def test_interrupted_preparation_is_resumed():
    n = 0
    for week, pol, day in all_days():
        evs = [e for b in day["batches"] for e in b["ev"]]
        for i, e in enumerate(evs):
            if e["k"] != "prep_interrupt":
                continue
            n += 1
            later = [x for x in evs[i + 1:] if x.get("r") == e["r"] and x["k"] in ("prep_start", "prep_end")]
            assert later and later[0]["k"] == "prep_start" and later[0]["resume"] == 1, e
            assert any(x["k"] == "prep_end" for x in later), e
        assert all(r["s"] == "ready" for r in day["_full"][-1]["r"].values())
    assert n > 0


def test_export_is_deterministic():
    a = json.dumps(X.build_payload(week=1))
    b = json.dumps(X.build_payload(week=1))
    assert a == b


def test_day_summaries_add_up_to_week():
    for week in WEEKS[:3]:
        for pol in POLICIES:
            stats, days = traced(week, pol)
            sums = [X.day_summary(d) for d in days]
            assert sum(s["games"] for s in sums) == stats.games.sum()
            assert sum(s["wins"] for s in sums) == stats.wins.sum()
            assert sum(s["prep_interruptions"] for s in sums) == stats.prep_interruptions
            assert abs(sum(s["overtime"] for s in sums) - stats.overtime) < 1e-2


def write_viewer_fixtures(week=0, day=5):
    """Full Python state at a few moments, for the Playwright check of the viewer."""
    out = {}
    for pol in POLICIES:
        d = traced(week, pol)[1][day]
        picks = sorted(set(list(range(0, len(d["batches"]), 37)) + [len(d["batches"]) - 1] +
                           [i for i, b in enumerate(d["batches"]) if b["t"] in (0.0, 300.0, 420.0)]))
        out[pol] = [{"t": d["batches"][i]["t"], "batch": i, "state": d["_full"][i]} for i in picks]
        out[pol + "_summary"] = X.day_summary(d)
    path = ROOT / "tests" / "e2e" / ".fixtures" / "full_states.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"week": week, "day": day, **out}))
    return path


if __name__ == "__main__":
    if "--fixtures-only" in sys.argv:
        print(write_viewer_fixtures())
        sys.exit(0)
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"[PASS] {fn.__name__}")
        except Exception as exc:                       # noqa: BLE001
            failed += 1
            print(f"[FAIL] {fn.__name__}: {exc!r}")
    print(f"fixtures: {write_viewer_fixtures().relative_to(ROOT)}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
