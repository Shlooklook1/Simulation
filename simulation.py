"""
Event-driven simulation of one operating day of the escape-room complex.

Main loop: pop the next event from the future event list (FEL), advance the clock,
run the event's handler, then call dispatch() to give free operators new tasks.
The day ends when the FEL is empty: every game is over and every room is prepared
for the next day (evening operators stay after 22:30 if needed).

Cancelling events: instead of searching the FEL, events carry a version number.
Groups and rooms bump their version when an event of theirs becomes obsolete
(a hint freezes the stage, a preparation is interrupted, a game ends...). A popped
event whose version is no longer current is ignored.
"""
from __future__ import annotations

import heapq
import itertools
from collections import deque

import numpy as np

import config as C
from entities import (
    BRIEFED, BRIEFING, DONE, HINT, IDLE, IN_BRIEFING, IN_GAME, NEEDS_PREP, PLAYING, PREP,
    PREPPING, READY, WAITING, Group, HintRequest, Operator, Room,
)
from stats import WeekStats

# Event types. The number is also the tie-break order for events at the same time:
# tasks that free an operator first, then game progress, then shifts and new arrivals.
(END_HINT, END_BRIEFING, END_PREP, END_STAGE, GAME_TIMEOUT,
 HINT_REQUEST, OFFER_CHECK, SHIFT_END, SHIFT_START, ARRIVAL) = range(10)


