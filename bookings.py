"""
Pre-simulation step: generate the week's booking requests and assign them to rooms.

For every (day, slot): number of requests ~ Poisson(DEMAND), each request gets a
size, skill, independence and preferred difficulty. Requests of a slot are processed
in random order. A request goes to a free room that fits the group size, preferring
the preferred difficulty (random among equals). If no free room fits the size, the
request is rejected. Accepted groups get an actual arrival time.
"""
from __future__ import annotations

import numpy as np

import config as C
from entities import Group

_SIZES = list(C.SIZE_P)
_SIZE_P = list(C.SIZE_P.values())
_SKILLS = list(C.SKILL_P)
_SKILL_P = list(C.SKILL_P.values())
_INDEPS = list(C.INDEP_P)
_INDEP_P = list(C.INDEP_P.values())


def _pick(rng: np.random.Generator, items: list, probs: list):
    return items[rng.choice(len(items), p=probs)]


def draw_group(rng: np.random.Generator, gid: int, day: int, slot_idx: int) -> Group:
    skill = _pick(rng, _SKILLS, _SKILL_P)
    prefs = C.PREF_P[skill]
    return Group(
        id=gid, day=day, slot_idx=slot_idx, slot_time=C.SLOTS[slot_idx],
        size=_pick(rng, _SIZES, _SIZE_P),
        skill=skill,
        indep=_pick(rng, _INDEPS, _INDEP_P),
        pref=_pick(rng, list(prefs), list(prefs.values())),
    )


def assign_slot(rng: np.random.Generator, requests: list[Group]) -> list[Group]:
    """Assign the requests of one slot to rooms. Returns the accepted groups."""
    free = list(range(len(C.ROOMS)))
    accepted = []
    for g in requests:                      # already in random (independent) order
        fits = [r for r in free if C.ROOMS[r][2] <= g.size <= C.ROOMS[r][3]]
        if not fits:
            continue                        # rejected
        preferred = [r for r in fits if C.ROOMS[r][1] == g.pref]
        candidates = preferred or fits
        g.room_idx = candidates[rng.integers(len(candidates))]
        free.remove(g.room_idx)
        accepted.append(g)
    return accepted


def generate_week(rng: np.random.Generator) -> tuple[list[list[Group]], int, int]:
    """Returns (groups per day, number of requests, number of rejected requests)."""
    days, n_requests, n_rejected, gid = [], 0, 0, 0
    for day in range(C.DAYS):
        lambdas = C.DEMAND[C.DAY_TYPE[day]]
        day_groups = []
        for s in range(len(C.SLOTS)):
            n = rng.poisson(lambdas[s])
            requests = [draw_group(rng, gid + i, day, s) for i in range(n)]
            gid += n
            accepted = assign_slot(rng, requests)
            n_requests += n
            n_rejected += n - len(accepted)
            for g in accepted:
                g.arrival = g.slot_time - C.ARRIVE_BEFORE + rng.normal(0, C.ARRIVAL_SD)
            day_groups.extend(accepted)
        days.append(day_groups)
    return days, n_requests, n_rejected
