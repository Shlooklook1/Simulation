"""
Verification and paired statistical comparison script for the escape-room DES.

Checks:
1. Targeted edge-case unit tests matching the project spec and team assumptions:
   - Simultaneous 17:00 shift-end dispatch race (no phantom morning tasks / 0-s preps)
   - Immediate 17:00 handover of active groups even while morning op finishes briefing/hint
   - Hint preemption of room prep (+1 min penalty and return to front of prep_q)
   - Stage completion cancels pending hint request without counting in hint wait
   - Game timeout during active hint still lets operator finish non-preemptible hint
   - Official hours (10:00-22:30) cutoff for room occupancy vs overtime for operators
   - Early arrival (<10:00 waits for shift start; early game start has 0 delay)
2. Input distribution audit across 50 generated weeks vs Tables 2, 3, 4, 7 and arrival N(-10, 10^2).
3. Full 50-week simulation invariants & conservation laws under BasePolicy and SmartPolicy.
4. Paired CRN 95% confidence interval comparison (SmartPolicy - BasePolicy) over 50 weeks.
"""
from __future__ import annotations

import json
import math
import re
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np

import config as C
from bookings import generate_week
from entities import (
    BRIEFED, BRIEFING, DONE, HINT, IDLE, IN_BRIEFING, IN_GAME, NEEDS_PREP, PREP, READY,
    Group, HintRequest, Operator,
)
from policies import BasePolicy, SmartPolicy
from simulation import (
    ARRIVAL, END_BRIEFING, END_HINT, END_PREP, END_STAGE, GAME_TIMEOUT, HINT_REQUEST,
    SHIFT_END, SHIFT_START, DaySimulation, simulate_week,
)
from stats import INDEPS, ROOM_NAMES, SKILLS, WeekStats, _t_crit


def _make_empty_sim(policy_cls=BasePolicy, seed: int = 123) -> DaySimulation:
    return DaySimulation(0, [], policy_cls(), np.random.default_rng(seed), WeekStats())


def test_1700_simultaneous_shift_end():
    """All morning SHIFT_END events at t=420 must run before dispatch() allocates new tasks."""
    sim2 = _make_empty_sim(BasePolicy, seed=7)
    morning_assigns = []
    orig2 = sim2._assign

    def spy2(op, task, obj):
        if op.shift == "morning" and sim2.t >= op.planned_end:
            morning_assigns.append((sim2.t, op.id, task))
        orig2(op, task, obj)

    sim2._assign = spy2
    a0 = Operator(0, "morning", 420.0)
    a1 = Operator(1, "morning", 420.0)
    e0 = Operator(2, "evening", 750.0)
    sim2.ops = [a0, a1, e0]
    for op, st in ((a0, 0.0), (a1, 0.0), (e0, 300.0)):
        sim2.schedule(st, SHIFT_START, op)
        if op.planned_end < C.CLOSE:
            sim2.schedule(op.planned_end, SHIFT_END, op)

    rm0, rm2 = sim2.rooms[0], sim2.rooms[2]
    rm0.status, rm0.prep_remaining = NEEDS_PREP, 10.0
    rm2.status, rm2.prep_remaining = NEEDS_PREP, 10.0

    def prep_setup(_, __):
        sim2.prep_q.append(rm0)
        sim2.prep_q.append(rm2)
        sim2._start_prep(a0, rm0)   # 415 -> interrupted at 420 (rem = 5 + 1 = 6)
        sim2._start_prep(e0, rm2)   # e0 busy 415 -> 425 (so e0 cannot take rm0 at 420)

    sim2.handlers[98] = prep_setup
    sim2.schedule(415.0, 98, None)
    sim2.run()

    assert not morning_assigns, f"Morning op got phantom assignment at >=420: {morning_assigns}"
    assert sim2.stats.prep_interruptions == 1, f"Expected 1 prep interruption, got {sim2.stats.prep_interruptions}"
    # rm0 took 5 min before 420 + (5 + 1 = 6) min after 425 -> total prep busy time = 11 min + 10 min for rm2 = 21.0
    assert math.isclose(sim2.stats.busy[PREP], 21.0, abs_tol=1e-9), f"Unexpected busy prep={sim2.stats.busy[PREP]}"


