/*
 * Live Simulation: assets.
 *
 * AssetStore loads the PNGs named by assets/manifest.js and resolves "which sprite shows
 * this character in this state" with the manifest's fallback rules. A missing file is
 * never an error: it is recorded in the asset report and the placeholder painter below
 * draws a labelled stand-in instead.
 *
 * Placeholders are drawn in code at runtime on purpose: no generated image ever lands in
 * the assets/ folder, which holds only the artist's files.
 */
(function () {
  "use strict";
  const LS = (window.LS = window.LS || {});

  function loadImage(src) {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => resolve(img.naturalWidth > 0 ? img : null);
      img.onerror = () => resolve(null);
      img.src = src;
    });
  }

  class AssetStore {
    /** manifest: window.ASSET_MANIFEST; base: URL prefix of the assets folder */
    constructor(manifest, base, layout) {
      this.m = manifest || {};
      this.base = base;
      this.layout = layout;
      this.images = new Map();      // path -> HTMLImageElement | null
      this.report = [];             // {path, ok, note}
      this.token = 0;
      this.variants = { operators: [], visitors: [] };
      LS.placeholder.configure(layout, manifest);
    }

    url(path) {
      return this.base + path + (this.token ? `?v=${this.token}` : "");
    }

    async _get(path, required = false) {
      if (this.images.has(path)) return this.images.get(path);
      const img = await loadImage(this.url(path));
      this.images.set(path, img);
      this.report.push({ path, ok: !!img, required });
      return img;
    }

    /** (Re)load every asset. Call again with reload=true after replacing PNGs. */
    async load(reload = false) {
      if (reload) { this.token = Date.now(); this.images.clear(); this.report = []; }
      const m = this.m, jobs = [];
      const ch = m.character || {};
      const states = Object.keys(ch.states || {});

      // characters: probe idle.png first; only a variant that has it is probed further
      for (const kind of ["operators", "visitors"]) {
        const set = m[kind];
        this.variants[kind] = [];
        if (!set) continue;
        jobs.push(Promise.all(set.variants.map(async (v) => {
          const folder = `${set.folder}/${v}`;
          const idle = await this._get(`${folder}/idle.png`);
          if (!idle) return null;
          await Promise.all(states.filter((s) => s !== "idle").map((s) => this._get(`${folder}/${s}.png`)));
          return v;
        })).then((found) => { this.variants[kind] = found.filter(Boolean); }));
      }

      // floor plan layers
      const layers = (this.layout && this.layout.layers) || {};
      for (const k of Object.keys(layers)) if (layers[k]) jobs.push(this._get(layers[k]));

      // rooms: ready.png gates the other states of that room
      if (m.rooms) {
        for (const name of Object.keys(this.layout.rooms)) {
          jobs.push((async () => {
            const first = await this._get(`${m.rooms.folder}/${name}/${m.rooms.states[0]}.png`);
            if (first) await Promise.all(m.rooms.states.slice(1).map((s) => this._get(`${m.rooms.folder}/${name}/${s}.png`)));
          })());
        }
      }
      for (const group of ["indicators", "effects"]) {
        const g = m[group];
        if (g) for (const n of g.names) jobs.push(this._get(`${g.folder}/${n}.png`));
      }
      for (const f of (this.layout && this.layout.furniture) || []) jobs.push(this._get(f.src));
      await Promise.all(jobs);
      this.checkStrips();
      return this;
    }

    /** Flag strips whose width is not a whole number of frames, and floor-plan layers or
        room overlays whose size does not match the layout. */
    checkStrips() {
      const ch = (this.m.character || {}).frame || [32, 32];
      const L = this.layout || {}, layers = L.layers || {};
      const W = L.world && L.world.width, H = L.world && L.world.height;
      for (const r of this.report) {
        if (!r.ok) continue;
        const img = this.images.get(r.path);
        if (W && Object.values(layers).includes(r.path) && (img.naturalWidth !== W || img.naturalHeight !== H)) {
          r.note = `${img.naturalWidth}x${img.naturalHeight}, expected ${W}x${H} (the world size in layout.js)` +
                   (img.naturalWidth === W * 2 && img.naturalHeight === H * 2 ? ": exported at 2x? It is shrunk to fit for now" : ": it is stretched to fit for now");
          continue;
        }
        if (this.m.rooms && r.path.startsWith(this.m.rooms.folder + "/")) {
          const room = (L.rooms || {})[r.path.split("/")[1]];
          if (room && (img.naturalWidth !== room.rect[2] || img.naturalHeight !== room.rect[3]))
            r.note = `${img.naturalWidth}x${img.naturalHeight}, expected ${room.rect[2]}x${room.rect[3]} (the room's rect in layout.js)`;
          continue;
        }
        let fw = null, fh = null;
        if (r.path.startsWith((this.m.operators || {}).folder) || r.path.startsWith((this.m.visitors || {}).folder)) [fw, fh] = ch;
        else if (this.m.indicators && r.path.startsWith(this.m.indicators.folder)) [fw, fh] = this.m.indicators.frame;
        else if (this.m.effects && r.path.startsWith(this.m.effects.folder)) [fw, fh] = this.m.effects.frame;
        if (fw && (img.naturalWidth % fw || img.naturalHeight < fh))
          r.note = `${img.naturalWidth}x${img.naturalHeight} is not a strip of ${fw}x${fh} frames`;
      }
    }

    image(path) { return this.images.get(path) || null; }

    _strip(img, frame, fps, loop, anchor) {
      const [fw, fh] = frame;
      return { img, fw, fh, frames: Math.max(1, Math.floor(img.naturalWidth / fw)), fps, loop: loop !== false, anchor, flip: false };
    }

    /**
     * Sprite for a character. kind: "operators" | "visitors"; pick: any integer (stable
     * per person); state: manifest state name. Returns an animation or null (placeholder).
     */
    character(kind, pick, state) {
      const vs = this.variants[kind];
      if (!vs || !vs.length) return null;
      const set = this.m[kind];
      const v = vs[pick % vs.length];
      const ch = this.m.character;
      const over = (set.overrides && set.overrides[v]) || {};
      const anchor = over.anchor || ch.anchor;
      const chain = [state, ...((ch.fallbacks && ch.fallbacks[state]) || []), "idle"];
      for (const entry of chain) {
        const [name, mod] = entry.split(":");
        const img = this.image(`${set.folder}/${v}/${name}.png`);
        if (!img) continue;
        const spec = { ...(ch.states[name] || {}), ...((over.states || {})[name] || {}) };
        const a = this._strip(img, over.frame || ch.frame, spec.fps || 6, spec.loop, anchor);
        a.flip = mod === "flip";
        a.state = name;
        a.variant = v;
        return a;
      }
      return null;
    }

    room(name, state) {
      const r = this.m.rooms;
      if (!r) return null;
      return this.image(`${r.folder}/${name}/${state}.png`);
    }

    indicator(name) {
      const g = this.m.indicators;
      const img = g && this.image(`${g.folder}/${name}.png`);
      return img ? this._strip(img, g.frame, g.fps, true, [g.frame[0] / 2, g.frame[1]]) : null;
    }

    effect(name) {
      const g = this.m.effects;
      const img = g && this.image(`${g.folder}/${name}.png`);
      return img ? this._strip(img, g.frame, g.fps, false, [g.frame[0] / 2, g.frame[1] / 2]) : null;
    }

    summary() {
      const found = this.report.filter((r) => r.ok).length;
      return { found, missing: this.report.length - found, warnings: this.report.filter((r) => r.note) };
    }
  }
  LS.AssetStore = AssetStore;

  /** Draw frame `i` of an animation with its anchor on (x, y). Whole pixels only. */
  LS.drawAnim = function (ctx, a, i, x, y) {
    const f = a.loop ? i % a.frames : Math.min(i, a.frames - 1);
    const dx = Math.round(x - a.anchor[0]), dy = Math.round(y - a.anchor[1]);
    if (a.flip) {
      ctx.save();
      ctx.translate(dx + a.fw, dy);
      ctx.scale(-1, 1);
      ctx.drawImage(a.img, f * a.fw, 0, a.fw, a.fh, 0, 0, a.fw, a.fh);
      ctx.restore();
    } else {
      ctx.drawImage(a.img, f * a.fw, 0, a.fw, a.fh, dx, dy, a.fw, a.fh);
    }
  };

  // ======================================================================
  // Placeholder painter: deliberately plain, blocky stand-ins.
  // ======================================================================
  const P = (LS.placeholder = {});

  P.palette = {
    wall: "#3a302a", wallLine: "#2a221d",
    floor: { bank: "#e7dcc6", mansion: "#e4d5c0", prison: "#dcd8cb", lab: "#d6dbd2", gauss: "#ded3c4" },
    corridor: "#cdbfa8", lobby: "#e9dcc4", grid: "rgba(58,48,42,0.07)",
    desk: "#9a7752", seat: "#c9b393",
    ops: ["#c8823c", "#b8644a", "#a7883a", "#c26f5e", "#9b6b3f", "#cf9a55"],
    visitors: ["#5f87a2", "#6f9470", "#8a76a0", "#4f8c88", "#7d8ea8", "#9a8a68"],
    skin: "#f0d3b4", outline: "#2b231e",
    state: { ready: "#6f9a63", occupied: "#5a7ea0", needs_prep: "#c89a3c", preparing: "#c89a3c", prep_interrupted: "#b5523b" },
  };

  /*
   * Sizes. The placeholders follow the configured sizes, so they stand in for art at the
   * scale you draw it: u = tile / 16 for the plan, the figure height for people, the
   * indicator frame for icons. Call configure() once with the layout and manifest.
   */
  const SZ = { u: 1, fig: 24, figW: 14, ind: 16, eff: 32 };
  P.configure = function (layout, manifest) {
    const m = manifest || {};
    SZ.u = ((layout && layout.world && layout.world.tile) || 16) / 16;
    SZ.fig = (layout && layout.figure && layout.figure.height) || 24;
    SZ.figW = (layout && layout.figure && layout.figure.width) || 14;
    SZ.ind = ((m.indicators && m.indicators.frame) || [16, 16])[1];
    SZ.eff = ((m.effects && m.effects.frame) || [32, 32])[1];
    return SZ;
  };
  P.sizes = SZ;

  /** Placeholder floor plan generated from layout.js (so it follows your coordinates). */
  P.floorplan = function (ctx, L) {
    const pal = P.palette, W = L.world.width, H = L.world.height, T = L.world.tile;
    const u = T / 16, n = (v) => Math.max(1, Math.round(v * u));
    ctx.fillStyle = pal.wall;
    ctx.fillRect(0, 0, W, H);
    const floor = (r, c) => { ctx.fillStyle = c; ctx.fillRect(r[0], r[1], r[2], r[3]); };
    floor(L.corridor.rect, pal.corridor);
    floor(L.lobby.rect, pal.lobby);
    for (const name in L.rooms) floor(L.rooms[name].rect, pal.floor[name] || "#e4d8c4");
    // tile grid
    ctx.fillStyle = pal.grid;
    const areas = [L.corridor.rect, L.lobby.rect, ...Object.values(L.rooms).map((r) => r.rect)];
    for (const r of areas) {
      for (let x = r[0] + T; x < r[0] + r[2]; x += T) ctx.fillRect(x, r[1], 1, r[3]);
      for (let y = r[1] + T; y < r[1] + r[3]; y += T) ctx.fillRect(r[0], y, r[2], 1);
    }
    // room walls, with a gap at each door
    const wt = n(2);
    ctx.fillStyle = pal.wall;
    for (const name in L.rooms) {
      const R = L.rooms[name], [x, y, w, h] = R.rect;
      ctx.fillRect(x, y, w, wt); ctx.fillRect(x, y + h - wt, w, wt);
      ctx.fillRect(x, y, wt, h); ctx.fillRect(x + w - wt, y, wt, h);
      ctx.fillStyle = pal.floor[name] || "#e4d8c4";
      const [dx, dy] = R.door;
      ctx.fillRect(dx - n(10), dy - n(3), n(20), n(6));
      ctx.fillStyle = pal.wall;
    }
    // lobby wall with opening
    const lb = L.lobby.rect, op = L.lobby.opening, lw = n(3), lo = Math.floor(lw / 2);
    ctx.fillRect(lb[0], lb[1] - lo, op[0] - lb[0], lw);
    ctx.fillRect(op[0] + op[2], lb[1] - lo, lb[0] + lb[2] - op[0] - op[2], lw);
    ctx.fillRect(lb[0] + lb[2] - lo, lb[1], lw, lb[3]);
    // entrance + staff door gaps
    ctx.fillStyle = pal.lobby;
    const en = L.entrance.door;
    ctx.fillRect(en[0] - n(12), en[1] - n(2), n(24), n(18));
    ctx.fillStyle = pal.corridor;
    const sd = L.staffDoor.door;
    ctx.fillRect(sd[0] - n(16), sd[1] - n(10), n(18), n(20));
    // desk and seats
    const d = L.reception.desk;
    ctx.fillStyle = pal.desk; ctx.fillRect(d[0], d[1], d[2], d[3]);
    ctx.fillStyle = "#7d5f40"; ctx.fillRect(d[0], d[1] + d[3] - n(2), d[2], n(2));
    ctx.fillStyle = pal.seat;
    for (const s of L.waitingArea.seats) ctx.fillRect(s[0] - n(14), s[1] - n(2), n(28), n(5));
  };

  /**
   * A tracing template for the artist: the placeholder plan plus every spot from layout.js,
   * at exactly the world size. Returned as a canvas; the viewer offers it as a download.
   */
  P.layoutTemplate = function (L) {
    const c = document.createElement("canvas");
    c.width = L.world.width; c.height = L.world.height;
    const ctx = c.getContext("2d");
    P.floorplan(ctx, L);
    ctx.font = "9px ui-sans-serif, system-ui, sans-serif";
    ctx.textBaseline = "top";
    const fig = L.figure || { width: 14, height: 24 };
    const mark = (p, color, label, person) => {
      const [x, y] = p.map(Math.round);
      ctx.fillStyle = color;
      if (person) {                       // a figure-sized box standing on the point
        ctx.globalAlpha = 0.18;
        ctx.fillRect(x - Math.round(fig.width / 2), y - fig.height, fig.width, fig.height);
        ctx.globalAlpha = 1;
      }
      ctx.fillRect(x - 3, y, 7, 1); ctx.fillRect(x, y - 3, 1, 7);
      if (label) { ctx.fillStyle = "#1d1814"; ctx.fillText(label, x + 4, y + 2); }
    };
    for (const n in L.rooms) {
      const R = L.rooms[n];
      ctx.fillStyle = "#1d1814";
      ctx.fillText(`${R.label}  ${R.rect[2]} x ${R.rect[3]}`, R.rect[0] + 6, R.rect[1] + R.rect[3] - 13);
      mark(R.groupSpot, "#2f6f8f", "group", true);
      mark(R.hintSpot, "#9a7752", "hint", true);
      mark(R.prepSpot, "#9a7752", "prep", true);
      mark(R.briefGroup, "#2f6f8f", "brief", true);
      mark(R.briefOperator, "#9a7752", "", true);
      mark(R.door, "#c0573e", "door");
    }
    L.waitingArea.seats.forEach((s) => mark(s, "#7a5f9a", "", true));
    L.reception.operatorSpots.forEach((s) => mark(s, "#9a7752", "", true));
    mark(L.entrance.door, "#c0573e", "entrance");
    mark(L.staffDoor.door, "#c0573e", "staff");
    return c;
  };

  /** Placeholder room state: a quiet tint and a status lamp next to the door. */
  P.roomState = function (ctx, R, state, t, opts = {}) {
    const pal = P.palette, [x, y, w, h] = R.rect, u = SZ.u, n = (v) => Math.max(1, Math.round(v * u));
    if (opts.tint !== false) {
      const tint = { occupied: "rgba(90,126,160,0.10)", needs_prep: "rgba(200,154,60,0.14)",
                     preparing: "rgba(200,154,60,0.10)", prep_interrupted: "rgba(181,82,59,0.16)" }[state];
      if (tint) { ctx.fillStyle = tint; ctx.fillRect(x + 2, y + 2, w - 4, h - 4); }
      if (state === "preparing") {           // diagonal hatch while being prepared
        ctx.fillStyle = "rgba(200,154,60,0.18)";
        const step = n(8);
        for (let k = -h; k < w; k += step) for (let j = 0; j < h - 4; j += 2) {
          const px = x + 2 + k + j;
          if (px > x + 1 && px < x + w - 2) ctx.fillRect(px, y + 2 + j, 1, 2);
        }
      }
    }
    if (opts.lamp !== false) {
      const [dx, dy] = R.door;
      ctx.fillStyle = pal.outline; ctx.fillRect(dx + n(11), dy - n(3), n(6), n(6));
      ctx.fillStyle = pal.state[state] || pal.state.ready; ctx.fillRect(dx + n(11) + 1, dy - n(3) + 1, n(6) - 2, n(6) - 2);
    }
  };

  /**
   * Placeholder character: a blocky person designed on a 24 px grid and scaled to the
   * configured figure height, feet on (x, y).
   * kind "op" | "vis"; action: idle, walk, briefing, giving_hint, preparing, waiting,
   * celebrating, disappointed, listening, playing; dir: up/down/left/right; frame: int.
   */
  P.character = function (ctx, x, y, kind, pick, action, dir, frame) {
    const pal = P.palette;
    const body = (kind === "op" ? pal.ops : pal.visitors)[pick % 6];
    x = Math.round(x); y = Math.round(y);
    const s = SZ.fig / 24;
    // rect in design units relative to the feet, snapped edge by edge so parts stay joined
    const R = (dx, dy, w, h) => {
      const x0 = Math.round(dx * s), y0 = Math.round(dy * s);
      ctx.fillRect(x + x0, y + y0, Math.max(1, Math.round((dx + w) * s) - x0), Math.max(1, Math.round((dy + h) * s) - y0));
    };
    const walking = action === "walk";
    const bob = walking ? (frame % 2) : (action === "celebrating" ? (frame % 2) * 2 : 0);
    const o = pal.outline;
    ctx.fillStyle = "rgba(43,35,30,0.22)";        // shadow
    R(-5, -1, 10, 2);
    const top = -22 - bob;
    ctx.fillStyle = o;                            // legs
    const step = walking ? (frame % 2 ? 1 : -1) : 0;
    R(-3, -5 - bob, 2, 5);
    R(1, -5 - bob, 2, 5);
    if (walking) R(-3 + step, -2, 2, 2);
    ctx.fillStyle = o; R(-5, top + 8, 10, 11);    // body
    ctx.fillStyle = body; R(-4, top + 9, 8, 9);
    if (kind === "op") { ctx.fillStyle = "#f3e6cf"; R(-1, top + 10, 2, 6); } // staff apron stripe
    ctx.fillStyle = o; R(-4, top, 8, 9);          // head
    ctx.fillStyle = pal.skin; R(-3, top + 1, 6, 7);
    ctx.fillStyle = o;
    if (dir === "down" || !dir) { R(-2, top + 4, 1, 1); R(1, top + 4, 1, 1); }
    else if (dir === "left") R(-3, top + 4, 1, 1);
    else if (dir === "right") R(2, top + 4, 1, 1);
    else { ctx.fillStyle = body; R(-3, top + 1, 6, 3); }
    ctx.fillStyle = o;                            // arms / action marks
    const wave = frame % 2;
    if (action === "celebrating") { R(-6, top + 3 - wave, 1, 6); R(5, top + 3 - wave, 1, 6); }
    else if (action === "briefing" && kind === "op") R(5, top + 9 + wave, 3, 1);
    else if (action === "giving_hint") R(5, top + 8 + wave, 2, 1);
    else if (action === "preparing") { R(5, top + 10, 1, 9); ctx.fillStyle = "#a8873d"; R(4 + wave, -2, 3, 2); }
    else if (action === "disappointed") R(-2, top + 6, 4, 1);
  };

  // tiny 5x5 glyphs for placeholder indicators
  const GLYPH = {
    "?": ["01110", "00010", "00110", "00000", "00100"],
    "!": ["00100", "00100", "00100", "00000", "00100"],
    "…": ["00000", "00000", "00000", "00000", "10101"],
    "B": ["11110", "10001", "11110", "10001", "11110"],
    "W": ["10001", "10001", "10101", "11011", "10001"],
    "+": ["00100", "00100", "11111", "00100", "00100"],
    "x": ["10001", "01010", "00100", "01010", "10001"],
    "v": ["00000", "00001", "00010", "10100", "01000"],
    "P": ["11110", "10001", "11110", "10000", "10000"],
  };
  P.indicatorStyle = {
    briefing: ["B", "#5a7ea0"], hint_requested: ["?", "#c8823c"], hint_in_progress: ["…", "#c8823c"],
    waiting: ["W", "#8a7a66"], preparing: ["P", "#a8873d"], interrupted: ["!", "#b5523b"],
    game_success: ["v", "#5f8f55"], game_timeout: ["x", "#b5523b"],
  };

  /** Placeholder indicator: a speech bubble with a glyph, bottom centre at (x, y). The
      glyph pixel size follows the indicator frame (16 px frame -> 1, 24 px -> 2...). */
  P.indicator = function (ctx, name, x, y, frame) {
    const [g, color] = P.indicatorStyle[name] || ["?", "#555"];
    const q = Math.max(1, Math.round(SZ.ind / 16));
    x = Math.round(x); y = Math.round(y) - (name === "hint_requested" && frame % 2 ? q : 0);
    const size = 9 * q, L = x - Math.floor(size / 2), T = y - size - q;
    ctx.fillStyle = P.palette.outline; ctx.fillRect(L - 1, T - 1, size + 2, size + 2); ctx.fillRect(x - q, y - q, 2 * q, q);
    ctx.fillStyle = "#fbf6ec"; ctx.fillRect(L, T, size, size);
    ctx.fillStyle = color;
    const rows = GLYPH[g];
    for (let r = 0; r < 5; r++) for (let c = 0; c < 5; c++) if (rows[r][c] === "1") ctx.fillRect(L + 2 * q + c * q, T + 2 * q + r * q, q, q);
  };

  /** Placeholder effect: four pixels flying out and fading, progress p in [0, 1]. */
  P.effect = function (ctx, name, x, y, p) {
    const color = { task_start: "#5a7ea0", task_done: "#6f9a63", interrupt: "#b5523b",
                    arrive: "#8a7a66", success: "#d2a43c", timeout: "#8a7a66" }[name] || "#555";
    const u = SZ.eff / 32, d = Math.max(2, Math.round(2 * u));
    const r = Math.round((3 + p * 7) * u);
    ctx.globalAlpha = 1 - p;
    ctx.fillStyle = color;
    x = Math.round(x); y = Math.round(y);
    for (const [ax, ay] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) ctx.fillRect(x + ax * r, y + ay * r, d, d);
    if (name === "success") for (const [ax, ay] of [[1, 1], [-1, 1], [1, -1], [-1, -1]]) { const h = Math.max(1, d >> 1); ctx.fillRect(x + ax * (r - d), y + ay * (r - d), h, h); }
    ctx.globalAlpha = 1;
  };
})();
