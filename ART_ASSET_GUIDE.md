# Art Asset Guide: Live Simulation viewer

This guide covers everything you need to draw the escape-room building and its people in
Procreate and drop them into the viewer. Nothing you draw changes the simulation. The
viewer replays the Python results and only decides what each moment looks like.

- **Viewer:** `viewer/index.html` (open it in a browser, no server needed)
- **Asset Preview tool:** `tools/asset-preview.html` (check a sprite strip before using it)
- **Your files go in:** `assets/` (see the checklist at the end)
- **Settings you may edit:** `assets/manifest.js` (sprites) and `viewer/config/layout.js` (positions)

Until a file exists, the viewer draws a plain, blocky placeholder in its place. You can
replace things one at a time, in any order.

---

## 1. Sizes at a glance

| What | Size (px) | Notes |
|---|---|---|
| World / floor plan | **640 × 384** | 40 × 24 tiles of 16 px. Shown at 2×, 3×… (whole numbers only, so pixels stay square) |
| Tile grid | **16 × 16** | Walls, doors and furniture line up best on this grid |
| Character frame | **32 × 32** | The figure itself is about **12–16 wide × 22–28 tall** inside the frame |
| Character anchor | **(16, 31)** | The pixel that stands on the floor: bottom centre, between the feet |
| Indicator frame | **16 × 16** | Little icons above heads and rooms. Anchor: bottom centre (8, 16) |
| Effect frame | **32 × 32** | One-shot pops (task started, room ready…). Anchor: centre (16, 16) |
| Room overlay | **room size** | Bank, Mansion, Prison: **192 × 128**. Lab, Gauss: **160 × 160** |
| Furniture | any | Anchor defaults to bottom centre; set it in `layout.js` if needed |

The placeholder people are 24 px tall and the placeholder doorways are 20 px wide. Use them
as a sense of scale.

## 2. Setting up Procreate

**Draw at the real pixel size.** A 32 × 32 character is drawn on a canvas that is 32 px tall,
not scaled down later. Scaling down blurs pixel art, and the viewer expects the exact sizes above.

1. **New canvas:** *Custom size*, set to pixels.
   - One animation strip: width = frames × 32, height = 32 (e.g. 4 frames = 128 × 32).
   - Floor plan: 640 × 384.
   - DPI does not matter; only the pixel size does.
2. **Grid:** *Actions → Canvas → Drawing Guide → Edit*, 2D Grid. Use grid size **32 px**
   for character strips, so each square is one frame. Use **16 px** for the floor plan.
3. **Brush:** a hard, 1 px brush with no texture and no pressure softening. Any brush that
   leaves soft, half-transparent edge pixels will be flagged by the Asset Preview tool
   ("Soft pixels").
4. **Moving and copying frames:** in the Transform toolbar choose **Nearest Neighbour**
   interpolation, and turn on snapping, so a copied frame lands on whole pixels.
   (Bilinear or Bicubic interpolation smears pixels.)
5. **Background:** hide the background layer so the PNG keeps its transparency.
6. **Animating:** Animation Assist with onion skins is handy for drawing the motion. The
   viewer needs the frames **side by side on one canvas**, so place each finished frame in
   its own 32 px square, left to right.

**Export:** *Actions → Share → PNG*, at the canvas size, with no resizing. Do not use JPEG, which
has no transparency and blurs pixels. Colours are read as sRGB.

## 3. Sprite strips and frame order

```
walk_down.png  (4 frames = 128 x 32)

 frame 1    frame 2    frame 3    frame 4
+--------+ +--------+ +--------+ +--------+
|  o     | |  o     | |  o     | |  o     |
| /|\    | | /|\    | | /|\    | | /|\    |
| / \    | |  |\    | | / \    | | /|     |
+---x----+ +---x----+ +---x----+ +---x----+
    ^ anchor (16, 31) in every frame
```

- One PNG per animation. Frames run **left to right**, frame 1 at the far left.
- Every frame is exactly 32 × 32. **The number of frames is read from the image width**, so
  you can add or remove frames without editing anything.
- Keep the feet on the same row in every frame (row 31 by default), unless the motion is a
  hop. The preview tool draws this line for you.
- Loops: the last frame should flow back into the first. Walk cycles usually start on a
  contact pose (a foot touching down).
