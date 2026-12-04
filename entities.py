"""
Entities of the model: groups, rooms, operators and hint requests.

All dataclasses use eq=False so objects compare by identity (two groups with the
same attributes are still different groups) and can be used in sets / `is` checks.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

# Operator task states
IDLE, BRIEFING, HINT, PREP = "idle", "briefing", "hint", "prep"
TASK_TYPES = (BRIEFING, HINT, PREP)

# Room states
READY, PLAYING, NEEDS_PREP, PREPPING = "ready", "playing", "needs_prep", "prepping"

# Group states
BOOKED, WAITING, IN_BRIEFING, BRIEFED, IN_GAME, DONE = (
    "booked", "waiting", "in_briefing", "briefed", "in_game", "done")


@dataclass(eq=False)
class HintRequest:
    group: Group
    created: float          # time the request was created (own request or accepted offer)
    source: str             # "request" or "offer"


@dataclass(eq=False)
class Group:
    # --- fixed attributes, drawn when the booking request is generated ---
    id: int
    day: int
    slot_idx: int
    slot_time: float        # booked game time (minutes from 10:00)
    size: int
    skill: str
    indep: str
    pref: str               # preferred difficulty
    room_idx: int = -1      # assigned room (index into config.ROOMS)
    arrival: float = 0.0    # actual arrival time
    rng: object = None      # the group's own random stream (solve times, hint behaviour)

    # --- dynamic state, changed by the simulation ---
    room: Room | None = None
    status: str = BOOKED
    operator: Operator | None = None   # responsible operator (from briefing start)
    stage: int = 0                     # 1..3 while playing
    stage_end: float = 0.0             # when the current stage ends if nothing changes
    remaining: float = 0.0             # remaining solve time, frozen while a hint is given
    in_hint: bool = False              # a hint is being given right now
    pending_hint: HintRequest | None = None
    timer_ver: int = 0                 # bumped to invalidate EndStage / hint timers in the FEL
    game_start: float | None = None
    game_end: float | None = None
    success: bool | None = None


@dataclass(eq=False)
class Room:
    idx: int
    name: str
    difficulty: str
    min_p: int
    max_p: int
    status: str = READY
    queue: deque = field(default_factory=deque)  # today's bookings not yet started, by slot
    group: Group | None = None                   # group currently playing
    waiting: Group | None = None                 # briefed group waiting for the room to be ready
    prep_remaining: float = 0.0                  # preparation work left (minutes)
    prep_start: float = 0.0                      # start of the current preparation segment
    prep_op: Operator | None = None
    prep_ver: int = 0                            # bumped to invalidate EndPrep after interruption

    def next_group(self) -> Group | None:
        return self.queue[0] if self.queue else None


@dataclass(eq=False)
class Operator:
    id: int
    shift: str              # "morning" / "evening"
    planned_end: float      # official end of the shift
    on_shift: bool = False
    leaving: bool = False   # shift is over, finishing a briefing/hint before leaving
    shift_start: float = 0.0
    task: str = IDLE
    task_obj: object = None
    task_start: float = 0.0
    groups: list = field(default_factory=list)   # groups this operator is responsible for
    hint_q: list = field(default_factory=list)   # waiting HintRequests, FIFO by creation time

    @property
    def available(self) -> bool:
        """Free for a new task: on shift, not leaving, and not doing a task."""
        return self.on_shift and not self.leaving and self.task == IDLE
