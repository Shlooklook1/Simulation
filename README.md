# Escape-room complex simulation ("עניין של זמן") — Simulation course project, part A

Discrete-event simulation (Python) of the escape-room complex: weekly bookings, briefings,
3-stage games with hints, room preparation and two operator shifts, under two
task-allocation policies.

## Run

```bash
pip3 install -r requirements.txt
python3 run.py                          # 50 weeks x 2 policies -> results/*.csv + results/figures/*.png
python3 run.py --weeks 5 --no-plots     # quick check
python3 dashboard.py --policy smart --week 0 --day 5   # bonus: dashboard of one day (0=Sun..6=Sat)
```

The full run takes a few seconds.

### Live Simulation viewer (animated replay)

```bash
python3 export_replay.py --week 0      # exact event-level replay of both policies -> viewer/data/replay.js
open viewer/index.html                 # or open it from the dashboard's "Live Simulation" tab
python3 tests/test_replay.py           # replay is identical to the model, state rebuilds exactly
cd tests/e2e && npm install && npx playwright test   # browser tests of the viewer and tools
```

A bird's-eye, pixel-art replay of one simulated day (960 x 576 world), with Base and Smart
compared on the same bookings: side by side on large monitors, or one at a time with a
Base | Smart switch (T) on laptops. It replays the Python events; nothing is re-simulated in the browser.
`tools/asset-preview.html` checks sprite strips; `ART_ASSET_GUIDE.md` is the artist's guide.

**Artwork: made by people, nothing AI-generated.** The project's author drew the
operators, the visitors and the state icons by hand, collected the pixel-art asset packs and designed the rooms
from them, prop by prop, in Layout Studio (`assets/floorplan/layout.json`). The packs in
`assets/pixel-assets/` were made by other artists (Pixel Crawler, P_P Free RPG Tileset,
2D Pixel Dungeon, TopDownHouse, Modern tiles, Pixel Art Top Down), each under its own licence.
Each group is drawn as two people, whatever its size; its badge gives the real size.

## Files

| File | Contents |
|---|---|
| `config.py` | All input tables of the spec (Tables 1–7) and model constants |
| `entities.py` | `Group`, `Room`, `Operator`, `HintRequest` and their states |
| `bookings.py` | Pre-simulation: Poisson booking requests per slot, group attributes, assignment to rooms |
| `simulation.py` | `DaySimulation`: FEL, main loop, event handlers, `dispatch()`; `simulate_week()` |
| `policies.py` | `BasePolicy` (spec) and `SmartPolicy` (ours) |
| `stats.py` | Accumulators for the 5 measures, per-week measures, mean + 95% CI over weeks |
| `run.py` | Runs the experiment and prints / saves the tables |
| `plots.py` | Figures for the report |
| `dashboard.py` | Bonus: day timeline of rooms and operators, queues and running KPIs |
| `export_replay.py` | Event-level replay export for the Live Simulation viewer (read-only subclass of `DaySimulation`) |
| `viewer/` | Live Simulation viewer: `config/layout.js` (floor plan positions), `js/` (replay, motion, rendering) |
| `assets/` | Artwork for the viewer + `manifest.js` (sprite states, fps, anchors, fallbacks) |
| `tools/asset-preview.html` | Artist tool: preview and check a sprite strip at game scale |
| `tests/` | `test_replay.py` (Python) and `e2e/` (Playwright) for the viewer |

## Model in short

- **Time**: minutes, each day on its own clock (0 = 10:00, 750 = 22:30). Each week is one
  replication; days are simulated one after the other (rooms start every day ready).
- **Events**: `Arrival`, `ShiftStart`, `ShiftEnd`, `EndBriefing`, `EndStage`, `GameTimeout`,
  `HintRequest`, `OfferCheck`, `EndHint`, `EndPrep`. After every event `dispatch()` runs:
  first hints (fixed rules), then the policy assigns briefings / preparations to free operators.
- **Cancelling events**: events carry a version number; when an event becomes obsolete the
  group / room bumps its version and the event is ignored when popped.
- **Common random numbers**: bookings and each group's behaviour (solve times, hint request
  times, accepting offers) come from random streams that do not depend on the policy, so both
  policies face exactly the same groups.

## Modelling assumptions made in the code

These extend the team's working assumptions document:

1. A group can be briefed only when it is the next booking of its room and the room is not
   still occupied by the previous group (it may be in preparation; then the game starts when
   both the briefing and the preparation are done).
2. An early group can start before its slot; delay = max(0, game start − booked slot).
3. The operator who briefs a group is responsible for it from the start of the briefing.
4. While a hint is given the group does not progress; the 60-minute clock keeps running.
   If the game times out during a hint, the game ends and the operator still finishes the
   hint (hints cannot be interrupted).
5. A hint request waits if the responsible operator is briefing or giving another hint; it
   interrupts room preparation. Requests of one operator are served FIFO by creation time.
6. An interrupted preparation returns to the front of the prep queue with +1 minute.
7. At 17:00 a morning operator finishes a briefing / hint before leaving; a preparation is
   interrupted. Immediately at 17:00 the operator's groups (with their waiting hint requests and their original
   request times) move one by one to the evening operator with the fewest groups.
8. The evening shift stays after 22:30 until all games are over and all rooms are prepared.
   That time counts in utilization (numerator and denominator); room occupancy counts only
   official hours (10:00–22:30).
9. Events at the same time are handled in this order: end of hint, end of briefing, end of
   preparation, end of stage, game timeout, hint request, offer check, shift end, shift
   start, arrival. Free operators get new tasks only after all events of that moment are
   handled (e.g. all morning shifts end at 17:00 before anything is assigned).

## Policies

- **Base** (spec): briefings before preparation; briefing to the free operator with the fewest
  groups (random tie); otherwise a random free operator prepares the first room in the queue.
- **Smart** (ours): tasks by urgency — (1) briefings whose room is ready, (2) preparation of a
  room whose next group has arrived or whose slot is close, (3) other briefings, (4) other
  preparations by earliest next slot. Operators are chosen by a load weighted by the
  independence of their groups (low-independence groups ask for more hints). A rule that sent
  new groups to evening operators before 17:00 was tested and switched off
  (`HANDOVER_WINDOW = 0`): it lowered the success rate by 0.7%.

## Packages

Python 3.10+, `numpy`, `pandas`, `matplotlib` (see `requirements.txt`).