def test_1700_immediate_group_handover():
    """Active groups of a morning op finishing a briefing/hint at 17:00 must transfer immediately at 17:00."""
    sim = _make_empty_sim(BasePolicy, seed=11)
    m0 = Operator(0, "morning", 420.0, on_shift=True, shift_start=0.0)
    e0 = Operator(1, "evening", 750.0, on_shift=True, shift_start=300.0)
    sim.ops = [m0, e0]

    r_play = sim.rooms[0]
    g_play = Group(1, 0, 5, 375.0, 4, "experienced", "medium", "medium", room_idx=0, arrival=365.0)
    g_play.rng = np.random.default_rng(1)
    g_play.room = r_play
    g_play.status = IN_GAME
    g_play.operator = m0
    g_play.stage = 1
    g_play.stage_end = 445.0
    g_play.timer_ver = 1
    m0.groups.append(g_play)
    r_play.status, r_play.group = "playing", g_play

    g_new = Group(2, 0, 6, 450.0, 4, "beginner", "low", "easy", room_idx=1, arrival=418.0)
    g_new.rng = np.random.default_rng(2)
    g_new.room = sim.rooms[1]
    g_new.status = IN_BRIEFING
    g_new.operator = m0
    m0.groups.append(g_new)
    m0.task, m0.task_obj, m0.task_start = BRIEFING, g_new, 418.0

    # Mock: at t=420 SHIFT_END(m0); at t=421 HintRequest(g_play); finish briefing at t=424; end stage quickly
    sim.t = 420.0
    sim._shift_end(m0, None)
    assert m0.leaving is True
    assert g_play.operator is e0, "Playing group should transfer to e0 immediately at 17:00"
    assert g_new.operator is e0, "Briefing group should also transfer to e0 immediately at 17:00"
    assert len(m0.groups) == 0

    # Now at 421, g_play requests a hint while m0 is still briefing g_new: e0 gives it immediately!
    sim.t = 421.0
    sim._hint_request(g_play, g_play.timer_ver)
    sim.dispatch()
    assert g_play.in_hint is True and e0.task == HINT and m0.task == BRIEFING
    assert sim.stats.hint_wait_sum["medium"] == 0.0


def test_hint_preempts_prep_and_stage_cancels_hint():
    """Hint interrupts room prep to front of queue with +1 penalty; stage end cancels waiting hint."""
    sim = _make_empty_sim(BasePolicy, seed=21)
    op = Operator(0, "morning", 420.0, on_shift=True, shift_start=0.0)
    sim.ops = [op]

    r0, r1, r2 = sim.rooms[0], sim.rooms[1], sim.rooms[2]
    r2.status, r2.prep_remaining = NEEDS_PREP, 15.0
    sim.prep_q.append(r2)
    r0.status, r0.prep_remaining = NEEDS_PREP, 12.0
    sim.prep_q.appendleft(r0)

    sim.t = 100.0
    sim._start_prep(op, r0)  # rem=12, prep_q currently [r2]

    g = Group(10, 0, 1, 75.0, 4, "experienced", "low", "medium", room_idx=1, arrival=65.0)
    g.rng = np.random.default_rng(10)
    g.room, g.operator, g.status = r1, op, IN_GAME
    g.stage, g.stage_end, g.timer_ver = 1, 130.0, 1
    op.groups.append(g)

    sim.t = 104.0
    sim._hint_request(g, 1)
    sim.dispatch()
    assert sim.stats.prep_interruptions == 1
    assert sim.prep_q[0] is r0, "Interrupted room must go to FRONT of prep_q"
    assert math.isclose(r0.prep_remaining, 9.0, abs_tol=1e-9), f"Expected 12-4+1=9.0, got {r0.prep_remaining}"
    assert op.task == HINT and sim.stats.hint_wait_sum["low"] == 0.0

    # Now test stage completion cancelling a waiting hint (no wait recorded)
    sim2 = _make_empty_sim(BasePolicy, seed=22)
    op2 = Operator(0, "morning", 420.0, on_shift=True, shift_start=0.0)
    op2.task = BRIEFING  # non-preemptible task
    sim2.ops = [op2]
    g2 = Group(11, 0, 1, 75.0, 4, "experienced", "high", "medium", room_idx=0, arrival=65.0)
    g2.rng = np.random.default_rng(11)
    g2.room = sim2.rooms[0]
    g2.room.status, g2.room.group = "playing", g2
    g2.operator, g2.status, g2.stage, g2.stage_end, g2.timer_ver = op2, IN_GAME, 1, 110.0, 1
    op2.groups.append(g2)

    sim2.t = 105.0
    sim2._hint_request(g2, 1)
    assert len(op2.hint_q) == 1 and g2.pending_hint is not None

    sim2.t = 110.0
    sim2._end_stage(g2, 1)
    assert sim2.stats.hints_cancelled == 1
    assert len(op2.hint_q) == 0 and g2.pending_hint is None
    assert sim2.stats.hint_wait_n["high"] == 0


