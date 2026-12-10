/*
 * Live Simulation: app (DOM, playback clock, inspector, event log, side-by-side mode).
 *
 * One shared clock t drives every visible replay. In compare mode the Base and Smart runs
 * of the same day (same bookings, same groups: common random numbers) are drawn at the
 * same t, either side by side or, when two worlds would be too small to read (laptops),
 * one at a time with a Base | Smart switch and both KPI rows always visible.
 *
 * URL parameters: ?mode=base|smart|compare &day=0..6 &t=<minutes from 10:00>
 *                 &view=split|switch (compare layout; default: chosen from the window size)
 *                 &speed=<sim min per s> &labels=all|selected|none &layout=1 &still=1
 */
(function () {
  "use strict";
  const LS = window.LS, U = LS.util;
  LS.UI_FONT = 'ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

  const DATA = window.REPLAY_DATA, LAYOUT = window.FLOOR_LAYOUT, MANIFEST = window.ASSET_MANIFEST || {};
  const $ = (id) => document.getElementById(id);
  const POLICY_LABEL = { base: "Base policy", smart: "Smart policy" };
  const SPEEDS = [0.5, 1, 2, 5, 10, 20];
  const DAY_FULL = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  /* Auto layout of compare mode: side by side only when each world still gets this many
     CSS px per world px AND is drawn pixel-crisp (a whole-number scale, not shrunk). Below
     that labels switch off and pixel art blurs, so the Switch view is used instead. */
  const SPLIT_MIN_SCALE = 0.9;

  const params = new URLSearchParams(location.search);
  const S = {
    mode: ["base", "smart", "compare"].includes(params.get("mode")) ? params.get("mode") : "smart",
    day: U.clamp(parseInt(params.get("day") ?? "5", 10) || 0, 0, 6),
    t: 0, playing: false,
    speed: SPEEDS.includes(+params.get("speed")) ? +params.get("speed") : 1,
    focus: null,              // policy whose events/inspector are shown
    selection: null,
    tStart: 0, tEnd: 750,
    debug: params.get("layout") === "1",
    labels: params.get("labels") || "all",
    still: params.get("still") === "1",
    side: window.innerWidth > 1100,   // details panel docked (single policy / switch view)
    drawer: false,                    // details panel open as a drawer (side-by-side view)
    cview: ["split", "switch"].includes(params.get("view")) ? params.get("view") : "auto",
    view: null,                       // compare layout in use: "split" | "switch" | null
  };
  const stages = {};          // policy -> {replay, viewer, el, kpiEl, box, off}
  let assets = null;

  // ---------------------------------------------------------------- boot
  if (!DATA || !LAYOUT) {
    document.body.innerHTML = `<p style="padding:24px;font:14px system-ui">Missing data. Run <code>python3 export_replay.py</code> from the project folder, then reload this page.</p>`;
    return;
  }

  const ready = (async function boot() {
    assets = new LS.AssetStore(MANIFEST, "../assets/", LAYOUT);
    await assets.load();
    buildStaticUI();
    setDay(S.day, false);
    const t0 = parseFloat(params.get("t"));
    if (!Number.isNaN(t0)) seek(t0);
    requestAnimationFrame(loop);
  })();

  // ---------------------------------------------------------------- setup
  function policiesFor(mode) { return mode === "compare" ? ["base", "smart"] : [mode]; }

  function buildStaticUI() {
    $("subtitle").textContent = `Week ${DATA.meta.week + 1} · seed ${DATA.meta.seed} · replay of the Python simulation, nothing re-simulated`;
    const daySeg = $("daySeg");
    DATA.meta.days.forEach((d, i) => {
      const b = document.createElement("button");
      b.type = "button"; b.setAttribute("role", "radio"); b.textContent = d; b.dataset.day = i;
      b.title = DAY_FULL[i];
      b.onclick = () => setDay(i);
      daySeg.appendChild(b);
    });
    $("modeSeg").querySelectorAll("button").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
    const spSeg = $("speedSeg");
    SPEEDS.forEach((s) => {
      const b = document.createElement("button");
      b.type = "button"; b.setAttribute("role", "radio"); b.textContent = String(s); b.dataset.speed = s;
      b.onclick = () => { S.speed = s; syncControls(); };
      spSeg.appendChild(b);
    });
    $("btnPlay").onclick = togglePlay;
    $("btnNext").onclick = () => step(1);
    $("btnPrev").onclick = () => step(-1);
    $("btnRestart").onclick = restart;
    $("btnLayout").onclick = () => { S.debug = !S.debug; syncControls(); };
    $("btnSide").onclick = togglePanel;
    $("btnSplit").onclick = toggleSplit;
    $("labelsSel").value = S.labels;
    $("labelsSel").onchange = (e) => { S.labels = e.target.value; Object.values(stages).forEach((s) => (s.viewer.opts.labels = S.labels)); };
    $("btnReload").onclick = reloadArt;
    $("btnTemplate").onclick = downloadTemplate;
    const scrub = $("scrub");
    scrub.addEventListener("input", () => { S.playing = false; seek(parseFloat(scrub.value)); syncControls(); });
    document.addEventListener("keydown", onKey);
    new ResizeObserver(fit).observe($("stages"));
    renderAssetSummary();
  }

  function setMode(mode) {
    S.mode = mode;
    S.drawer = false;
    setDay(S.day, true);
  }

  function panelOpen() { return S.view === "split" ? S.drawer : S.side; }
  function togglePanel() {
    if (S.view === "split") S.drawer = !S.drawer; else S.side = !S.side;
    syncControls(); fit();
  }
  function toggleSplit() {
    if (S.mode !== "compare") return;
    S.cview = S.view === "split" ? "switch" : "split";
    fit(); syncControls(); renderUI(true);
  }
  /** Compare / switch view: which policy is in focus (picture, log, inspector). */
  function showPolicy(pol) {
    if (!stages[pol]) return;
    S.focus = pol;
    buildLogTabs();
    fit();
    renderUI(true);
  }

  function setDay(day, keepTime = false) {
    const prevT = S.t;
    S.day = day;
    const host = $("stages");
    host.innerHTML = "";
    for (const k of Object.keys(stages)) delete stages[k];
    const pols = policiesFor(S.mode);
    for (const pol of pols) {
      const replay = new LS.Replay(DATA.runs[pol][day], DATA.meta, pol);
      const el = document.createElement("section");
      el.className = "stage";
      el.dataset.policy = pol;
      el.innerHTML = `<div class="stage-head"><h2><button type="button" class="pol" role="radio" title="Show the ${POLICY_LABEL[pol].toLowerCase()} (T switches)">${POLICY_LABEL[pol]}</button></h2><div class="kpis"></div></div><div class="canvas-box"><canvas></canvas></div>`;
      el.querySelector(".pol").onclick = () => showPolicy(pol);
      host.appendChild(el);
      const canvas = el.querySelector("canvas");
      const viewer = new LS.Viewer(canvas, LAYOUT, assets, {
        labels: S.labels, debug: S.debug, still: S.still, reduceMotion: prefersReduced,
      });
      viewer.setReplay(replay);
      canvas.addEventListener("click", (ev) => onCanvasClick(pol, ev));
      canvas.addEventListener("mousemove", (ev) => { if (S.debug) viewer.hover = viewer.toWorld(ev); });
      canvas.addEventListener("mouseleave", () => (viewer.hover = null));
      stages[pol] = { replay, viewer, el, kpiEl: el.querySelector(".kpis"), box: el.querySelector(".canvas-box"), lastBatch: -2 };
    }
    S.focus = pols.includes(S.focus) ? S.focus : pols[pols.length - 1];
    const reps = pols.map((p) => stages[p].replay);
    S.tStart = Math.floor(Math.min(0, ...reps.map((r) => r.tFirst))) - 1;
    S.tEnd = Math.max(...reps.map((r) => r.tLast)) + LAYOUT.motion.tail;
    const scrub = $("scrub");
    scrub.min = S.tStart; scrub.max = S.tEnd;
    S.selection = null;
    S.t = keepTime ? U.clamp(prevT, S.tStart, S.tEnd) : S.tStart;
    buildLogTabs();
    drawMarks();
    syncControls();
    fit();
    renderUI(true);
    history.replaceState(null, "", `?mode=${S.mode}&day=${S.day}${S.mode === "compare" && S.cview !== "auto" ? "&view=" + S.cview : ""}`);
  }

  /** CSS px per world px the viewer will really use for a box of this size. */
  function usableScale(cssW, cssH) {
    const dpr = window.devicePixelRatio || 1;
    const f = Math.min(cssW / LAYOUT.world.width, cssH / LAYOUT.world.height) * dpr;
    return { scale: (f >= 1 ? Math.floor(f) : f) / dpr, crisp: f >= 1 };
  }

  /** Best side-by-side arrangement for the window: row or column, and its scale. The
      details panel is a drawer in that view, so the full width counts. */
  function measureSplit() {
    const aw = $("app").clientWidth, hh = $("stages").clientHeight;
    const head = 64, gap = 14, pad = 28;
    const row = usableScale((aw - pad - gap) / 2, hh - pad - head);
    const col = usableScale(aw - pad, (hh - pad - gap) / 2 - head);
    const best = col.scale > row.scale ? Object.assign(col, { dir: "column" }) : Object.assign(row, { dir: "row" });
    best.readable = best.crisp && best.scale >= SPLIT_MIN_SCALE;
    return best;
  }

  function fit() {
    const host = $("stages"), app = $("app");
    let view = null, dir = "";
    if (S.mode === "compare") {
      const m = measureSplit();
      view = S.cview === "auto" ? (m.readable ? "split" : "switch") : S.cview;
      if (view === "split") dir = m.dir;
    }
    S.view = view;
    app.dataset.cview = view || "none";
    app.dataset.side = panelOpen() ? "open" : "closed";
    host.style.flexDirection = dir;
    for (const [pol, s] of Object.entries(stages)) {
      s.off = view === "switch" && pol !== S.focus;
      s.el.classList.toggle("off", s.off);
      s.el.querySelector(".pol").setAttribute("aria-checked", String(view === "switch" ? !s.off : pol === S.focus));
    }
    for (const s of Object.values(stages)) {
      if (s.off) continue;
      const b = s.box.getBoundingClientRect();
      s.viewer.resize(b.width, b.height);
    }
    syncControls();
    drawMarks();
  }

  // ---------------------------------------------------------------- clock
  let lastNow = null, lastUI = 0;
  function loop(now) {
    if (lastNow !== null && S.playing) {
      const dt = Math.min(0.1, (now - lastNow) / 1000);
      S.t += dt * S.speed;
      if (S.t >= S.tEnd) { S.t = S.tEnd; S.playing = false; syncControls(); }
    }
    lastNow = now;
    for (const s of Object.values(stages)) if (!s.off) s.viewer.render(S.t, now);
    if (now - lastUI > 90) { renderUI(false); lastUI = now; }
    requestAnimationFrame(loop);
  }

  function seek(t) {
    S.t = U.clamp(t, S.tStart, S.tEnd);
    for (const s of Object.values(stages)) if (!s.off) s.viewer.render(S.t);
    renderUI(true);
  }

  function togglePlay() {
    if (!S.playing && S.t >= S.tEnd) S.t = S.tStart;
    S.playing = !S.playing;
    syncControls();
  }

  function restart() { S.t = S.tStart; seek(S.t); }

  /** Jump to the next / previous moment at which any visible replay has an event. */
  function step(dir) {
    S.playing = false;
    const cands = Object.values(stages).map((s) => (dir > 0 ? s.replay.nextTime(S.t) : s.replay.prevTime(S.t))).filter((x) => x !== null);
    if (cands.length) seek(dir > 0 ? Math.min(...cands) : Math.max(...cands));
    syncControls();
  }

  function onKey(e) {
    if (e.target.closest("input, select, textarea") && e.key !== " ") return;
    if (e.key === " ") { e.preventDefault(); togglePlay(); }
    else if (e.key === "ArrowRight") { e.preventDefault(); step(1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); step(-1); }
    else if (e.key === "Home") { e.preventDefault(); restart(); }
    else if (e.key === "l" || e.key === "L") { S.debug = !S.debug; syncControls(); }
    else if (e.key === "d" || e.key === "D") togglePanel();
    else if ((e.key === "t" || e.key === "T") && S.mode === "compare") showPolicy(S.focus === "base" ? "smart" : "base");
    else if ((e.key === "v" || e.key === "V") && S.mode === "compare") toggleSplit();
    else if (e.key === "Escape") { S.selection = null; applySelection(); }
  }

  function syncControls() {
    const app = $("app");
    app.dataset.mode = S.mode === "compare" ? "compare" : "single";
    app.dataset.side = panelOpen() ? "open" : "closed";
    app.dataset.debug = S.debug ? "on" : "off";
    $("modeSeg").querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.mode === S.mode)));
    $("daySeg").querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(+b.dataset.day === S.day)));
    $("speedSeg").querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(+b.dataset.speed === S.speed)));
    const play = $("btnPlay");
    play.querySelector("use").setAttribute("href", S.playing ? "#i-pause" : "#i-play");
    play.querySelector(".sr").textContent = S.playing ? "Pause" : "Play";
    play.setAttribute("aria-pressed", "false");
    $("btnLayout").setAttribute("aria-pressed", String(S.debug));
    $("btnSide").setAttribute("aria-pressed", String(panelOpen()));
    const split = $("btnSplit");
    split.hidden = S.mode !== "compare";
    split.setAttribute("aria-pressed", String(S.view === "split"));
    split.title = S.view === "split" ? "Switch view: one policy at a time, full size (V)" : "Side by side (V)";
    for (const s of Object.values(stages)) s.viewer.opts.debug = S.debug;
  }

  // ---------------------------------------------------------------- UI per tick
  function renderUI(force) {
    $("clock").textContent = U.clock(S.t);
    const focus = stages[S.focus];
    const closed = S.t >= Math.max(...Object.values(stages).map((s) => s.replay.tLast));
    $("clockSub").textContent = `${DAY_FULL[S.day]}${closed ? " · closed" : S.t < 0 ? " · before opening" : S.t > DATA.meta.close ? " · overtime" : ""}`;
    const scrub = $("scrub");
    if (document.activeElement !== scrub || S.playing) scrub.value = S.t;
    scrub.setAttribute("aria-valuetext", U.clock(S.t));
    let changed = force;
    for (const s of Object.values(stages)) {
      const bi = s.replay.indexAt(S.t);
      if (bi !== s.lastBatch) { s.lastBatch = bi; changed = true; }
    }
    renderKpis();
    if (changed) renderLog(focus);
    renderInspector();
  }

  function kpiValues(s) {
    const k = s.replay.kpiAt(S.t), st = s.replay.stateAt(S.t);
    let waiting = 0, playing = 0;
    for (const id in st.g) { const g = st.g[id]; if (g.s === "waiting" || g.s === "briefed") waiting++; else if (g.s === "in_game") playing++; }
    let busy = 0, on = 0;
    for (const id in st.o) { const o = st.o[id]; if (o.on) { on++; if (o.task !== "idle") busy++; } }
    return {
      waiting, playing, busy, on, games: k.games, wins: k.wins,
      delay: k.delayN ? k.delaySum / k.delayN : null, interrupts: k.interrupts,
      hintWait: k.hints ? k.hintWaitSum / k.hints : null,
    };
  }

  function renderKpis() {
    const vals = {};
    for (const [pol, s] of Object.entries(stages)) vals[pol] = kpiValues(s);
    const cmp = S.mode === "compare";
    for (const [pol, s] of Object.entries(stages)) {
      const v = vals[pol], other = cmp ? vals[pol === "base" ? "smart" : "base"] : null;
      const cls = (a, b, lowerBetter = true) => (!other || a == null || b == null || Math.abs(a - b) < 1e-9 ? "" : (a < b) === lowerBetter ? "better" : "worse");
      const f1 = (x) => (x == null ? "–" : x.toFixed(1));
      const html =
        `<span>Waiting <b>${v.waiting}</b></span>` +
        `<span>Playing <b>${v.playing}</b></span>` +
        `<span>Staff busy <b>${v.busy}/${v.on}</b></span>` +
        `<span>Games <b>${v.games}</b> · solved <b>${v.wins}</b></span>` +
        `<span class="${cls(v.delay, other && other.delay)}">Avg start delay <b>${f1(v.delay)}</b> min</span>` +
        `<span class="${cls(v.interrupts, other && other.interrupts)}">Prep interruptions <b>${v.interrupts}</b></span>` +
        `<span class="${cls(v.hintWait, other && other.hintWait)}">Hint wait <b>${v.hintWait == null ? "–" : v.hintWait.toFixed(2)}</b> min</span>`;
      if (s.kpiEl._html !== html) { s.kpiEl.innerHTML = html; s.kpiEl._html = html; }
    }
  }

  // ---------------------------------------------------------------- event log
  const EVENT_CAT = {
    arrive: "arrival", brief_start: "game", brief_end: "game", game_start: "game", stage_start: "game",
    game_end: "game", hint_request: "hint", offer_declined: "hint", hint_cancel: "hint", hint_start: "hint",
    hint_end: "hint", prep_start: "prep", prep_end: "prep", prep_interrupt: "interrupt", shift_start: "shift",
    shift_end: "shift", finish_task: "shift", stay_on: "shift", leave: "shift", transfer: "shift", day_end: "shift",
  };

  function roomLabel(replay, idx) { return LAYOUT.rooms[replay.roomName(idx)].label; }

  function fmtEvent(e, R) {
    const g = (id) => `group ${id}`, G = (id) => `Group ${id}`, op = (id) => `Op ${id}`;
    switch (e.k) {
      case "arrive": {
        const info = R.groups.get(e.g);
        return `${G(e.g)} (${info.size}) arrives for ${roomLabel(R, info.room)}, ${U.clock(info.slot_t)} slot`;
      }
      case "brief_start": return `${op(e.o)} starts briefing ${g(e.g)}${e.room_ready ? "" : " · room not ready yet"}`;
      case "brief_end": return `${G(e.g)} is briefed${e.waits_room ? " · waits for the room" : ""}`;
      case "game_start": return `${G(e.g)} starts ${roomLabel(R, e.r)} · delay ${e.delay.toFixed(1)} min`;
      case "stage_start": return e.stage === 1 ? null : `${G(e.g)} reaches stage ${e.stage}`;
      case "hint_request": return e.src === "offer" ? `${G(e.g)} accepts an offered hint` : `${G(e.g)} asks for a hint`;
      case "offer_declined": return `${G(e.g)} declines a hint offer`;
      case "hint_cancel": return `${G(e.g)} solves the stage before its hint`;
      case "hint_start": return `${op(e.o)} gives ${g(e.g)} a hint · waited ${e.wait.toFixed(1)} min`;
      case "hint_end": return `${op(e.o)} finishes the hint for ${g(e.g)}`;
      case "game_end": return e.ok ? `${G(e.g)} escapes ${roomLabel(R, e.r)} in ${e.played.toFixed(1)} min` : `${G(e.g)} runs out of time in ${roomLabel(R, e.r)}`;
      case "prep_start": return `${op(e.o)} ${e.resume ? "resumes preparing" : "prepares"} ${roomLabel(R, e.r)}`;
      case "prep_end": return `${roomLabel(R, e.r)} is ready`;
      case "prep_interrupt": return `${op(e.o)} stops preparing ${roomLabel(R, e.r)} (${e.reason === "hint" ? "a hint is needed" : "shift ends"}) · ${e.left.toFixed(1)} min left`;
      case "shift_start": return `${op(e.o)} starts the ${e.shift} shift`;
      case "shift_end": return `${op(e.o)}'s shift ends`;
      case "finish_task": return `${op(e.o)} finishes the ${e.task === "hint" ? "hint" : "briefing"} before leaving`;
      case "stay_on": return `${op(e.o)} stays on: nobody to take over`;
      case "leave": return `${op(e.o)} goes home`;
      case "transfer": return `${G(e.g)} handed over from ${op(e.o)} to ${op(e.to)}`;
      case "day_end": return `Day closes · ${e.overtime > 0 ? e.overtime.toFixed(1) + " min after 22:30" : "on time"}`;
      default: return e.k;
    }
  }
  LS.fmtEvent = fmtEvent;

  function buildLogTabs() {
    const seg = $("logSeg");
    const pols = policiesFor(S.mode);
    seg.hidden = pols.length < 2;
    seg.innerHTML = "";
    for (const p of pols) {
      const b = document.createElement("button");
      b.type = "button"; b.setAttribute("role", "radio"); b.textContent = p === "base" ? "Base" : "Smart";
      b.setAttribute("aria-checked", String(p === S.focus));
      b.onclick = () => showPolicy(p);
      seg.appendChild(b);
    }
  }

  const LOG_WINDOW = 160;
  function renderLog(s) {
    const log = $("log");
    const R = s.replay, bi = R.indexAt(S.t);
    const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    const upto = bi < 0 ? 0 : R.events.findIndex((e) => e.b > bi);
    const end = upto === -1 ? R.events.length : upto;
    const items = [];
    for (let i = end - 1; i >= 0 && items.length < LOG_WINDOW; i--) {
      const e = R.events[i];
      const text = fmtEvent(e, R);
      if (text) items.push([e, text]);
    }
    items.reverse();
    const frag = document.createDocumentFragment();
    for (const [e, text] of items) {
      const li = document.createElement("li");
      li.dataset.cat = EVENT_CAT[e.k] || "";
      li.dataset.k = e.k;
      if (e.b === bi) li.className = "now";
      const tag = e.ph === "d" && (e.k === "brief_start" || e.k === "prep_start") ? `<span class="tag">policy</span>` : "";
      li.innerHTML = `<time>${U.clock(e.t)}</time><i class="dot"></i><span>${text}${tag}</span>`;
      li.title = `${U.clockSec(e.t)} · event ${e.i} of the day${e.ph === "d" ? " · assigned in dispatch()" : ""}`;
      li.onclick = () => { S.playing = false; seek(e.t); syncControls(); };
      frag.appendChild(li);
    }
    log.replaceChildren(frag);
    if (nearBottom || S.playing) log.scrollTop = log.scrollHeight;
  }

  // ---------------------------------------------------------------- inspector
  function onCanvasClick(pol, ev) {
    const s = stages[pol];
    const hit = s.viewer.hit(s.viewer.toWorld(ev));
    S.focus = pol;
    S.selection = hit;
    if (hit && !panelOpen()) togglePanel();
    buildLogTabs();
    applySelection();
    renderUI(true);
  }

  function applySelection() {
    for (const s of Object.values(stages)) s.viewer.selection = S.selection;
    renderInspector();
  }

  const GROUP_STATUS = {
    booked: ["Not arrived", ""], waiting: ["Waiting", "waiting"], in_briefing: ["In briefing", "briefing"],
    briefed: ["Waiting for room", "waiting"], in_game: ["Playing", "playing"], done: ["Done", ""],
  };
  const ROOM_STATUS = {
    ready: ["Ready", "ready"], occupied: ["Occupied", "occupied"], needs_prep: ["Needs preparation", "prep"],
    preparing: ["Preparing", "prep"], prep_interrupted: ["Preparation interrupted", "interrupt"],
  };
  const TASK = { idle: "Free", briefing: "Briefing", hint: "Giving a hint", prep: "Preparing a room" };

  let lastInspect = "";
  function renderInspector() {
    const body = $("inspectBody");
    const s = stages[S.focus];
    const sel = S.selection;
    let html;
    if (!sel || !s) {
      html = `<p class="empty">Click a room, a group or an operator on the floor plan to see its state at this moment.</p>`;
    } else {
      const R = s.replay, st = R.stateAt(S.t), t = S.t;
      const row = (k, v) => `<dt>${k}</dt><dd>${v}</dd>`;
      const gref = (id) => `<a data-sel="group:${id}">group ${id}</a>`;
      const oref = (id) => `<a data-sel="op:${id}">Op ${id}</a>`;
      if (sel.type === "group") {
        const info = R.groups.get(sel.id), g = st.g[sel.id];
        let [label, cls] = GROUP_STATUS[g.s];
        if (g.s === "waiting" && t > info.slot_t) { label = "Waiting · late"; cls = "late"; }
        if (g.s === "done") { label = g.ok ? "Escaped" : "Timed out"; cls = g.ok ? "ready" : "interrupt"; }
        const rows = [
          row("Room", `${roomLabel(R, info.room)}`),
          row("Booked slot", U.clock(info.slot_t)),
          row("Arrives", `${U.clock(info.arrival)} (${info.arrival - info.slot_t >= -10 ? "+" : ""}${(info.arrival - info.slot_t + 10).toFixed(1)} min vs. asked)`),
          row("Size · skill", `${info.size} · ${info.skill}`),
          row("Independence", `${info.indep}`),
          row("Prefers", `${info.pref} rooms`),
        ];
        if (g.op != null) rows.push(row("Operator", oref(g.op)));
        if (g.s === "in_game") {
          const left = Math.max(0, DATA.meta.game_limit - (t - g.gs));
          rows.push(row("Stage", `${g.st} of 3`));
          rows.push(row("Clock", `${Math.ceil(left)} of 60 min left`));
          rows.push(row("Hint", g.h ? "being given now" : g.ph ? `requested ${(t - g.ph[0]).toFixed(1)} min ago (${g.ph[1]})` : "none"));
        }
        if (g.gs != null) rows.push(row("Game start", `${U.clock(g.gs)} · delay ${Math.max(0, g.gs - info.slot_t).toFixed(1)} min`));
        if (g.ge != null) rows.push(row("Game end", `${U.clock(g.ge)} · ${(g.ge - g.gs).toFixed(1)} min`));
        html = `<div class="title"><b>Group ${sel.id}</b><span class="chip ${cls}">${label}</span></div><dl>${rows.join("")}</dl>`;
      } else if (sel.type === "op") {
        const info = R.ops.get(sel.id), o = st.o[sel.id];
        const shift = DATA.meta.shifts[info.shift];
        const label = o.gone ? "Gone home" : !o.on ? "Not on shift yet" : o.lv ? "Leaving after this task" : TASK[o.task];
        const cls = !o.on ? "" : o.task === "idle" ? "ready" : o.task === "prep" ? "prep" : "playing";
        const rows = [row("Shift", `${info.shift} · ${U.clock(shift[0])}–${U.clock(shift[1])}`)];
        if (o.task !== "idle") {
          const target = o.task === "prep" ? roomLabel(R, o.obj) : gref(o.obj);
          const p = o.te > o.ts ? U.clamp((t - o.ts) / (o.te - o.ts), 0, 1) : 0;
          rows.push(row("Task", `${TASK[o.task]} · ${target}`));
          rows.push(row("Since · until", `${U.clock(o.ts)} · ${U.clock(o.te)}<div class="bar-mini"><i style="width:${(p * 100).toFixed(0)}%"></i></div>`));
        }
        rows.push(row("Responsible for", o.gr.length ? o.gr.map(gref).join(", ") : "no groups"));
        rows.push(row("Hint queue", o.hq.length ? o.hq.map(gref).join(", ") : "empty"));
        html = `<div class="title"><b>Operator ${sel.id}</b><span class="chip ${cls}">${label}</span></div><dl>${rows.join("")}</dl>`;
      } else {
        const idx = R.rooms.findIndex((r) => r.name === sel.id), rs = st.r[idx], meta = R.rooms[idx];
        const vis = LS.roomVisual(rs);
        const [label, cls] = ROOM_STATUS[vis] || [vis, ""];
        const rows = [row("Difficulty", `${meta.difficulty} · ${meta.min}–${meta.max} players`)];
        if (rs.g != null) rows.push(row("Playing", gref(rs.g)));
        if (rs.w != null) rows.push(row("Briefed, waiting", gref(rs.w)));
        if (rs.s === "prepping" || rs.s === "needs_prep") {
          const p = LS.prepProgress(rs, t, DATA.meta.prep_penalty);
          rows.push(row("Preparation", `${Math.round(p * 100)}%${rs.po != null ? " · " + oref(rs.po) : ""}<div class="bar-mini"><i style="width:${(p * 100).toFixed(0)}%"></i></div>`));
          rows.push(row("Interruptions", `${rs.int}${rs.int ? ` (+${rs.int * DATA.meta.prep_penalty} min)` : ""}`));
        }
        const upcoming = rs.q.filter((id) => id !== rs.g && id !== rs.w).slice(0, 4);
        rows.push(row("Next bookings", upcoming.length ? upcoming.map((id) => `${gref(id)} ${U.clock(R.groups.get(id).slot_t)}`).join("<br>") : "none today"));
        html = `<div class="title"><b>${LAYOUT.rooms[sel.id].label}</b><span class="chip ${cls}">${label}</span></div><dl>${rows.join("")}</dl>`;
      }
      if (S.mode === "compare") html += `<p class="empty" style="margin-top:8px">Showing the ${POLICY_LABEL[S.focus].toLowerCase()} run.</p>`;
    }
    if (html !== lastInspect) {
      body.innerHTML = html;
      lastInspect = html;
      body.querySelectorAll("a[data-sel]").forEach((a) => (a.onclick = () => {
        const [type, id] = a.dataset.sel.split(":");
        S.selection = { type, id: +id };
        applySelection();
      }));
    }
  }

  // ---------------------------------------------------------------- timeline marks
  function drawMarks() {
    const c = $("marks"), box = c.getBoundingClientRect();
    if (!box.width) return;
    const dpr = window.devicePixelRatio || 1;
    c.width = Math.round(box.width * dpr); c.height = Math.round(box.height * dpr);
    const ctx = c.getContext("2d");
    const thumb = 4 * dpr;                 // the range thumb's width: keep marks under it
    const x = (t) => thumb / 2 + ((t - S.tStart) / (S.tEnd - S.tStart)) * (c.width - thumb);
    ctx.fillStyle = "#e4dacb";
    ctx.fillRect(0, c.height / 2 - dpr, c.width, 2 * dpr);
    // opening hours band
    ctx.fillStyle = "#d3c5b0";
    ctx.fillRect(x(0), c.height / 2 - dpr, x(DATA.meta.close) - x(0), 2 * dpr);
    const pols = Object.keys(stages);
    pols.forEach((pol, row) => {
      const R = stages[pol].replay;
      const h = c.height / pols.length, y0 = row * h;
      for (const e of R.events) {
        if (e.k === "prep_interrupt") { ctx.fillStyle = "#b44f37"; ctx.fillRect(Math.round(x(e.t)), y0 + h * 0.15, dpr, h * 0.7); }
        else if (e.k === "game_end" && !e.ok) { ctx.fillStyle = "rgba(100,86,73,0.45)"; ctx.fillRect(Math.round(x(e.t)), y0 + h * 0.35, dpr, h * 0.3); }
      }
    });
    ctx.fillStyle = "#2b231e";
    for (const t of [DATA.meta.shifts.evening[0], DATA.meta.shifts.morning[1]]) ctx.fillRect(Math.round(x(t)), 0, dpr, c.height);
    // hour labels
    const hours = $("hours");
    hours.innerHTML = "";
    for (let t = 0; t <= S.tEnd; t += 120) {
      if (t < S.tStart) continue;
      const sp = document.createElement("span");
      sp.textContent = U.clock(t);
      sp.style.left = `${(x(t) / c.width) * 100}%`;
      hours.appendChild(sp);
    }
  }

  // ---------------------------------------------------------------- art
  function renderAssetSummary() {
    const s = assets.summary();
    const ops = assets.variants.operators.length, vis = assets.variants.visitors.length;
    const bg = !!assets.image(LAYOUT.layers.background);
    let html = s.found
      ? `<b>${s.found}</b> of your images loaded. ${ops} operator and ${vis} visitor looks; ${bg ? "illustrated" : "placeholder"} floor plan.`
      : `Placeholders everywhere: no artwork found yet. Drop PNGs into <b>assets/</b> as described in ART_ASSET_GUIDE.md, then reload the art.`;
    for (const w of s.warnings) html += `<span class="warn">${w.path}: ${w.note}</span>`;
    $("assetSummary").innerHTML = html;
  }

  /** Save the layout as a PNG to trace over (a guide for the artist, never put in assets/). */
  function downloadTemplate() {
    const c = LS.placeholder.layoutTemplate(LAYOUT);
    c.toBlob((blob) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `floorplan-template-${LAYOUT.world.width}x${LAYOUT.world.height}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }, "image/png");
  }

  async function reloadArt() {
    const btn = $("btnReload");
    btn.disabled = true;
    await assets.load(true);
    for (const s of Object.values(stages)) s.viewer.invalidatePlan();
    renderAssetSummary();
    btn.disabled = false;
  }

  // ---------------------------------------------------------------- test hooks
  LS.app = {
    ready,
    get state() { return { t: S.t, playing: S.playing, speed: S.speed, mode: S.mode, day: S.day, tStart: S.tStart, tEnd: S.tEnd, view: S.view, focus: S.focus }; },
    setView: (v) => { S.cview = v; fit(); renderUI(true); },
    showPolicy,
    canvasSize: (pol) => { const r = stages[pol].viewer.canvas.getBoundingClientRect(); return { w: r.width, h: r.height, shown: !stages[pol].off }; },
    seek: (t) => { S.playing = false; seek(t); syncControls(); },
    play: () => { if (!S.playing) togglePlay(); },
    pause: () => { if (S.playing) togglePlay(); },
    step, setMode, setDay: (d) => setDay(d), restart,
    select: (sel) => { S.selection = sel; applySelection(); },
    /** Python state at time t, as rebuilt by the viewer */
    stateAt: (pol, t) => stages[pol].replay.stateAt(t),
    /** what is drawn at time t (positions in world pixels) */
    sceneAt: (pol, t) => {
      const sc = stages[pol].viewer.scene(t);
      return {
        groups: sc.groups.map((g) => ({ id: g.id, s: g.gs.s, x: g.x, y: g.y, station: g.m.station.key, moving: g.m.moving })),
        ops: sc.ops.map((o) => ({ id: o.id, task: o.os.task, x: o.x, y: o.y, station: o.m.station.key, moving: o.m.moving })),
      };
    },
    kpiAt: (pol, t) => stages[pol].replay.kpiAt(t),
    events: (pol) => stages[pol].replay.events,
    roomVisualAt: (pol, t, idx) => LS.roomVisual(stages[pol].replay.stateAt(t).r[idx]),
    logText: () => [...$("log").querySelectorAll("li")].map((li) => li.textContent),
    assets: () => assets,
  };
})();
