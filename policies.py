"""
Task-allocation policies: decide which free operator does which briefing / room prep.

Hints are NOT decided here: by the spec only the responsible operator may give a hint,
and a hint always pre-empts room preparation, so the simulation handles hints itself
before asking the policy. A policy only sees operators that are free.

Interface: choose(sim) -> ("brief", operator, group) | ("prep", operator, room) | None.
The simulation calls choose() repeatedly until it returns None.
"""
from __future__ import annotations

import math

import config as C
from entities import BOOKED, READY


def _random_min(rng, items, key):
    """Item with the minimal key; ties broken at random."""
    best = min(key(x) for x in items)
    ties = [x for x in items if key(x) == best]
    return ties[rng.integers(len(ties))]


class BasePolicy:
    """Spec base policy.

    Briefings of waiting groups come before room preparation. A briefing goes to the
    free operator responsible for the fewest groups (ties at random). If no briefing
    is waiting, a random free operator prepares the first room in the prep queue.
    """
    name = "base"

    def choose(self, sim):
        free = sim.free_operators()
        if not free:
            return None
        groups = sim.briefable_groups()
        if groups:
            op = _random_min(sim.rng, free, key=lambda o: len(o.groups))
            return ("brief", op, groups[0])
        if sim.prep_q:
            return ("prep", free[sim.rng.integers(len(free))], sim.prep_q[0])
        return None


class SmartPolicy:
    """Alternative policy (ours).

    1. Task order by urgency instead of "briefings always first":
       P1  briefing of a group whose room is READY      -> the game can start right after it
       P2  prep of a room whose next group has arrived or whose slot is close
           (slot - now <= remaining prep + URGENT_SLACK) -> otherwise the game is delayed
       P3  any other briefing (its room is still being prepared)
       P4  any other prep, earliest next booked slot first; rooms with no more
           bookings today come last (end-of-day prep).
    2. Operator choice by weighted load instead of group count: a low-independence group
       asks for more hints than a high one, so it weighs more (HINT_WEIGHT).
       - briefing: the free operator with the lowest load. (HANDOVER_WINDOW can keep new groups
         away from operators whose shift ends soon; it is off (0) because tests showed it
         lowers the success rate: -0.68% vs. -0.03% without it, over 50 weeks.)
       - prep: the free operator with the lowest load, so preps are interrupted less often
         by hints (each interruption costs +1 minute).
    """
    name = "smart"
    URGENT_SLACK = 10
    HANDOVER_WINDOW = 0       # minutes; 0 = rule off (60 was tested, see docstring)
    # roughly proportional to the expected hint demand of a group per Table 7
    HINT_WEIGHT = {"low": 1.5, "medium": 1.0, "high": 0.6}

    def load(self, op):
        return sum(self.HINT_WEIGHT[g.indep] for g in op.groups) + len(op.hint_q)

    def _brief_op(self, sim, free):
        def key(o):
            ends_soon = o.planned_end < C.CLOSE and o.planned_end - sim.t < self.HANDOVER_WINDOW
            return (ends_soon, round(self.load(o), 6))
        return _random_min(sim.rng, free, key)

    def _prep_op(self, sim, free):
        return _random_min(sim.rng, free, key=lambda o: round(self.load(o), 6))

    def _prep_deadline(self, room):
        nxt = room.next_group()
        return nxt.slot_time if nxt is not None else math.inf

    def _prep_urgent(self, sim, room):
        nxt = room.next_group()
        if nxt is None:
            return False
        arrived = nxt.status != BOOKED
        return arrived or nxt.slot_time - sim.t <= room.prep_remaining + self.URGENT_SLACK

    def choose(self, sim):
        free = sim.free_operators()
        if not free:
            return None
        groups = sim.briefable_groups()

        ready = [g for g in groups if g.room.status == READY]
        if ready:                                                        # P1
            return ("brief", self._brief_op(sim, free), ready[0])

        urgent = [r for r in sim.prep_q if self._prep_urgent(sim, r)]
        if urgent:                                                       # P2
            room = min(urgent, key=self._prep_deadline)
            return ("prep", self._prep_op(sim, free), room)

        if groups:                                                       # P3
            return ("brief", self._brief_op(sim, free), groups[0])

        if sim.prep_q:                                                   # P4
            room = min(sim.prep_q, key=self._prep_deadline)              # stable: FIFO on ties
            return ("prep", self._prep_op(sim, free), room)
        return None


POLICIES = {p.name: p for p in (BasePolicy, SmartPolicy)}