def test_timeout_during_active_hint():
    """If 60-min timeout occurs during a hint, game ends as loss but operator still finishes hint."""
    sim = _make_empty_sim(BasePolicy, seed=31)
    op = Operator(0, "evening", 750.0, on_shift=True, shift_start=300.0)
    sim.ops = [op]
    g = Group(20, 0, 5, 375.0, 4, "beginner", "low", "easy", room_idx=0, arrival=365.0)
    g.rng = np.random.default_rng(20)
    g.room = sim.rooms[0]
    g.room.status, g.room.group = "playing", g
    g.operator, g.status, g.game_start = op, IN_GAME, 380.0
    g.stage, g.stage_end, g.timer_ver = 2, 460.0, 1
    op.groups.append(g)

    sim.t = 438.0
    sim._create_hint(g, "request")
    sim._start_hint(op, op.hint_q[0])
    sim.t = 440.0
    sim._game_timeout(g, None)
    assert g.status == DONE and g.success is False
    assert op.task == HINT, "Operator must finish active non-preemptible hint"

    sim.t = 442.0
    sim._end_hint(op, None)
    assert op.task == IDLE
    assert math.isclose(sim.stats.busy[HINT], 4.0, abs_tol=1e-9)


def test_official_hours_cutoff_and_early_arrival():
    """Occupancy clips to [10:00, 22:30]; arrivals <10:00 wait; early game starts have 0 delay."""
    st = WeekStats()
    st.record_game(0, "easy", "beginner", True, start=735.0, end=765.0)
    assert math.isclose(st.play[0, 12], 15.0, abs_tol=1e-9)
    assert math.isclose(st.play[0].sum(), 15.0, abs_tol=1e-9)

    # Arrival at -15.0 (09:45) must not start briefing until t=0.0 (10:00)
    sim = _make_empty_sim(BasePolicy, seed=41)
    op = Operator(0, "morning", 420.0)
    sim.ops = [op]
    sim.schedule(0.0, SHIFT_START, op)
    sim.schedule(420.0, SHIFT_END, op)
    e0 = Operator(1, "evening", 750.0)
    sim.ops.append(e0)
    sim.schedule(300.0, SHIFT_START, e0)

    g = Group(30, 0, 0, 0.0, 4, "expert", "high", "easy", room_idx=0, arrival=-15.0)
    g.rng = np.random.default_rng(30)
    g.room = sim.rooms[0]
    g.room.queue.append(g)
    sim.schedule(g.arrival, ARRIVAL, g)

    brief_starts = []
    orig_sb = sim._start_briefing

    def spy_sb(o, grp):
        brief_starts.append(sim.t)
        orig_sb(o, grp)

    sim._start_briefing = spy_sb

    while sim.fel:
        sim.t = sim.fel[0][0]
        while sim.fel and sim.fel[0][0] == sim.t:
            _, k, _, obj, ver = heapq_pop(sim.fel)
            sim.handlers[k](obj, ver)
        sim.dispatch()
    sim._close_day()
    assert brief_starts == [0.0], f"Early group started briefing at {brief_starts} instead of 0.0"

    # Early game before slot 1 (slot_time=75.0) records delay == 0.0
    st2 = WeekStats()
    g2 = Group(31, 0, 1, 75.0, 4, "expert", "high", "easy", room_idx=0, arrival=55.0)
    g2.rng = np.random.default_rng(31)
    DaySimulation(0, [g2], BasePolicy(), np.random.default_rng(42), st2).run()
    assert g2.game_start < 75.0
    assert st2.delay_sum[0, 1] == 0.0