class DaySimulation:
    def __init__(self, day: int, groups: list[Group], policy, rng: np.random.Generator,
                 stats: WeekStats, trace=None):
        self.day = day
        self.groups = groups
        self.policy = policy
        self.rng = rng
        self.stats = stats
        self.trace = trace                      # optional Trace for the dashboard

        self.t = 0.0
        self.last_work = 0.0                    # end of the last real activity of the day
        self.fel: list = []
        self._seq = itertools.count()           # unique tie-breaker inside the heap

        self.rooms = [Room(i, *spec) for i, spec in enumerate(C.ROOMS)]
        self.ops: list[Operator] = []
        self.brief_q: list[Group] = []          # arrived groups waiting for a briefing (FIFO)
        self.prep_q: deque[Room] = deque()      # rooms waiting for preparation (FIFO)

        self.handlers = {
            END_HINT: self._end_hint, END_BRIEFING: self._end_briefing,
            END_PREP: self._end_prep, END_STAGE: self._end_stage,
            GAME_TIMEOUT: self._game_timeout, HINT_REQUEST: self._hint_request,
            OFFER_CHECK: self._offer_check, SHIFT_END: self._shift_end,
            SHIFT_START: self._shift_start, ARRIVAL: self._arrival,
        }

    # ==================================================================
    # FEL and main loop
    # ==================================================================
    def schedule(self, t: float, kind: int, obj, ver: int | None = None):
        heapq.heappush(self.fel, (t, kind, next(self._seq), obj, ver))

    def run(self):
        self._init_day()
        while self.fel:
            self.t = self.fel[0][0]
            while self.fel and self.fel[0][0] == self.t:
                _, kind, _, obj, ver = heapq.heappop(self.fel)
                self.handlers[kind](obj, ver)
            self.dispatch()
            if self.trace is not None:
                self.trace.snapshot(self)
        self._close_day()

    def _init_day(self):
        # bookings: every room keeps its groups in slot order
        for g in sorted(self.groups, key=lambda g: g.slot_time):
            g.room = self.rooms[g.room_idx]
            g.room.queue.append(g)
            self.schedule(g.arrival, ARRIVAL, g)
        # operators and shift events
        op_id = itertools.count()
        for shift, n in C.OPERATORS[C.DAY_TYPE[self.day]].items():
            start, end = C.SHIFTS[shift]
            for _ in range(n):
                op = Operator(next(op_id), shift, planned_end=end)
                self.ops.append(op)
                self.schedule(start, SHIFT_START, op)
                if end < C.CLOSE:          # the last shift stays until the day is closed
                    self.schedule(end, SHIFT_END, op)

    def _close_day(self):
        end = max(C.CLOSE, self.last_work)
        if self.trace is not None:
            self.trace.close_day(self, end)
        for op in self.ops:
            if op.on_shift:
                self.stats.on_shift += end - op.shift_start
        self.stats.overtime += end - C.CLOSE
        assert all(g.status == DONE for g in self.groups), "day ended with unfinished games"
        assert all(r.status == READY for r in self.rooms), "day ended with unprepared rooms"

    # ==================================================================
    # Task allocation
    # ==================================================================
    def dispatch(self):
        # 1. Hints (fixed rules, same for every policy): only the responsible operator may
        #    give the hint; it interrupts room preparation but never a briefing or a hint.
        for op in self.ops:
            if op.on_shift and not op.leaving and op.hint_q and op.task in (IDLE, PREP):
                if op.task == PREP:
                    self._interrupt_prep(op)
                self._start_hint(op, op.hint_q[0])
        # 2. Briefings and room preparation: decided by the policy
        while (choice := self.policy.choose(self)) is not None:
            kind, op, obj = choice
            if kind == "brief":
                self._start_briefing(op, obj)
            else:
                self._start_prep(op, obj)

    # helpers for policies
    def free_operators(self) -> list[Operator]:
        return [o for o in self.ops if o.available]

    def briefable_groups(self) -> list[Group]:
        """Arrived groups (FIFO) that may be briefed now: the group is next in line for
        its room and the room is not occupied by the previous group."""
        return [g for g in self.brief_q
                if g.room.next_group() is g and g.room.status != PLAYING]

    def _assign(self, op: Operator, task: str, obj):
        op.task, op.task_obj, op.task_start = task, obj, self.t

    def _free(self, op: Operator):
        """End the operator's current task and book its duration."""
        self.stats.record_busy(op.task, self.t - op.task_start)
        if self.trace is not None:
            self.trace.task(op, self.t)
        op.task, op.task_obj = IDLE, None
        self.last_work = max(self.last_work, self.t)

    # ==================================================================
    # Arrivals, briefing, game start
    # ==================================================================
    def _arrival(self, g: Group, _):
        g.status = WAITING
        self.brief_q.append(g)

    def _start_briefing(self, op: Operator, g: Group):
        self.brief_q.remove(g)
        g.status = IN_BRIEFING
        g.operator = op                      # responsible from now until the game ends
        op.groups.append(g)
        self._assign(op, BRIEFING, g)
        self.schedule(self.t + self.rng.uniform(*C.BRIEF_RANGE), END_BRIEFING, op)

    def _end_briefing(self, op: Operator, _):
        g = op.task_obj
        self._free(op)
        g.status = BRIEFED
        if g.room.status == READY:
            self._start_game(g)
        else:
            g.room.waiting = g               # starts when the preparation is done
        if op.leaving:
            self._leave(op)

    def _start_game(self, g: Group):
        room = g.room
        room.queue.popleft()
        room.status, room.group, room.waiting = PLAYING, g, None
        g.status, g.game_start = IN_GAME, self.t
        self.stats.record_delay(self.day, g.slot_idx, max(0.0, self.t - g.slot_time))
        self.schedule(self.t + C.GAME_LIMIT, GAME_TIMEOUT, g)
        self._start_stage(g, 1)

    # ==================================================================
    # Stages and end of game
    # ==================================================================
    def _start_stage(self, g: Group, stage: int):
        g.stage = stage
        mean = C.STAGE_MEAN[(g.room.difficulty, g.skill)][stage - 1]
        g.remaining = g.rng.uniform(*C.SOLVE_SPREAD) * mean * C.SIZE_F[g.size]
        self._resume_stage(g)

    def _resume_stage(self, g: Group):
        """(Re)schedule the stage end from g.remaining and restart both hint timers."""
        g.timer_ver += 1
        g.stage_end = self.t + g.remaining
        self.schedule(g.stage_end, END_STAGE, g, g.timer_ver)
        lo, hi = C.REQUEST_RANGE[g.indep]
        self.schedule(self.t + g.rng.uniform(lo, hi), HINT_REQUEST, g, g.timer_ver)
        self.schedule(self.t + C.OFFER_AFTER[g.stage - 1], OFFER_CHECK, g, g.timer_ver)

    def _end_stage(self, g: Group, ver):
        if ver != g.timer_ver or g.status != IN_GAME:
            return
        self._cancel_pending_hint(g)
        if g.stage < 3:
            self._start_stage(g, g.stage + 1)
        else:
            self._end_game(g, success=True)

    def _game_timeout(self, g: Group, _):
        if g.status == IN_GAME:
            self._end_game(g, success=False)

    def _end_game(self, g: Group, success: bool):
        self._cancel_pending_hint(g)          # a hint already being given still finishes
        g.timer_ver += 1                      # invalidates EndStage / hint timers
        g.status, g.success, g.game_end = DONE, success, self.t
        g.operator.groups.remove(g)
        room = g.room
        room.status, room.group = NEEDS_PREP, None
        room.prep_remaining = self.rng.uniform(*C.PREP_RANGE)
        self.prep_q.append(room)
        self.stats.record_game(room.idx, room.difficulty, g.skill, success, g.game_start, self.t)
        self.last_work = max(self.last_work, self.t)
        if self.trace is not None:
            self.trace.game(g)

    # ==================================================================
    # Hints
    # ==================================================================
    def _hint_request(self, g: Group, ver):
        if ver != g.timer_ver or g.status != IN_GAME or g.pending_hint is not None:
            return
        self._create_hint(g, "request")

    def _offer_check(self, g: Group, ver):
        if ver != g.timer_ver or g.status != IN_GAME or g.pending_hint is not None:
            return
        if g.rng.random() < C.ACCEPT_P[g.indep]:
            self._create_hint(g, "offer")
        else:
            self.schedule(self.t + C.REOFFER, OFFER_CHECK, g, ver)

    def _create_hint(self, g: Group, source: str):
        req = HintRequest(g, self.t, source)
        g.pending_hint = req
        g.operator.hint_q.append(req)
        self.stats.hint_requests += 1

    def _cancel_pending_hint(self, g: Group):
        """The stage/game ended before the hint started: the request is dropped."""
        req = g.pending_hint
        if req is None or g.in_hint:
            return
        g.operator.hint_q.remove(req)
        g.pending_hint = None
        self.stats.hints_cancelled += 1

    def _start_hint(self, op: Operator, req: HintRequest):
        op.hint_q.remove(req)
        g = req.group
        self.stats.record_hint_wait(g.indep, self.t - req.created)
        # the group stops progressing while the hint is explained (the 60-min clock runs on)
        g.in_hint = True
        g.remaining = g.stage_end - self.t
        g.timer_ver += 1                      # freezes EndStage and the hint timers
        self._assign(op, HINT, g)
        self.schedule(self.t + self.rng.triangular(*C.HINT_TRI), END_HINT, op)

    def _end_hint(self, op: Operator, _):
        g = op.task_obj
        self._free(op)
        g.in_hint, g.pending_hint = False, None
        if g.status == IN_GAME:               # the game may have timed out during the hint
            g.remaining *= C.HINT_SPEEDUP
            self._resume_stage(g)
        if op.leaving:
            self._leave(op)

    # ==================================================================
    # Room preparation
    # ==================================================================
    def _start_prep(self, op: Operator, room: Room):
        self.prep_q.remove(room)
        room.status, room.prep_op, room.prep_start = PREPPING, op, self.t
        room.prep_ver += 1
        self._assign(op, PREP, room)
        self.schedule(self.t + room.prep_remaining, END_PREP, room, room.prep_ver)

    def _interrupt_prep(self, op: Operator):
        """Stop a preparation; it goes back to the front of the queue with +1 minute."""
        room = op.task_obj
        room.prep_remaining += C.PREP_RESUME_PENALTY - (self.t - room.prep_start)
        room.prep_ver += 1                    # invalidates the scheduled EndPrep
        room.status, room.prep_op = NEEDS_PREP, None
        self.prep_q.appendleft(room)
        self._free(op)
        self.stats.prep_interruptions += 1

    def _end_prep(self, room: Room, ver):
        if ver != room.prep_ver:
            return
        self._free(room.prep_op)
        room.status, room.prep_op, room.prep_remaining = READY, None, 0.0
        if room.waiting is not None:
            self._start_game(room.waiting)

    # ==================================================================
    # Shifts
    # ==================================================================
    def _shift_start(self, op: Operator, _):
        op.on_shift, op.shift_start = True, self.t

    def _staying_operators(self, op: Operator) -> list[Operator]:
        return [o for o in self.ops
                if o.on_shift and not o.leaving and o is not op and o.planned_end > self.t]

    def _transfer_all_groups(self, op: Operator, staying: list[Operator]):
        """Hand the operator's groups (and their waiting hint requests) one by one to the
        staying operator with the fewest groups (ties at random)."""
        for g in list(op.groups):
            fewest = min(len(o.groups) for o in staying)
            ties = [o for o in staying if len(o.groups) == fewest]
            self._transfer(g, op, ties[self.rng.integers(len(ties))])

    def _shift_end(self, op: Operator, _):
        staying = self._staying_operators(op)
        if not staying:                        # nobody to take over: stay on
            op.leaving = False
            return
        # Hand over active groups & waiting hint requests immediately at shift end (Assumption 8.4)
        self._transfer_all_groups(op, staying)
        if op.task in (BRIEFING, HINT):        # not interruptible: finish current task then leave
            op.leaving = True
            return
        if op.task == PREP:
            self._interrupt_prep(op)
        self._leave(op)

    def _leave(self, op: Operator):
        """Go off shift (re-checking group handover in case another group remained)."""
        if op.groups:
            staying = self._staying_operators(op)
            if not staying:
                op.leaving = False
                return
            self._transfer_all_groups(op, staying)
        op.on_shift, op.leaving = False, False
        self.stats.on_shift += self.t - op.shift_start

    def _transfer(self, g: Group, old: Operator, new: Operator):
        old.groups.remove(g)
        new.groups.append(g)
        g.operator = new
        moved = [r for r in old.hint_q if r.group is g]
        for r in moved:
            old.hint_q.remove(r)
        new.hint_q.extend(moved)
        new.hint_q.sort(key=lambda r: r.created)    # keep FIFO by creation time


def simulate_week(week: int, policy_cls, seed: int = C.SEED, trace_day: int | None = None,
                  trace=None) -> WeekStats:
    """One replication = one week.

    Common random numbers: the bookings and every group's own behaviour (solve times,
    hint request times, accepting offers) come from streams that do not depend on the
    policy, so both policies face exactly the same groups. Task durations and random
    tie-breaks use the simulation stream."""
    from bookings import generate_week
    booking_rng = np.random.default_rng([seed, week, 0])
    sim_rng = np.random.default_rng([seed, week, 1])
    days, n_requests, n_rejected = generate_week(booking_rng)
    stats = WeekStats()
    stats.requests, stats.rejected = n_requests, n_rejected
    for g in (g for day in days for g in day):
        g.rng = np.random.default_rng([seed, week, 2, g.id])
    for day in range(C.DAYS):
        tr = trace if day == trace_day else None
        DaySimulation(day, days[day], policy_cls(), sim_rng, stats, tr).run()
    return stats