- One row only: the viewer reads the top row of each file. (The preview tool can look at
  other rows of a bigger sheet, but cut them into separate files for the viewer.)

## 4. Characters: states, when they show, and what is required

Characters are drawn **facing down (towards the viewer)** unless the state is a direction.

| State file | Who | Shown when | Need | Suggested frames · fps |
|---|---|---|---|---|
| `idle.png` | both | standing still, operator free at the desk, group playing | **required** (the look is ignored without it) | 2–4 · 4 |
| `walk_down.png` | both | walking towards the bottom of the screen | strongly recommended | 4 · 8 |
| `walk_up.png` | both | walking towards the top | recommended | 4 · 8 |
| `walk_right.png` | both | walking right | recommended | 4 · 8 |
| `walk_left.png` | both | walking left | optional: a mirrored `walk_right` is used | 4 · 8 |
| `briefing.png` | both | operator explaining the room / group listening | recommended | 2–4 · 6 |
| `giving_hint.png` | operator | operator inside a room giving a hint | optional | 2–4 · 6 |
| `preparing.png` | operator | operator resetting a room (tidying, locking boxes) | recommended | 4 · 8 |
| `waiting.png` | visitor | group in the waiting area, waiting at the door, or listening while it gets a hint | recommended | 2–3 · 3 |
| `celebrating.png` | visitor | group that escaped, just outside the room | recommended | 4 · 10 |
| `disappointed.png` | visitor | group whose 60 minutes ran out | optional | 2 · 4 |

If a state is missing, the viewer tries these in order and uses the first one that exists:

| Missing | Falls back to |
|---|---|
| walk_left | walk_right mirrored → walk_down → idle |
| walk_right | walk_left mirrored → walk_down → idle |
| walk_up | walk_down → idle |
| walk_down, briefing, preparing, waiting, celebrating | idle |
| giving_hint | briefing → idle |
| disappointed | waiting → idle |

The order lives in `assets/manifest.js` under `character.fallbacks` if you want to change it.

### Character looks (variants)

- **Operators:** up to six looks, `operator_a` … `operator_f`. Operator *n* of a day always
  wears look *n* (wrapping around). With one look, everyone shares it.
- **Visitors:** up to six looks, `visitor_a` … `visitor_f`. Each group member gets a stable
  look picked from the group number, so a group keeps its faces all day.
- A look is used once its `idle.png` exists. You can add or rename looks in the manifest
  lists `operators.variants` / `visitors.variants`.
- A group of 2–8 people is drawn as up to three people in a small cluster, plus a badge
  with its number and real size (e.g. `146·5`). The cluster shape is `groupFormation` in
  `layout.js`.

### Anchor points

The anchor is the pixel of the frame that stands on the floor point. The default (16, 31)
means "between the feet, on the bottom row". If one look stands differently (a tall hat, a
wider stance), override it only for that look:

```js
// assets/manifest.js, inside operators: (or visitors:)
overrides: {
  operator_b: { anchor: [16, 30] },
  visitor_c:  { states: { walk_down: { fps: 10 } } },
},
```

The Asset Preview tool measures your frames and suggests the anchor. It also writes this
snippet for you.

## 5. Rooms, floor plan, indicators, effects

### Floor plan

- `floorplan/background.png`, **640 × 384**: walls, floors, doors, everything under the
  characters. When it exists, the placeholder plan is no longer drawn.
- `floorplan/foreground.png`, **640 × 384**, optional: transparent except for things that
  should cover characters, e.g. the top of a door frame, a plant, the front of the
  reception desk.

### Room state overlays (optional)

Drawn on top of the floor plan at the room's top-left corner, same size as the room. Use
them for state details: a lamp over the door, open boxes and scattered props while the room
needs preparation, a mop while it is being prepared. Folder `rooms/<room>/`, where
`<room>` is `bank`, `mansion`, `prison`, `lab` or `gauss`.

| File | Room state |
|---|---|
| `ready.png` | prepared, waiting for the next group (**gates the others**: without it the other states of that room are not looked for) |
| `occupied.png` | a group is playing |
| `needs_prep.png` | game over, nobody preparing yet |
| `preparing.png` | an operator is preparing it |
| `prep_interrupted.png` | preparation stopped for a hint or a shift change, not resumed yet |

