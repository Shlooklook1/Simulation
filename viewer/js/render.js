/*
 * Live Simulation: renderer.
 *
 * Draws one replay at simulation time t onto a canvas:
 *   1. the world (640 x 384 base pixels) on an offscreen canvas: floor plan, room states,
 *      furniture, characters depth-sorted by their feet, foreground layer, indicators,
 *      effects;
 *   2. the world scaled up by a whole number with smoothing off (crisp pixels);
 *   3. text (room names, group badges, operator names) in screen space, so it stays sharp.
 *
 * Nothing here decides anything: what is shown comes from Replay (Python state) and Motion.
 */
(function () {
  "use strict";
  const LS = (window.LS = window.LS || {});
  const U = LS.util, P = LS.placeholder;

  const ROOM_STATE = { ready: "ready", playing: "occupied", prepping: "preparing" };
  const roomVisual = (rs) =>
    rs.s === "needs_prep" ? (rs.int > 0 ? "prep_interrupted" : "needs_prep") : ROOM_STATE[rs.s] || rs.s;
  LS.roomVisual = roomVisual;

  const ACTION_TO_STATE = {
    idle: "idle", playing: "idle", listening: "waiting", waiting: "waiting", briefing: "briefing",
    giving_hint: "giving_hint", preparing: "preparing", celebrating: "celebrating", disappointed: "disappointed",
  };

  class Viewer {
    constructor(canvas, layout, assets, opts = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.layout = layout;
      this.assets = assets;
      this.opts = Object.assign({ labels: "all", debug: false, still: false, reduceMotion: false }, opts);
      const W = layout.world.width, H = layout.world.height;
      this.W = W; this.H = H;
      this.world = document.createElement("canvas");
      this.world.width = W; this.world.height = H;
      this.wctx = this.world.getContext("2d");
      this.wctx.imageSmoothingEnabled = false;
      this.scale = 1;
      this.selection = null;     // {type: "group"|"op"|"room", id}
      this.hover = null;         // world point under the mouse (layout overlay)
      this._planCache = null;
      this.lastDrawn = { groups: [], ops: [] };
    }

    setReplay(replay) {
      this.replay = replay;
      this.motion = new LS.Motion(replay, this.layout, { reduceMotion: this.opts.reduceMotion });
      this.effects = this._buildEffects(replay);
    }

    invalidatePlan() { this._planCache = null; }

    /** Fit the canvas to its box at a whole-number scale of device pixels. */
    resize(boxW, boxH) {
      const dpr = window.devicePixelRatio || 1;
      const k = Math.max(1, Math.floor(Math.min((boxW * dpr) / this.W, (boxH * dpr) / this.H)));
      this.scale = k;
      this.dpr = dpr;
      if (this.canvas.width !== this.W * k) {
        this.canvas.width = this.W * k;
        this.canvas.height = this.H * k;
      }
      this.canvas.style.width = `${(this.W * k) / dpr}px`;
      this.canvas.style.height = `${(this.H * k) / dpr}px`;
    }

    // -------------------------------------------------------------- effects
    _buildEffects(replay) {
      const L = this.layout, out = [];
      const room = (idx) => L.rooms[replay.roomName(idx)];
      for (const e of replay.events) {
        let name = null, at = null;
        switch (e.k) {
          case "brief_start": name = "task_start"; at = room(e.r).briefOperator; break;
          case "hint_start": name = "task_start"; at = room(e.r).hintSpot; break;
          case "prep_start": name = "task_start"; at = room(e.r).prepSpot; break;
          case "prep_interrupt": name = "interrupt"; at = room(e.r).indicatorAt; break;
          case "prep_end": name = "task_done"; at = room(e.r).indicatorAt; break;
          case "game_end": name = e.ok ? "success" : "timeout"; at = room(e.r).groupSpot; break;
          case "arrive": name = "arrive"; at = L.entrance.door; break;
        }
        if (name) out.push({ t: e.t, name, at: [at[0], at[1] - (e.k.startsWith("prep_i") || e.k === "prep_end" ? 0 : 12)] });
      }
      return out;
    }

    // -------------------------------------------------------------- frame
    _frame(fps, id, now) {
      if (this.opts.still) return 0;
      return Math.floor((now / 1000) * fps) + (U.hash(id) % 7);
    }

    _drawCharacter(ctx, kind, pick, action, dir, x, y, id, now) {
      const state = dir ? "walk_" + dir : ACTION_TO_STATE[action] || "idle";
      const anim = this.assets.character(kind === "op" ? "operators" : "visitors", pick, state);
      if (anim) LS.drawAnim(ctx, anim, this._frame(anim.fps, id, now), x, y);
      else P.character(ctx, x, y, kind, pick, dir ? "walk" : action, dir || "down", this._frame(dir ? 8 : 3, id, now));
    }

    _indicator(ctx, name, x, y, id, now) {
      const a = this.assets.indicator(name);
      if (a) LS.drawAnim(ctx, a, this._frame(a.fps, id, now), x, y);
      else P.indicator(ctx, name, x, y, this._frame(3, id, now));
    }

    /** Everything visible at time t, in world coordinates (also used for clicking). */
    scene(t) {
      const R = this.replay, M = this.motion, L = this.layout;
      const st = R.stateAt(t);
      const form = L.groupFormation;
      const groups = [], ops = [];
      for (const [gid, info] of R.groups) {
        const m = M.group(gid, t);
        if (m.hidden) continue;
        const gs = st.g[gid];
        const n = Math.min(info.size, form.length);
        const members = [];
        for (let k = 0; k < n; k++) members.push([m.p[0] + form[k][0], m.p[1] + form[k][1]]);
        groups.push({ id: gid, info, gs, m, members, x: m.p[0], y: m.p[1] });
      }
      for (const [oid, info] of R.ops) {
        const m = M.op(oid, t);
        if (m.hidden) continue;
        ops.push({ id: oid, info, os: st.o[oid], m, x: m.p[0], y: m.p[1] });
      }
      return { st, groups, ops };
    }

    render(t, now = performance.now()) {
      if (!this.replay) return;
      const L = this.layout, ctx = this.wctx, A = this.assets;
      const { st, groups, ops } = this.scene(t);
      this.lastDrawn = { groups, ops, t };

      // 1. floor plan
      const bg = A.image(L.layers.background);
      if (bg) { ctx.clearRect(0, 0, this.W, this.H); ctx.drawImage(bg, 0, 0); }
      else {
        if (!this._planCache) {
          const c = document.createElement("canvas");
          c.width = this.W; c.height = this.H;
          P.floorplan(c.getContext("2d"), L);
          this._planCache = c;
        }
        ctx.drawImage(this._planCache, 0, 0);
      }

      // 2. room states
      const roomIdx = {};
      this.replay.rooms.forEach((r) => (roomIdx[r.name] = r.idx));
      for (const name in L.rooms) {
        const Rm = L.rooms[name], rs = st.r[roomIdx[name]];
        if (!rs) continue;
        const vis = roomVisual(rs);
        const img = A.room(name, vis);
        if (img) ctx.drawImage(img, Rm.rect[0], Rm.rect[1]);
        else P.roomState(ctx, Rm, vis, t);
      }

      // 3. furniture under characters
      const furn = (L.furniture || []).map((f) => ({ f, img: A.image(f.src) })).filter((x) => x.img);
      const drawFurn = ({ f, img }) => {
        const ax = f.anchor ? f.anchor[0] : img.naturalWidth / 2, ay = f.anchor ? f.anchor[1] : img.naturalHeight;
        ctx.drawImage(img, Math.round(f.at[0] - ax), Math.round(f.at[1] - ay));
      };
      furn.filter((x) => x.f.layer === "floor").forEach(drawFurn);

      // selection ring under the selected character
      const sel = this.selection;
      const ring = (x, y) => {
        ctx.fillStyle = "#c0573e";
        x = Math.round(x); y = Math.round(y);
        ctx.fillRect(x - 6, y, 12, 1); ctx.fillRect(x - 8, y - 1, 2, 1); ctx.fillRect(x + 6, y - 1, 2, 1);
        ctx.fillRect(x - 6, y - 2, 12, 1);
      };

      // 4. depth-sorted characters + "sorted" furniture
      const items = [];
      for (const g of groups) {
        g.members.forEach((p, k) => items.push({ y: p[1], draw: () => {
          if (k === 0 && sel && sel.type === "group" && sel.id === g.id) ring(p[0], p[1]);
          const pick = U.hash(g.id * 16 + k);
          this._drawCharacter(ctx, "vis", pick, g.m.station.action, g.m.moving ? g.m.dir : null, p[0], p[1], g.id * 16 + k, now);
        } }));
      }
      for (const o of ops) {
        items.push({ y: o.y, draw: () => {
          if (sel && sel.type === "op" && sel.id === o.id) ring(o.x, o.y);
          this._drawCharacter(ctx, "op", o.id, o.m.station.action, o.m.moving ? o.m.dir : null, o.x, o.y, 1000 + o.id, now);
        } });
      }
      furn.filter((x) => x.f.layer === "sorted").forEach((x) => items.push({ y: x.f.at[1], draw: () => drawFurn(x) }));
      items.sort((a, b) => a.y - b.y);
      items.forEach((it) => it.draw());

      // 5. foreground
      const fg = A.image(L.layers.foreground);
      if (fg) ctx.drawImage(fg, 0, 0);
      furn.filter((x) => x.f.layer === "front").forEach(drawFurn);

      // 6. indicators + progress
      for (const g of groups) {
        const gs = g.gs, info = g.info;
        let ind = null;
        if (gs.s === "in_briefing") ind = "briefing";
        else if (gs.s === "in_game" && gs.h) ind = "hint_in_progress";
        else if (gs.s === "in_game" && gs.ph) ind = "hint_requested";
        else if (gs.s === "briefed") ind = "waiting";
        else if (gs.s === "waiting" && t > info.slot_t) ind = "waiting";
        else if (gs.s === "done") ind = gs.ok ? "game_success" : "game_timeout";
        if (ind && !g.m.moving) this._indicator(ctx, ind, g.x, g.y - 25, g.id, now);
      }
      for (const name in L.rooms) {
        const Rm = L.rooms[name], rs = st.r[roomIdx[name]];
        if (!rs) continue;
        const [ix, iy] = Rm.indicatorAt;
        if (rs.s === "prepping") {
          const p = prepProgress(rs, t, this.replay.meta.prep_penalty);
          ctx.fillStyle = "#2b231e"; ctx.fillRect(ix - 11, iy + 1, 22, 4);
          ctx.fillStyle = "#e9dcc4"; ctx.fillRect(ix - 10, iy + 2, 20, 2);
          ctx.fillStyle = "#c89a3c"; ctx.fillRect(ix - 10, iy + 2, Math.round(20 * p), 2);
        } else if (rs.s === "needs_prep" && rs.int > 0) {
          this._indicator(ctx, "interrupted", ix, iy + 1, 500 + roomIdx[name], now);
        }
      }

      // 7. effects (short, one-shot)
      const dur = L.motion.effectFor;
      if (!this.opts.reduceMotion) {
        const lo = U.lastLE(this.effects, t - dur, (e) => e.t) + 1;
        for (let i = lo; i < this.effects.length && this.effects[i].t <= t; i++) {
          const e = this.effects[i], p = (t - e.t) / dur;
          if (p < 0 || p >= 1) continue;
          const a = A.effect(e.name);
          if (a) LS.drawAnim(ctx, a, Math.floor(p * a.frames), e.at[0], e.at[1]);
          else P.effect(ctx, e.name, e.at[0], e.at[1], p);
        }
      }

      // 8. blit + screen-space text
      const c = this.ctx, k = this.scale;
      c.imageSmoothingEnabled = false;
      c.clearRect(0, 0, this.canvas.width, this.canvas.height);
      c.drawImage(this.world, 0, 0, this.W * k, this.H * k);
      this._drawText(c, k, st, groups, ops, t, roomIdx);
      if (this.opts.debug) this._drawDebug(c, k);
    }

    _drawText(c, k, st, groups, ops, t, roomIdx) {
      const dpr = this.dpr || 1, L = this.layout;
      const css = k / dpr;                                  // CSS px per world px
      const fs = Math.round(U.clamp(6.4 * css, 9, 12) * dpr);
      const titleFs = Math.round(U.clamp(7.2 * css, 10, 13) * dpr);
      const roomy = css >= 0.95;                           // room for status lines and badges
      c.textBaseline = "top";
      // room labels
      for (const name in L.rooms) {
        const Rm = L.rooms[name], rs = st.r[roomIdx[name]];
        if (!rs) continue;
        const [lx, ly] = Rm.labelAt;
        c.font = `600 ${titleFs}px ${LS.UI_FONT}`;
        c.fillStyle = "#2b231e";
        c.fillText(Rm.label, lx * k, ly * k);
        if (!roomy) continue;
        c.font = `500 ${fs}px ${LS.UI_FONT}`;
        c.fillStyle = "#5e5145";
        c.fillText(roomStatusText(rs, st, t, this.replay), lx * k, ly * k + Math.round(titleFs * 1.3));
      }
      // badges
      const showAll = this.opts.labels === "all" && roomy;
      const sel = this.selection;
      const badge = (text, x, y, strong) => {
        c.font = `600 ${fs}px ${LS.UI_FONT}`;
        const w = c.measureText(text).width + 6 * dpr, h = fs + 4 * dpr;
        const bx = Math.round(x * k - w / 2), by = Math.round(y * k - h);
        c.fillStyle = strong ? "#c0573e" : "rgba(43,35,30,0.78)";
        c.fillRect(bx, by, w, h);
        c.fillStyle = "#fbf6ec";
        c.fillText(text, bx + 3 * dpr, by + 2 * dpr);
      };
      if (this.opts.labels !== "none") {
        for (const g of groups) {
          const isSel = sel && sel.type === "group" && sel.id === g.id;
          if (!showAll && !isSel) continue;
          const lifted = g.gs.s === "in_briefing" || g.gs.s === "briefed" || g.gs.ph || g.gs.h || g.gs.s === "done" ||
                         (g.gs.s === "waiting" && t > g.info.slot_t);
          badge(`${g.id}·${g.info.size}`, g.x, g.y - (lifted && !g.m.moving ? 37 : 26), isSel);
        }
        for (const o of ops) {
          const isSel = sel && sel.type === "op" && sel.id === o.id;
          if (!showAll && !isSel) continue;
          // free operators at the desk stand close together: label them only when selected
          if (!isSel && !o.m.moving && o.os.task === "idle") continue;
          badge(`Op ${o.id}${o.os.lv ? " ⇢" : ""}`, o.x, o.y - 26, isSel);
        }
      }
      if (sel && sel.type === "room") {
        const r = L.rooms[sel.id].rect;
        c.strokeStyle = "#c0573e";
        c.lineWidth = Math.max(2, k);
        c.strokeRect(r[0] * k + k, r[1] * k + k, r[2] * k - 2 * k, r[3] * k - 2 * k);
      }
    }

    /** Layout overlay: every rect, point, node and path from layout.js. */
    _drawDebug(c, k) {
      const L = this.layout, dpr = this.dpr || 1;
      c.save();
      c.font = `500 ${Math.round(9 * dpr)}px ${LS.UI_FONT}`;
      c.lineWidth = 1 * dpr;
      const rect = (r, color) => { c.strokeStyle = color; c.strokeRect(r[0] * k + 0.5, r[1] * k + 0.5, r[2] * k, r[3] * k); };
      for (const n in L.rooms) rect(L.rooms[n].rect, "rgba(90,126,160,0.9)");
      rect(L.corridor.rect, "rgba(90,126,160,0.5)");
      rect(L.lobby.rect, "rgba(90,126,160,0.5)");
      rect(L.waitingArea.rect, "rgba(138,118,160,0.8)");
      rect(L.reception.desk, "rgba(154,119,82,0.9)");
      const nodes = L.waypoints.nodes;
      c.strokeStyle = "rgba(192,87,62,0.8)";
      c.beginPath();
      for (const [a, b] of L.waypoints.edges) {
        if (!nodes[a] || !nodes[b]) continue;
        c.moveTo(nodes[a][0] * k, nodes[a][1] * k);
        c.lineTo(nodes[b][0] * k, nodes[b][1] * k);
      }
      c.stroke();
      const dot = (p, color, label) => {
        c.fillStyle = color;
        c.fillRect(p[0] * k - 2 * dpr, p[1] * k - 2 * dpr, 4 * dpr, 4 * dpr);
        if (label) { c.fillStyle = "#1d1814"; c.fillText(label, p[0] * k + 4 * dpr, p[1] * k + 2 * dpr); }
      };
      for (const id in nodes) dot(nodes[id], "#c0573e", id);
      for (const n in L.rooms) {
        const R = L.rooms[n];
        for (const key of ["groupSpot", "hintSpot", "prepSpot", "briefGroup", "briefOperator", "door", "indicatorAt"]) dot(R[key], "#2f6f8f", `${n}.${key}`);
      }
      L.waitingArea.seats.forEach((s, i) => dot(s, "#7a5f9a", `seat ${i}`));
      L.reception.operatorSpots.forEach((s, i) => dot(s, "#9a7752", `op ${i}`));
      if (this.hover) {
        const [hx, hy] = this.hover;
        const txt = `x ${hx}  y ${hy}`;
        c.font = `600 ${Math.round(11 * dpr)}px ${LS.UI_FONT}`;
        const w = c.measureText(txt).width + 8 * dpr;
        c.fillStyle = "rgba(29,24,20,0.85)";
        c.fillRect(hx * k + 8 * dpr, hy * k + 8 * dpr, w, 16 * dpr);
        c.fillStyle = "#fbf6ec";
        c.fillText(txt, hx * k + 12 * dpr, hy * k + 10 * dpr);
        c.fillStyle = "rgba(192,87,62,0.6)";
        c.fillRect(hx * k, 0, Math.max(1, dpr), this.canvas.height);
        c.fillRect(0, hy * k, this.canvas.width, Math.max(1, dpr));
      }
      c.restore();
    }

    /** CSS-pixel event -> world pixel */
    toWorld(ev) {
      const b = this.canvas.getBoundingClientRect();
      return [Math.floor(((ev.clientX - b.left) / b.width) * this.W), Math.floor(((ev.clientY - b.top) / b.height) * this.H)];
    }

    /** What is under a world point at the last rendered time: characters first, then rooms. */
    hit([x, y]) {
      const { groups, ops } = this.lastDrawn;
      let best = null, by = -Infinity;
      const test = (px, py, cand) => {
        if (x >= px - 7 && x <= px + 7 && y >= py - 26 && y <= py + 2 && py > by) { best = cand; by = py; }
      };
      for (const g of groups) for (const p of g.members) test(p[0], p[1], { type: "group", id: g.id });
      for (const o of ops) test(o.x, o.y, { type: "op", id: o.id });
      if (best) return best;
      for (const n in this.layout.rooms) {
        const r = this.layout.rooms[n].rect;
        if (x >= r[0] && x < r[0] + r[2] && y >= r[1] && y < r[1] + r[3]) return { type: "room", id: n };
      }
      return null;
    }
  }

  function prepProgress(rs, t, penalty) {
    const total = (rs.ptot || 0) + (rs.int || 0) * (penalty || 0);
    if (!total) return 0;
    const left = rs.s === "prepping" ? Math.max(0, rs.pe - t) : rs.pr;
    return U.clamp(1 - left / total, 0, 1);
  }
  LS.prepProgress = prepProgress;

  function roomStatusText(rs, st, t, replay) {
    switch (rs.s) {
      case "ready": return rs.w != null ? `Ready · ${rs.w} briefed` : "Ready";
      case "playing": {
        const g = st.g[rs.g];
        const left = Math.max(0, replay.meta.game_limit - (t - g.gs));
        return `Playing · stage ${g.st} · ${Math.ceil(left)} min left`;
      }
      case "prepping": return `Preparing · ${Math.round(prepProgress(rs, t, replay.meta.prep_penalty) * 100)}%`;
      case "needs_prep": return rs.int > 0 ? `Prep interrupted ×${rs.int}` : "Needs preparation";
      default: return rs.s;
    }
  }
  LS.roomStatusText = roomStatusText;
  LS.Viewer = Viewer;
})();
