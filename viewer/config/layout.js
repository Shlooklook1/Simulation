/*
 * FLOOR PLAN LAYOUT: every position the viewer uses lives in this file.
 *
 * Units: base pixels of the world canvas (640 x 384, 16 px tiles). The viewer scales the
 * world up by a whole number (2x, 3x...) so pixel art stays crisp. When you draw your
 * floor plan in Procreate at 640 x 384 (or 1280 x 768 and export at 50%), the
 * coordinates below are exactly the pixel coordinates in your drawing.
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
  world: { width: 640, height: 384, tile: 16 },

  /* Image layers. Leave as is: if the file is missing the viewer draws a placeholder plan.
     Paths are relative to assets/. */
  layers: {
    background: "floorplan/background.png",   // everything under the characters
    foreground: "floorplan/foreground.png",   // drawn OVER characters (door frames, plants...)
  },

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
      label: "Bank Robbers", rect: [16, 16, 192, 128], door: [112, 144],
      node: "in_bank", outsideNode: "s_bank",
      groupSpot: [112, 84], hintSpot: [140, 84], prepSpot: [52, 108],
      briefGroup: [96, 168], briefOperator: [130, 168],
      labelAt: [22, 20], indicatorAt: [112, 132],
    },
    mansion: {
      label: "Mansion Mystery", rect: [224, 16, 192, 128], door: [320, 144],
      node: "in_mansion", outsideNode: "s_mansion",
      groupSpot: [320, 84], hintSpot: [348, 84], prepSpot: [260, 108],
      briefGroup: [304, 168], briefOperator: [338, 168],
      labelAt: [230, 20], indicatorAt: [320, 132],
    },
    prison: {
      label: "Crocodile Prison", rect: [432, 16, 192, 128], door: [528, 144],
      node: "in_prison", outsideNode: "s_prison",
      groupSpot: [528, 84], hintSpot: [556, 84], prepSpot: [468, 108],
      briefGroup: [512, 168], briefOperator: [546, 168],
      labelAt: [438, 20], indicatorAt: [528, 132],
    },
    lab: {
      label: "Secret Lab", rect: [288, 208, 160, 160], door: [368, 208],
      node: "in_lab", outsideNode: "s_lab",
      groupSpot: [368, 304], hintSpot: [396, 304], prepSpot: [316, 268],
      briefGroup: [352, 196], briefOperator: [386, 196],
      labelAt: [294, 334], indicatorAt: [368, 226],
    },
    gauss: {
      label: "Gauss's Curse", rect: [464, 208, 160, 160], door: [544, 208],
      node: "in_gauss", outsideNode: "s_gauss",
      groupSpot: [544, 304], hintSpot: [572, 304], prepSpot: [492, 268],
      briefGroup: [528, 196], briefOperator: [562, 196],
      labelAt: [470, 334], indicatorAt: [544, 226],
    },
  },

  /* Shared areas (placeholder plan + click targets). */
  corridor: { label: "Corridor", rect: [16, 144, 608, 64] },
  lobby: { label: "Reception", rect: [16, 208, 256, 160], opening: [120, 208, 48, 4] },

  /* Visitor waiting area: one seat per waiting group, filled in order.
     More waiting groups than seats -> they squeeze onto the overflow points. */
  waitingArea: {
    label: "Waiting", rect: [24, 228, 140, 132], node: "l_wait",
    seats: [
      [44, 256], [84, 256], [124, 256],
      [44, 288], [84, 288], [124, 288],
      [44, 320], [84, 320], [124, 320],
      [44, 352], [84, 352], [124, 352],
    ],
    overflow: [[150, 236], [150, 268], [150, 300], [150, 332]],
  },

  /* Reception desk. Operator "home" spots: where an operator stands when idle.
     Spot i is used by operator id i of that day (ids: morning shift first). */
  reception: {
    label: "Desk", desk: [176, 250, 84, 14], node: "l_staff",
    operatorSpots: [[186, 246], [200, 246], [214, 246], [228, 246], [242, 246], [256, 246]],
  },

  /* Where characters enter and leave the map. Points off the canvas are fine. */
  spawns: {
    visitorIn: { at: [208, 404], node: "v_out" },
    visitorOut: { at: [208, 404], node: "v_out" },
    staff: { at: [-20, 176], node: "staff_out" },
  },
  entrance: { door: [208, 368], label: "Entrance" },
  staffDoor: { door: [16, 176], label: "Staff" },

  /* Walking graph. Characters walk: their position -> nearest node -> shortest path along
     edges -> the target's node -> the target point. Add nodes at corners and doorways so
     paths never cross walls. Edges are two-way. */
  waypoints: {
    nodes: {
      staff_out: [-20, 176], w_staff: [28, 176],
      s_bank: [112, 176], s_lobby: [144, 176], s_mansion: [320, 176], s_lab: [368, 176],
      s_prison: [528, 176], s_gauss: [544, 176],
      in_bank: [112, 120], in_mansion: [320, 120], in_prison: [528, 120],
      in_lab: [368, 236], in_gauss: [544, 236],
      l_open: [144, 214], l_staff: [214, 228], l_wait: [96, 236], l_entr: [208, 344],
      l_mid: [184, 300], v_out: [208, 404],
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
  groupFormation: [[0, 0], [-10, -4], [10, -4]],

  /* Furniture and props from assets/furniture/. layer:
       "floor"  under characters      "sorted" depth-sorted with characters by its y
       "front"  always over characters
     at = where the sprite's anchor goes; anchor defaults to bottom centre. Missing files
     are skipped silently. Example entry (uncomment when you have the PNG):
       { src: "furniture/reception_desk.png", at: [218, 264], layer: "sorted" }, */
  furniture: [],

  /* Decorative motion (has no effect on the simulation, see ART_ASSET_GUIDE.md). */
  motion: {
    walkSpeed: 220,        // base pixels per simulated minute
    maxWalk: 2.5,          // simulated minutes: longer walks are sped up to fit
    celebrateFor: 1.2,     // simulated minutes a group celebrates / sulks after its game
    effectFor: 1.5,        // simulated minutes a pop-up effect (task start/end) stays
    tail: 3,               // simulated minutes shown after the day closes (staff walk out)
  },
};