def heapq_pop(h):
    import heapq
    return heapq.heappop(h)


def test_dashboard_generation():
    """Verify interactive HTML dashboard builds cleanly and preserves CRN game counts."""
    from dashboard import build_interactive_dashboard
    with tempfile.TemporaryDirectory() as tmp:
        out_html = Path(tmp) / "dash_test.html"
        p = build_interactive_dashboard(
            week=0, seed=C.SEED, out_path=out_html,
            default_day=5, default_policy="smart", summary_weeks=0,
        )
        assert p.exists() and p.stat().st_size > 20000, "Dashboard HTML missing or too small"
        text = p.read_text(encoding="utf-8")
        m = re.search(r"const DATA = (.*?);\r?\nconst META =", text, re.S)
        assert m is not None, "Could not locate embedded DATA JSON in dashboard HTML"
        payload = json.loads(m.group(1))
        for pol in ("base", "smart"):
            assert len(payload["days"][pol]) == C.DAYS
            for d in range(C.DAYS):
                assert len(payload["days"][pol][d]["snaps"]) >= 5
        for d in range(C.DAYS):
            gb = payload["days"]["base"][d]["snaps"][-1]["k"][1]
            gs = payload["days"]["smart"][d]["snaps"][-1]["k"][1]
            assert gb == gs and gb > 0, f"CRN game count mismatch on day {d}: {gb} vs {gs}"


def run_unit_tests():
    test_1700_simultaneous_shift_end()
    test_1700_immediate_group_handover()
    test_hint_preempts_prep_and_stage_cancels_hint()
    test_timeout_during_active_hint()
    test_official_hours_cutoff_and_early_arrival()
    test_dashboard_generation()
    print("[PASS] All 6 unit-test & dashboard smoke-test groups passed.")


