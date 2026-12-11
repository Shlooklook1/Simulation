/*
 * FLOOR PLAN LAYOUT: every position the viewer uses lives in this file.
 *
 * Units: base pixels of the world canvas (960 x 576, 24 px tiles). The viewer scales the
 * world up by a whole number (2x, 3x...) so pixel art stays crisp. Draw your floor plan in
 * Procreate at exactly 960 x 576: the coordinates below are then the pixel coordinates in
 * your drawing (Procreate shows them in the Transform tool, or use the layout overlay).
 *
 * The floor plan itself is composed from assets/floorplan/layout.json by
 * tools/compose_layout.py; the layout overlay (L) shows every spot on top of it.
 *
 * Points are [x, y]. Character points are FEET positions: the sprite's anchor (bottom
 * centre, see assets/manifest.js) is placed on the point. Rects are [x, y, width, height].
 *
 * Tip: open the viewer and press "L" (or the Layout button). It draws every point, path
 * and rect from this file on top of your art, with the pixel coordinate under the mouse,
 * so you can line things up. Reload the page after editing; nothing needs re-running.
 *
 * Nothing here is read by the simulation. Changing it only changes where things are drawn.
 */
window.FLOOR_LAYOUT = {
  world: { width: 960, height: 576, tile: 24 },

  /* Image layers. Leave as is: if the file is missing the viewer draws a placeholder plan.
     Paths are relative to assets/. */
  layers: {
    background: "floorplan/background.png",   // everything under the characters, 960 x 576
    foreground: "floorplan/foreground.png",   // drawn OVER characters (door frames, plants...)
  },

  /* What the viewer still draws on top of YOUR floor plan once background.png exists.
     Room state art (assets/rooms/<room>/*.png) always replaces the tint and lamp of that
     room. Set an entry to false when your drawing shows the same thing its own way. */
  placeholders: {
    roomTint: true,      // a faint colour wash over a room that is occupied / needs prep
    doorLamp: true,      // the small status lamp beside each room door
    roomLabels: true,    // room names and status lines (text, drawn in screen space)
    labelPlate: true,    // put the room names on a dark plaque (reads on busy artwork)
  },

  /* Size of one drawn person, in world pixels (feet to top of head, and shoulder width).
     Used for: the click box, where indicators and name badges float above heads, and the
     size of the placeholder people. Match it to your figures. */
  figure: { width: 25, height: 37 },

  /* Five rooms, keyed by the simulation's room names (config.py ROOMS).
       rect          the room's walls (used by the placeholder plan and for clicking)
       door          the doorway point in the wall
       node          waypoint just inside the door (see waypoints below)
       outsideNode   waypoint in the corridor in front of the door
       groupSpot     where the playing group stands
       hintSpot      where the operator stands to give a hint
       prepSpot      where the operator stands to prepare the room
       briefGroup    where the group stands during its briefing, and while it waits for
                     the room to be prepared after the briefing
       briefOperator where the operator stands to give the briefing
       labelAt       top-left of the room name label
       indicatorAt   where room indicators (preparing, interrupted) appear */
  rooms: {
    bank: {
      label: "Bank Robbers", rect: [24, 24, 288, 192], door: [168, 216],
      node: "in_bank", outsideNode: "s_bank",
      groupSpot: [168, 126], hintSpot: [210, 126], prepSpot: [78, 162],
      briefGroup: [144, 252], briefOperator: [195, 252],
      labelAt: [36, 34], indicatorAt: [168, 198],
    },
    mansion: {
      label: "Mansion Mystery", rect: [336, 24, 288, 192], door: [480, 216],
      node: "in_mansion", outsideNode: "s_mansion",
      groupSpot: [480, 126], hintSpot: [522, 126], prepSpot: [390, 162],
      briefGroup: [456, 252], briefOperator: [507, 252],
      labelAt: [348, 34], indicatorAt: [480, 198],
    },
    prison: {
      label: "Crocodile Prison", rect: [648, 24, 288, 192], door: [792, 216],
      node: "in_prison", outsideNode: "s_prison",
      groupSpot: [792, 126], hintSpot: [834, 126], prepSpot: [702, 162],
      briefGroup: [768, 252], briefOperator: [819, 252],
      labelAt: [660, 34], indicatorAt: [792, 198],
    },
    lab: {
      label: "Secret Lab", rect: [432, 312, 240, 240], door: [552, 312],
      node: "in_lab", outsideNode: "s_lab",
      groupSpot: [552, 456], hintSpot: [594, 456], prepSpot: [474, 402],
      briefGroup: [528, 294], briefOperator: [579, 294],
      labelAt: [444, 506], indicatorAt: [552, 339],
    },
    gauss: {
      label: "Gauss's Curse", rect: [696, 312, 240, 240], door: [816, 312],
      node: "in_gauss", outsideNode: "s_gauss",
      groupSpot: [816, 456], hintSpot: [858, 456], prepSpot: [738, 402],
      briefGroup: [792, 294], briefOperator: [843, 294],
      labelAt: [708, 506], indicatorAt: [816, 339],
    },
  },

  /* Shared areas (placeholder plan + click targets). */
  corridor: { label: "Corridor", rect: [24, 216, 912, 96] },
  lobby: { label: "Reception", rect: [24, 312, 384, 240], opening: [180, 312, 72, 6] },

  /* Visitor waiting area: one seat per waiting group, filled in order.
     More waiting groups than seats -> they squeeze onto the overflow points. */
  waitingArea: {
    label: "Waiting", rect: [36, 342, 210, 198], node: "l_wait",
    /* first on your chairs, cushion, sofa and bench (assets/floorplan/layout.json), then open floor */
    seats: [
      [71, 413], [171, 451], [285, 432], [78, 538], [87, 446],
      [130, 400], [226, 448], [340, 448], [280, 478], [220, 496], [340, 496], [136, 514],
    ],
    overflow: [[184, 400], [250, 530], [190, 530], [372, 470]],
  },

  /* Reception desk. Operator "home" spots: where an operator stands when idle.
     Spot i is used by operator id i of that day (ids: morning shift first). */
  reception: {
    label: "Desk", desk: [252, 375, 144, 21], node: "l_staff",
    operatorSpots: [[264, 369], [288, 369], [312, 369], [336, 369], [360, 369], [384, 369]],
  },

  /* Where characters enter and leave the map. Points off the canvas are fine. */
  spawns: {
    visitorIn: { at: [312, 606], node: "v_out" },
    visitorOut: { at: [312, 606], node: "v_out" },
    staff: { at: [-30, 264], node: "staff_out" },
  },
  entrance: { door: [312, 552], label: "Entrance" },
  staffDoor: { door: [24, 264], label: "Staff" },

  /* Walking graph. Characters walk: their position -> nearest node -> shortest path along
     edges -> the target's node -> the target point. Add nodes at corners and doorways so
     paths never cross walls. Edges are two-way. */
  waypoints: {
    nodes: {
      staff_out: [-30, 264], w_staff: [42, 264],
      s_bank: [168, 264], s_lobby: [216, 264], s_mansion: [480, 264], s_lab: [552, 264],
      s_prison: [792, 264], s_gauss: [816, 264],
      in_bank: [168, 180], in_mansion: [480, 180], in_prison: [792, 180],
      in_lab: [552, 354], in_gauss: [816, 354],
      l_open: [216, 321], l_staff: [321, 342], l_wait: [144, 354], l_entr: [312, 516],
      l_mid: [276, 450], v_out: [312, 606],
    },
    edges: [
      ["staff_out", "w_staff"], ["w_staff", "s_bank"], ["s_bank", "s_lobby"],
      ["s_lobby", "s_mansion"], ["s_mansion", "s_lab"], ["s_lab", "s_prison"],
      ["s_prison", "s_gauss"],
      ["s_bank", "in_bank"], ["s_mansion", "in_mansion"], ["s_prison", "in_prison"],
      ["s_lab", "in_lab"], ["s_gauss", "in_gauss"],
      ["s_lobby", "l_open"], ["l_open", "l_staff"], ["l_open", "l_wait"],
      ["l_open", "l_mid"], ["l_mid", "l_entr"], ["l_wait", "l_mid"], ["l_entr", "v_out"],
    ],
  },

  /* How a group cluster is drawn: offsets from the group's point, one per visible member.
     The first entry is the leader. Members beyond this list are not drawn (the badge
     shows the real group size). */
  /* Every group is drawn as two different visitors, whatever its real size (2-8 people):
     the figures do not show the group size, the badge does (e.g. 146·5 = group 146, 5 people). */
  groupFormation: [[-8, 0], [9, -3]],

  /* Furniture and props from assets/furniture/. layer:
       "floor"  under characters      "sorted" depth-sorted with characters by its y
       "front"  always over characters
     at = where the sprite's anchor goes; anchor defaults to bottom centre. Missing files
     are skipped silently. Example entry (uncomment when you have the PNG):
       { src: "furniture/reception_desk.png", at: [324, 396], layer: "sorted" }, */
  furniture: [
    /* the reception desk is now part of floorplan/background.png (assets/floorplan/layout.json) */
  ],

  /* Decorative motion (has no effect on the simulation, see ART_ASSET_GUIDE.md). */
  motion: {
    walkSpeed: 330,        // world pixels per simulated minute
    maxWalk: 2.5,          // simulated minutes: longer walks are sped up to fit
    celebrateFor: 1.2,     // simulated minutes a group celebrates / sulks after its game
    effectFor: 1.5,        // simulated minutes a pop-up effect (task start/end) stays
    tail: 3,               // simulated minutes shown after the day closes (staff walk out)
  },
};
