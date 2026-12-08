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

    /** Flag strips whose width is not a whole number of frames. */
    checkStrips() {
      const ch = (this.m.character || {}).frame || [32, 32];
      for (const r of this.report) {
        if (!r.ok) continue;
        const img = this.images.get(r.path);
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

  /** Placeholder floor plan generated from layout.js (so it follows your coordinates). */
  P.floorplan = function (ctx, L) {
    const pal = P.palette, W = L.world.width, H = L.world.height, T = L.world.tile;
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
    // walls between areas: draw room outlines 3px, leave door gaps
    ctx.fillStyle = pal.wall;
    for (const name in L.rooms) {
      const R = L.rooms[name], [x, y, w, h] = R.rect;
      ctx.fillRect(x, y, w, 2); ctx.fillRect(x, y + h - 2, w, 2);
      ctx.fillRect(x, y, 2, h); ctx.fillRect(x + w - 2, y, 2, h);
      // door gap
      ctx.fillStyle = pal.floor[name] || "#e4d8c4";
      const [dx, dy] = R.door;
      ctx.fillRect(dx - 10, dy - 3, 20, 6);
      ctx.fillStyle = pal.wall;
    }
    // lobby wall with opening
    const lb = L.lobby.rect, op = L.lobby.opening;
    ctx.fillRect(lb[0], lb[1] - 1, op[0] - lb[0], 3);
    ctx.fillRect(op[0] + op[2], lb[1] - 1, lb[0] + lb[2] - op[0] - op[2], 3);
    ctx.fillRect(lb[0] + lb[2] - 1, lb[1], 3, lb[3]);
    // entrance + staff door gaps
    ctx.fillStyle = pal.lobby;
    const en = L.entrance.door;
    ctx.fillRect(en[0] - 12, en[1] - 2, 24, 18);
    ctx.fillStyle = pal.corridor;
    const sd = L.staffDoor.door;
    ctx.fillRect(sd[0] - 16, sd[1] - 10, 18, 20);
    // desk and seats
    const d = L.reception.desk;
    ctx.fillStyle = pal.desk; ctx.fillRect(d[0], d[1], d[2], d[3]);
    ctx.fillStyle = "#7d5f40"; ctx.fillRect(d[0], d[1] + d[3] - 2, d[2], 2);
    ctx.fillStyle = pal.seat;
    for (const s of L.waitingArea.seats) ctx.fillRect(s[0] - 14, s[1] - 2, 28, 5);
  };

  /** Placeholder room state: a quiet tint and a status lamp next to the door. */
  P.roomState = function (ctx, R, state, t) {
    const pal = P.palette, [x, y, w, h] = R.rect;
    const tint = { occupied: "rgba(90,126,160,0.10)", needs_prep: "rgba(200,154,60,0.14)",
                   preparing: "rgba(200,154,60,0.10)", prep_interrupted: "rgba(181,82,59,0.16)" }[state];
    if (tint) { ctx.fillStyle = tint; ctx.fillRect(x + 2, y + 2, w - 4, h - 4); }
    if (state === "preparing") {           // diagonal hatch while being prepared
      ctx.fillStyle = "rgba(200,154,60,0.18)";
      for (let k = -h; k < w; k += 8) for (let j = 0; j < h - 4; j += 2) {
        const px = x + 2 + k + j;
        if (px > x + 1 && px < x + w - 2) ctx.fillRect(px, y + 2 + j, 1, 2);
      }
    }
    const [dx, dy] = R.door;
    ctx.fillStyle = pal.outline; ctx.fillRect(dx + 11, dy - 3, 6, 6);
    ctx.fillStyle = pal.state[state] || pal.state.ready; ctx.fillRect(dx + 12, dy - 2, 4, 4);
  };

  /**
   * Placeholder character, about 12 x 24 px, feet on (x, y).
   * kind "op" | "vis"; action: idle, walk, briefing, giving_hint, preparing, waiting,
   * celebrating, disappointed, listening, playing; dir: up/down/left/right; frame: int.
   */
  P.character = function (ctx, x, y, kind, pick, action, dir, frame) {
    const pal = P.palette;
    const body = (kind === "op" ? pal.ops : pal.visitors)[pick % 6];
    x = Math.round(x); y = Math.round(y);
    const walking = action === "walk";
    const bob = walking ? (frame % 2) : (action === "celebrating" ? (frame % 2) * 2 : 0);
    const o = pal.outline;
    // shadow
    ctx.fillStyle = "rgba(43,35,30,0.22)";
    ctx.fillRect(x - 5, y - 1, 10, 2);
    const top = y - 22 - bob;
    // legs
    ctx.fillStyle = o;
    const step = walking ? (frame % 2 ? 1 : -1) : 0;
    ctx.fillRect(x - 3, y - 5 - bob, 2, 5 + (step > 0 ? 0 : 0));
    ctx.fillRect(x + 1, y - 5 - bob, 2, 5);
    if (walking) { ctx.fillRect(x - 3 + step, y - 2, 2, 2); }
    // body
    ctx.fillStyle = o; ctx.fillRect(x - 5, top + 8, 10, 11);
    ctx.fillStyle = body; ctx.fillRect(x - 4, top + 9, 8, 9);
    if (kind === "op") { ctx.fillStyle = "#f3e6cf"; ctx.fillRect(x - 1, top + 10, 2, 6); } // staff apron stripe
    // head
    ctx.fillStyle = o; ctx.fillRect(x - 4, top, 8, 9);
    ctx.fillStyle = pal.skin; ctx.fillRect(x - 3, top + 1, 6, 7);
    ctx.fillStyle = o;
    if (dir === "down" || !dir) { ctx.fillRect(x - 2, top + 4, 1, 1); ctx.fillRect(x + 1, top + 4, 1, 1); }
    else if (dir === "left") ctx.fillRect(x - 3, top + 4, 1, 1);
    else if (dir === "right") ctx.fillRect(x + 2, top + 4, 1, 1);
    else { ctx.fillStyle = body; ctx.fillRect(x - 3, top + 1, 6, 3); }
    // arms / action marks
    ctx.fillStyle = o;
    const wave = frame % 2;
    if (action === "celebrating") { ctx.fillRect(x - 6, top + 3 - wave, 1, 6); ctx.fillRect(x + 5, top + 3 - wave, 1, 6); }
    else if (action === "briefing" && kind === "op") ctx.fillRect(x + 5, top + 9 + wave, 3, 1);
    else if (action === "giving_hint") ctx.fillRect(x + 5, top + 8 + wave, 2, 1);
    else if (action === "preparing") { ctx.fillRect(x + 5, top + 10, 1, 9); ctx.fillStyle = "#a8873d"; ctx.fillRect(x + 4 + wave, y - 2, 3, 2); }
    else if (action === "disappointed") ctx.fillRect(x - 2, top + 6, 4, 1);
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

  /** Placeholder indicator: a 9x9 speech bubble with a glyph, bottom centre at (x, y). */
  P.indicator = function (ctx, name, x, y, frame) {
    const [g, color] = P.indicatorStyle[name] || ["?", "#555"];
    x = Math.round(x); y = Math.round(y) - (name === "hint_requested" && frame % 2 ? 1 : 0);
    const L = x - 4, T = y - 10;
    ctx.fillStyle = P.palette.outline; ctx.fillRect(L - 1, T - 1, 11, 11); ctx.fillRect(x - 1, y, 2, 1);
    ctx.fillStyle = "#fbf6ec"; ctx.fillRect(L, T, 9, 9);
    ctx.fillStyle = color;
    const rows = GLYPH[g];
    for (let r = 0; r < 5; r++) for (let c = 0; c < 5; c++) if (rows[r][c] === "1") ctx.fillRect(L + 2 + c, T + 2 + r, 1, 1);
  };

  /** Placeholder effect: four pixels flying out and fading, progress p in [0, 1]. */
  P.effect = function (ctx, name, x, y, p) {
    const color = { task_start: "#5a7ea0", task_done: "#6f9a63", interrupt: "#b5523b",
                    arrive: "#8a7a66", success: "#d2a43c", timeout: "#8a7a66" }[name] || "#555";
    const r = 3 + Math.round(p * 7);
    ctx.globalAlpha = 1 - p;
    ctx.fillStyle = color;
    x = Math.round(x); y = Math.round(y);
    for (const [ax, ay] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) ctx.fillRect(x + ax * r, y + ay * r, 2, 2);
    if (name === "success") for (const [ax, ay] of [[1, 1], [-1, 1], [1, -1], [-1, -1]]) ctx.fillRect(x + ax * (r - 2), y + ay * (r - 2), 1, 1);
    ctx.globalAlpha = 1;
  };
})();