def audit_distributions(n_weeks: int = 50):
    """Verify generated booking demands and group attributes match Tables 2, 3, 4, 7 and arrival N(-10, 10^2)."""
    all_groups = []
    arrival_devs = []
    # Count raw demand by reusing Poisson check indirectly on generated requests?
    # generate_week returns accepted; let's inspect raw requests via generate_week + slot counts or draw directly.
    from bookings import draw_group
    req_counts = {dt: np.zeros(len(C.SLOTS)) for dt in C.DEMAND}
    raw_groups = []
    n_days_dt = Counter(C.DAY_TYPE)
    for w in range(n_weeks):
        rng = np.random.default_rng([C.SEED, w, 0])
        gid = 0
        for d in range(C.DAYS):
            dt = C.DAY_TYPE[d]
            for s, lam in enumerate(C.DEMAND[dt]):
                n = rng.poisson(lam)
                req_counts[dt][s] += n
                for i in range(n):
                    raw_groups.append(draw_group(rng, gid + i, d, s))
                gid += n
        # Also verify accepted arrivals follow N(-10, 10^2)
        days, _, _ = generate_week(np.random.default_rng([C.SEED, w, 0]))
        for day in days:
            for g in day:
                all_groups.append(g)
                arrival_devs.append(g.arrival - (g.slot_time - C.ARRIVE_BEFORE))

    N = len(raw_groups)
    size_c = Counter(g.size for g in raw_groups)
    skill_c = Counter(g.skill for g in raw_groups)
    indep_c = Counter(g.indep for g in raw_groups)
    for sz, exp_p in C.SIZE_P.items():
        obs = size_c[sz] / N
        assert abs(obs - exp_p) < 0.015, f"Size {sz}: obs={obs:.4f}, exp={exp_p}"
    for sk, exp_p in C.SKILL_P.items():
        obs = skill_c[sk] / N
        assert abs(obs - exp_p) < 0.02, f"Skill {sk}: obs={obs:.4f}, exp={exp_p}"
    for ind, exp_p in C.INDEP_P.items():
        obs = indep_c[ind] / N
        assert abs(obs - exp_p) < 0.02, f"Indep {ind}: obs={obs:.4f}, exp={exp_p}"
    for dt, lam_vec in C.DEMAND.items():
        denom = n_weeks * n_days_dt[dt]
        obs_vec = req_counts[dt] / denom
        lam_arr = np.array(lam_vec, float)
        z_scores = np.abs(obs_vec - lam_arr) / np.sqrt(lam_arr / denom)
        max_z = float(np.max(z_scores))
        assert max_z < 3.5, f"Demand mismatch {dt}: max_z={max_z:.2f}, obs={obs_vec}, exp={lam_vec}"

    arr_mean = float(np.mean(arrival_devs))
    arr_sd = float(np.std(arrival_devs, ddof=1))
    assert abs(arr_mean) < 0.4 and abs(arr_sd - 10.0) < 0.4, f"Arrival dev: mean={arr_mean:.2f}, sd={arr_sd:.2f}"
    print(f"[PASS] Input distribution audit passed (N={N} raw requests, {len(all_groups)} accepted, "
          f"arrival offset mean={arr_mean:+.2f}, sd={arr_sd:.2f}).")


def run_invariants(n_weeks: int = C.N_WEEKS):
    """Run all weeks under both policies and assert strict invariants on every event/day/week."""
    week_stats = {p.name: [] for p in (BasePolicy, SmartPolicy)}

    for pcls in (BasePolicy, SmartPolicy):
        phantom_assigns = 0
        zero_prep_ints = 0
        max_game_dur = 0.0
        for w in range(n_weeks):
            brng = np.random.default_rng([C.SEED, w, 0])
            srng = np.random.default_rng([C.SEED, w, 1])
            days, n_req, n_rej = generate_week(brng)
            stats = WeekStats()
            stats.requests, stats.rejected = n_req, n_rej
            for g in (x for d in days for x in d):
                g.rng = np.random.default_rng([C.SEED, w, 2, g.id])

            for day in range(C.DAYS):
                sim = DaySimulation(day, days[day], pcls(), srng, stats)
                orig_assign = sim._assign
                orig_int = sim._interrupt_prep

                def spy_assign(op, task, obj, _orig=orig_assign, _sim=sim):
                    nonlocal phantom_assigns
                    if op.shift == "morning" and _sim.t >= op.planned_end:
                        phantom_assigns += 1
                    _orig(op, task, obj)

                def spy_int(op, _orig=orig_int, _sim=sim):
                    nonlocal zero_prep_ints
                    if _sim.t == op.task_start and _sim.t == op.planned_end:
                        zero_prep_ints += 1
                    _orig(op)

                sim._assign = spy_assign
                sim._interrupt_prep = spy_int
                sim.run()

                for g in days[day]:
                    dur = g.game_end - g.game_start
                    max_game_dur = max(max_game_dur, dur)
                    assert dur <= C.GAME_LIMIT + 1e-9, f"Game {g.id} exceeded 60m: {dur}"
                    assert g.status == DONE

            assert stats.requests == int(stats.games.sum()) + stats.rejected
            assert 0.0 <= sum(stats.busy.values()) <= stats.on_shift + 1e-9
            m = stats.measures()
            occ = m["occ_room_hour"]
            assert np.all((occ >= 0.0) & (occ <= 1.0 + 1e-9)), f"Invalid room occupancy >100%: {occ.max()}"
            week_stats[pcls.name].append(stats)

        assert phantom_assigns == 0, f"{pcls.name}: phantom morning assigns={phantom_assigns}"
        assert zero_prep_ints == 0, f"{pcls.name}: zero-sec prep interruptions={zero_prep_ints}"
        print(f"[PASS] {pcls.__name__} 50-week invariants passed (max_game_dur={max_game_dur:.2f}m, "
              f"phantom_assigns=0, zero_prep_ints=0).")
    return week_stats


