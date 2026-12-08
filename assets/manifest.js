/*
 * ASSET MANIFEST: maps what the simulation is doing to the sprite that shows it.
 *
 * You normally never need to edit this file: drop a PNG with the expected name into the
 * expected folder (see ART_ASSET_GUIDE.md) and reload the viewer. Edit it to change frame
 * rates, anchors, frame sizes, the number of character variants, or the fallback rules.
 *
 * Every file is optional. When a sprite is missing the viewer walks the fallback list
 * for that state (e.g. walk_left -> mirrored walk_right -> walk_down -> idle), and if
 * nothing is found it draws a labelled placeholder. Nothing crashes on a missing file.
 *
 * Sprite strips: one PNG per animation, frames side by side left to right, every frame
 * the same size (frame below). The number of frames is read from the image width, so
 * adding or removing frames needs no edit here.
 *
 * Paths are relative to this folder (assets/).
 */
window.ASSET_MANIFEST = {
  version: 1,

  /* Character frames: 32 x 32 px. Anchor = the pixel inside the frame that sits on the
     floor point (feet, bottom centre). */
  character: {
    frame: [32, 32],
    anchor: [16, 31],

    /* Animation states. fps = frames per second of real time; loop: false plays once
       and holds the last frame. */
    states: {
      idle:        { fps: 4,  loop: true },
      walk_down:   { fps: 8,  loop: true },
      walk_up:     { fps: 8,  loop: true },
      walk_left:   { fps: 8,  loop: true },
      walk_right:  { fps: 8,  loop: true },
      briefing:    { fps: 6,  loop: true },   // operator explaining / group listening
      giving_hint: { fps: 6,  loop: true },   // operator only
      preparing:   { fps: 8,  loop: true },   // operator only
      waiting:     { fps: 3,  loop: true },   // group in the waiting area / at the door
      celebrating: { fps: 10, loop: true },   // group after a solved room
      disappointed:{ fps: 4,  loop: true },   // optional: group after a timeout
    },

    /* Tried in order when a state's PNG is missing. ":flip" = mirror horizontally. */
    fallbacks: {
      walk_left:    ["walk_right:flip", "walk_down", "idle"],
      walk_right:   ["walk_left:flip", "walk_down", "idle"],
      walk_up:      ["walk_down", "idle"],
      walk_down:    ["idle"],
      briefing:     ["idle"],
      giving_hint:  ["briefing", "idle"],
      preparing:    ["idle"],
      waiting:      ["idle"],
      celebrating:  ["idle"],
      disappointed: ["waiting", "idle"],
    },
  },

  /* Character sets. Each variant is a folder holding the state PNGs above, e.g.
       characters/operators/operator_a/idle.png
     Operators get a variant by their id, visitors by group and member, so the same
     person always looks the same. Add or remove names freely. A variant whose idle.png
     is missing is skipped (if all are missing: placeholders). */
  operators: {
    folder: "characters/operators",
    variants: ["operator_a", "operator_b", "operator_c", "operator_d", "operator_e", "operator_f"],
  },
  visitors: {
    folder: "characters/visitors",
    variants: ["visitor_a", "visitor_b", "visitor_c", "visitor_d", "visitor_e", "visitor_f"],
  },

  /* Room state overlays, drawn at the room's rect origin (layout.js), same size as the
     rect. One folder per room, e.g. rooms/bank/occupied.png. All optional: with a full
     illustrated floor plan you may only want small details here. Missing ready.png ->
     the other states of that room are not looked for (keeps the console quiet). */
  rooms: {
    folder: "rooms",
    states: ["ready", "occupied", "needs_prep", "preparing", "prep_interrupted"],
    fps: 4,
  },

  /* Indicators: small icons over characters and rooms. 16 x 16 frames, strips allowed.
     anchor = bottom centre of the icon sits this many px above the character's head. */
  indicators: {
    folder: "indicators",
    frame: [16, 16],
    fps: 6,
    names: ["briefing", "hint_requested", "hint_in_progress", "waiting", "preparing",
            "interrupted", "game_success", "game_timeout"],
  },

  /* Effects: one-shot animations at a point (loop false). 32 x 32 frames. */
  effects: {
    folder: "effects",
    frame: [32, 32],
    fps: 12,
    names: ["task_start", "task_done", "interrupt", "arrive", "success", "timeout"],
  },
};