### Indicators: `indicators/<name>.png`, 16 × 16 frames, loop

`briefing`, `hint_requested`, `hint_in_progress`, `waiting`, `preparing`, `interrupted`,
`game_success`, `game_timeout`.

They appear above a group's head, or above the room door for `interrupted`. While a room
is being prepared, a progress bar shows instead of `preparing`. All indicators share one
frame rate, `indicators.fps` in the manifest.

### Effects: `effects/<name>.png`, 32 × 32 frames, play once

`task_start` (an operator starts a briefing, hint or preparation), `task_done` (a room
becomes ready), `interrupt`, `arrive` (at the entrance), `success`, `timeout`.

An effect is stretched over **1.5 simulated minutes** (`motion.effectFor` in `layout.js`),
whatever the playback speed, so 6–10 frames is plenty.

### Furniture (optional)

Put PNGs in `furniture/` and place them in `layout.js`:

```js
furniture: [
  { src: "furniture/reception_desk.png", at: [218, 264], layer: "sorted" },
  { src: "furniture/plant.png",          at: [600, 200], layer: "front" },
],
```

`layer` is `floor` (always under people), `sorted` (in front of or behind people depending on
who is lower on screen; good for desks and shelves), or `front` (always over people).

## 6. Naming conventions

- Lower case, words joined with `_`, `.png` only.
- Folder = what it is, file = which state: `characters/visitors/visitor_b/celebrating.png`.
- Room folders use the simulation's room keys: `bank`, `mansion`, `prison`, `lab`, `gauss`.
- Keep working files (`.procreate`) elsewhere; only exported PNGs go into `assets/`.

## 7. Replacing a placeholder

1. Export the PNG with the exact name and size from the checklist.
2. Put it in its folder under `assets/`.
3. In the viewer, click **Reload art** (or reload the page).

That is all: no code, and no need to re-run the simulation. The *Artwork* panel says how
many of your images were found and flags strips whose width is not a whole number of
frames.

> The browser console lists every file the viewer looked for and did not find
> (`ERR_FILE_NOT_FOUND`). That is expected while assets are missing, not an error.

## 8. Moving rooms, doors and paths to match your drawing

All positions are in `viewer/config/layout.js`, in pixels of the 640 × 384 world. These are
the same coordinates as your floor-plan canvas. Nothing there affects the simulation.

1. Put your `floorplan/background.png` in place and open the viewer.
2. Press **L** (or the grid button) to turn on the **layout overlay**. It draws every room
   outline, spot, waypoint and path from `layout.js` over your art, and shows the pixel
   coordinate under the mouse.
3. Edit the numbers in `layout.js`, save, reload the page. Repeat.

What each entry means:

| Entry | Meaning |
|---|---|
| `rooms.<room>.rect` | room walls `[x, y, width, height]` (placeholder plan, clicking, overlay position) |
| `door` | the doorway point |
| `groupSpot` | where the playing group stands |
| `hintSpot`, `prepSpot` | where the operator stands to give a hint / prepare the room |
| `briefGroup`, `briefOperator` | where group and operator stand during the briefing (the group also waits here for the room) |
| `node`, `outsideNode` | the waypoint just inside the door / in the corridor in front of it |
| `labelAt`, `indicatorAt` | room name position / where room indicators and the prep bar appear |
| `waitingArea.seats` | one spot per waiting group, filled in order; `overflow` for extra groups |
| `reception.operatorSpots` | where free operators stand; spot *n* is used by operator *n* |
| `spawns` | where visitors and staff appear from and disappear to (may be off-canvas) |
| `waypoints.nodes` / `edges` | the walking network. People walk from their position to the nearest node, along edges, to the target. Add nodes at corners and doorways so no path crosses a wall |
| `groupFormation` | offsets of the people in a group cluster |
| `motion` | walking speed and how long effects / celebrations last (decorative only) |

Character points are **feet** positions: the anchor of the sprite goes exactly there.

## 9. Previewing a sprite without running anything

Open **`tools/asset-preview.html`**:

- Drop in a PNG. The tool guesses the state from the file name (`walk_left.png` → walk_left).
- It plays the animation at game scale, and walks it across 16 px floor tiles next to a
  placeholder person for size. You can drop your own floor tile in too.