def _paired_ci(a: np.ndarray, b: np.ndarray):
    diff = b - a
    valid = ~np.isnan(diff)
    d = diff[valid]
    n = len(d)
    mean_d = float(np.mean(d))
    sd_d = float(np.std(d, ddof=1))
    half = _t_crit(n - 1) * sd_d / math.sqrt(n)
    sig = "*" if (mean_d - half > 0 or mean_d + half < 0) else ""
    return float(np.nanmean(a)), float(np.nanmean(b)), mean_d, half, sig


def print_paired_comparison(week_stats: dict[str, list[WeekStats]]):
    bm = [w.measures() for w in week_stats["base"]]
    sm = [w.measures() for w in week_stats["smart"]]

    rows = [
        ("Utilization - total (%)",      np.array([m["util"][3] * 100 for m in bm]), np.array([m["util"][3] * 100 for m in sm])),
        ("Utilization - briefing (%)",   np.array([m["util"][0] * 100 for m in bm]), np.array([m["util"][0] * 100 for m in sm])),
        ("Utilization - hint (%)",       np.array([m["util"][1] * 100 for m in bm]), np.array([m["util"][1] * 100 for m in sm])),
        ("Utilization - prep (%)",       np.array([m["util"][2] * 100 for m in bm]), np.array([m["util"][2] * 100 for m in sm])),
        ("Avg start delay (min)",        np.array([m["summary"][4] for m in bm]),    np.array([m["summary"][4] for m in sm])),
        ("Delay Fri+Sat avg (min)",      np.array([np.nanmean(m["delay_day"][5:]) for m in bm]), np.array([np.nanmean(m["delay_day"][5:]) for m in sm])),
        ("Delay 21:15 slot (min)",       np.array([m["delay_slot"][9] for m in bm]), np.array([m["delay_slot"][9] for m in sm])),
        ("Hint wait - all (min)",        np.array([m["hint_wait"][3] for m in bm]),  np.array([m["hint_wait"][3] for m in sm])),
        ("Hint wait - low indep (min)",  np.array([m["hint_wait"][0] for m in bm]),  np.array([m["hint_wait"][0] for m in sm])),
        ("Hint wait - med indep (min)",  np.array([m["hint_wait"][1] for m in bm]),  np.array([m["hint_wait"][1] for m in sm])),
        ("Hint wait - high indep (min)", np.array([m["hint_wait"][2] for m in bm]),  np.array([m["hint_wait"][2] for m in sm])),
        ("Success rate (%)",             np.array([m["summary"][3] * 100 for m in bm]), np.array([m["summary"][3] * 100 for m in sm])),
        ("Prep interruptions / day",     np.array([m["summary"][7] for m in bm]),    np.array([m["summary"][7] for m in sm])),
        ("Overtime / day (min)",         np.array([m["summary"][8] for m in bm]),    np.array([m["summary"][8] for m in sm])),
    ]

    print("\n=== PAIRED CRN COMPARISON (50 WEEKS, 95% Student-t CI) ===")
    print(f"{'Metric':<30} {'Base':>9} {'Smart':>9} {'Diff (S-B)':>11} {'95% CI (+/-)':>13} {'Sig'}")
    print("-" * 80)
    for label, a, b in rows:
        ma, mb, md, hw, sig = _paired_ci(a, b)
        print(f"{label:<30} {ma:9.3f} {mb:9.3f} {md:+11.3f} {hw:13.3f}  {sig}")


if __name__ == "__main__":
    run_unit_tests()
    audit_distributions(C.N_WEEKS)
    ws = run_invariants(C.N_WEEKS)
    print_paired_comparison(ws)