- Tune **fps**, **anchor x / y**, **scale**, or mirror it; step frame by frame.
- **Checks:**
  - the width is not a whole number of frames
  - feet jump between frames
  - the anchor would make the character float or sink (with a one-click fix)
  - the body wobbles sideways
  - frames are empty, or touch the frame border and may be clipped
  - pixels are semi-transparent
  - the figure size compared with the placeholder
- The bottom right panel writes the exact `manifest.js` line for your settings, or says
  none is needed.

The tool never writes anything. When it looks right, save the PNG into `assets/` and click
**Reload art** in the viewer.

## 10. Notes on motion

- Simulation time is real: a briefing that starts at 12:03 starts at 12:03. Walking is
  decoration added on top. The operator walks to the room during the first minute or two
  of the briefing, never before it. Scrubbing to any moment always shows the same picture.
- Walk cycles and idle loops play at their fps in real seconds, so they look the same at
  every playback speed. At high speeds people simply glide further per step.
- With *reduce motion* turned on in the operating system, people jump between spots
  instead of walking, and the pop effects are hidden.

## 11. Checklist of every asset

Ordered by impact. ★ = the minimum for a fully illustrated day.

### Floor plan
- [ ] ★ `floorplan/background.png` (640 × 384)
- [ ] `floorplan/foreground.png` (640 × 384, mostly transparent)

### Operators: per look (`characters/operators/operator_a/` … up to `operator_f/`)
- [ ] ★ `idle.png`
- [ ] ★ `walk_down.png`
- [ ] ★ `walk_up.png`
- [ ] ★ `walk_right.png`
- [ ] `walk_left.png` (optional, mirrored otherwise)
- [ ] ★ `briefing.png`
- [ ] `giving_hint.png`
- [ ] ★ `preparing.png`

### Visitors: per look (`characters/visitors/visitor_a/` … up to `visitor_f/`)
- [ ] ★ `idle.png`
- [ ] ★ `walk_down.png`
- [ ] ★ `walk_up.png`
- [ ] ★ `walk_right.png`
- [ ] `walk_left.png` (optional)
- [ ] `briefing.png` (listening)
- [ ] ★ `waiting.png`
- [ ] ★ `celebrating.png`
- [ ] `disappointed.png`

### Indicators (`indicators/`, 16 × 16 frames)
- [ ] ★ `hint_requested.png`
- [ ] ★ `hint_in_progress.png`
- [ ] ★ `briefing.png`
- [ ] ★ `waiting.png`
- [ ] ★ `interrupted.png`
- [ ] `preparing.png`
- [ ] ★ `game_success.png`
- [ ] ★ `game_timeout.png`

### Rooms: per room (`rooms/bank|mansion|prison|lab|gauss/`), all optional
- [ ] `ready.png`
- [ ] `occupied.png`
- [ ] `needs_prep.png`
- [ ] `preparing.png`
- [ ] `prep_interrupted.png`

### Effects (`effects/`, 32 × 32 frames), all optional
- [ ] `task_start.png`
- [ ] `task_done.png`
- [ ] `interrupt.png`
- [ ] `arrive.png`
- [ ] `success.png`
- [ ] `timeout.png`

### Furniture (`furniture/`), all optional
- [ ] reception desk, waiting benches, plants, room props: anything, placed in `layout.js`

**Minimum full set:** 1 floor plan + 1 operator look (6 files) + 1 visitor look (6 files)
+ 7 indicators = **20 PNGs**. More looks add variety, not functionality.

## 12. What to draw first

1. **Floor plan sketch (`background.png`).** It decides every coordinate. Draw it, drop it
   in, and use the layout overlay (**L**) to move the spots onto your rooms, doors and
   desk. Doing this early means nothing gets redone later.
2. **One visitor look: `idle`, `walk_down`, `walk_right`, `waiting`.** Groups are on
   screen all day, so this changes the feel the most.
3. **One operator look: `idle`, `walk_down`, `walk_right`, `briefing`, `preparing`.**
4. **`hint_requested` and `interrupted` indicators.** These carry the story of the
   policy comparison (hint waits and preparation interruptions).
5. `walk_up`, `celebrating`, the remaining indicators, then extra looks, room overlays and
   effects.
