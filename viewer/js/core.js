/*
 * Live Simulation: core (no drawing, no DOM).
 *
 *   Replay  rebuilds the exact Python state after every batch of simultaneous events from
 *           the exported deltas, and answers "what was the state at time t?".
 *   Router  shortest paths on the waypoint graph of layout.js.
 *   Motion  turns the sequence of states into where each character stands at time t.
 *
 * Everything is a pure function of the simulation time t: scrubbing, stepping and playing
 * all ask the same question, so playback is deterministic and reproducible. Walking is
 * decorative: it happens inside intervals the simulation already has (a briefing that
 * starts at 12:03 starts at 12:03; the operator just walks there during its first minute)
 * and never moves an event.
 */
(function () {
  "use strict";
  const LS = (window.LS = window.LS || {});

  // ------------------------------------------------------------------ utils
  const U = (LS.util = {
    clamp: (x, a, b) => Math.max(a, Math.min(b, x)),
    /** minutes from 10:00 -> "HH:MM" (handles times before 10:00 and after midnight) */
    clock(t) {
      const m = Math.floor(600 + t + 1e-9);
      const h = Math.floor(m / 60), mm = ((m % 60) + 60) % 60;
      return `${String(((h % 24) + 24) % 24).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
    },
    clockSec(t) {
      const s = Math.floor((600 + t) * 60 + 1e-6);
      return `${U.clock(t)}:${String(((s % 60) + 60) % 60).padStart(2, "0")}`;
    },
    /** index of the last element of sorted `arr` with key(el) <= x, or -1 */
    lastLE(arr, x, key = (v) => v) {
      let lo = 0, hi = arr.length - 1, ans = -1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if (key(arr[mid]) <= x) { ans = mid; lo = mid + 1; } else hi = mid - 1;
      }
      return ans;
    },
    dist: (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]),
    /** small stable hash for picking sprite variants */
    hash(n) {
      let x = (n | 0) + 0x9e3779b9;
      x = Math.imul(x ^ (x >>> 16), 0x85ebca6b);
      x = Math.imul(x ^ (x >>> 13), 0xc2b2ae35);
      return (x ^ (x >>> 16)) >>> 0;
    },
  });

  // ------------------------------------------------------------------ Replay
  class Replay {
    /** day: one element of REPLAY_DATA.runs[policy]; meta: REPLAY_DATA.meta */
    constructor(day, meta, policy) {
      this.day = day;
      this.meta = meta;
      this.policy = policy;
      this.groups = new Map(day.groups.map((g) => [g.id, g]));
      this.ops = new Map(day.ops.map((o) => [o.id, o]));
      this.rooms = day.rooms;                       // index -> {name, difficulty, ...}
      this.batches = day.batches;
      this.times = day.batches.map((b) => b.t);

      // Rebuild the full state after every batch. Entities that did not change are shared
      // with the previous state (copy-on-write), so this is cheap.
      this.init = Replay.cloneState(day.init);
      this.states = [];
      let cur = this.init;
      for (const b of day.batches) {
        const next = { g: { ...cur.g }, r: { ...cur.r }, o: { ...cur.o }, bq: cur.bq, pq: cur.pq };
        for (const key of ["g", "r", "o"]) {
          const changed = b.d[key];
          if (!changed) continue;
          for (const id in changed) next[key][id] = { ...cur[key][id], ...changed[id] };
        }
        if (b.d.bq) next.bq = b.d.bq;
        if (b.d.pq) next.pq = b.d.pq;
        this.states.push(next);
        cur = next;
      }

      // Flat event list, in Python's execution order
      this.events = [];
      day.batches.forEach((b, bi) => b.ev.forEach((e) => this.events.push({ ...e, t: b.t, b: bi })));

      // Running counters after each batch (all derived from logged events)
      this.kpi = [];
      const k = { games: 0, wins: 0, timeouts: 0, delaySum: 0, delayN: 0, interrupts: 0,
                  hints: 0, hintWaitSum: 0, briefings: 0, transfers: 0 };
      for (const b of day.batches) {
        for (const e of b.ev) {
          if (e.k === "game_end") { k.games++; if (e.ok) k.wins++; else k.timeouts++; }
          else if (e.k === "game_start") { k.delaySum += e.delay; k.delayN++; }
          else if (e.k === "prep_interrupt") k.interrupts++;
          else if (e.k === "hint_start") { k.hints++; k.hintWaitSum += e.wait; }
          else if (e.k === "brief_start") k.briefings++;
          else if (e.k === "transfer") k.transfers++;
        }
        this.kpi.push({ ...k });
      }
      this.kpiZero = { games: 0, wins: 0, timeouts: 0, delaySum: 0, delayN: 0, interrupts: 0,
                       hints: 0, hintWaitSum: 0, briefings: 0, transfers: 0 };

      this.tFirst = this.times.length ? this.times[0] : 0;
      this.tLast = this.times.length ? this.times[this.times.length - 1] : meta.close;
    }

    static cloneState(s) {
      return { g: { ...s.g }, r: { ...s.r }, o: { ...s.o }, bq: s.bq.slice(), pq: s.pq.slice() };
    }

    /** index of the last batch at or before t (-1 = before the first event) */
    indexAt(t) { return U.lastLE(this.times, t); }
    stateAt(t) { const i = this.indexAt(t); return i < 0 ? this.init : this.states[i]; }
    kpiAt(t) { const i = this.indexAt(t); return i < 0 ? this.kpiZero : this.kpi[i]; }

    /** time of the next / previous batch strictly after / before t */
    nextTime(t) {
      const i = this.indexAt(t + 1e-7) + 1;
      return i < this.times.length ? this.times[i] : null;
    }
    prevTime(t) {
      const i = U.lastLE(this.times, t - 1e-7);
      return i >= 0 ? this.times[i] : null;
    }

    roomName(idx) { return this.rooms[idx].name; }
    groupRoomName(gid) { return this.rooms[this.groups.get(gid).room].name; }
  }
  LS.Replay = Replay;

  // ------------------------------------------------------------------ Router
  class Router {
    constructor(layout) {
      this.nodes = layout.waypoints.nodes;
      this.adj = {};
      for (const id in this.nodes) this.adj[id] = [];
      for (const [a, b] of layout.waypoints.edges) {
        if (!this.nodes[a] || !this.nodes[b]) {
          console.warn(`[layout] edge ${a}-${b} names an unknown node; ignored`);
          continue;
        }
        const w = U.dist(this.nodes[a], this.nodes[b]);
        this.adj[a].push([b, w]);
        this.adj[b].push([a, w]);
      }
      this.cache = new Map();
    }

    nearest(p) {
      let best = null, bd = Infinity;
      for (const id in this.nodes) {
        const d = U.dist(p, this.nodes[id]);
        if (d < bd) { bd = d; best = id; }
      }
      return best;
    }

    /** node ids from a to b (inclusive), Dijkstra; [a] when unreachable */
    path(a, b) {
      if (!a || !b || !this.nodes[a] || !this.nodes[b]) return a && this.nodes[a] ? [a] : [];
      if (a === b) return [a];
      const key = a + ">" + b;
      if (this.cache.has(key)) return this.cache.get(key);
      const dist = { [a]: 0 }, prev = {}, done = new Set();
      const open = [a];
      while (open.length) {
        open.sort((x, y) => dist[x] - dist[y]);
        const u = open.shift();
        if (done.has(u)) continue;
        done.add(u);
        if (u === b) break;
        for (const [v, w] of this.adj[u]) {
          const nd = dist[u] + w;
          if (dist[v] === undefined || nd < dist[v]) { dist[v] = nd; prev[v] = u; open.push(v); }
        }
      }
      if (dist[b] === undefined) {
        console.warn(`[layout] no path from ${a} to ${b}`);
        this.cache.set(key, [a]);
        return [a];
      }
      const out = [b];
      while (out[0] !== a) out.unshift(prev[out[0]]);
      this.cache.set(key, out);
      return out;
    }
  }
  LS.Router = Router;

  // ------------------------------------------------------------------ Stations
  // A station is where a character should be, given the Python state:
  //   { key, point, node, hidden, action, room }
  // key changes -> the character walks to the new point.

  function roomCfg(layout, name) {
    const r = layout.rooms[name];
    if (!r) throw new Error(`layout.js has no room "${name}"`);
    return r;
  }

  function groupStation(layout, replay, gid, gs, seat) {
    const info = replay.groups.get(gid);
    const roomName = replay.roomName(info.room);
    const R = roomCfg(layout, roomName);
    const sp = layout.spawns;
    switch (gs.s) {
      case "booked":
        return { key: "out", point: sp.visitorIn.at, node: sp.visitorIn.node, hidden: true, action: "idle" };
      case "waiting": {
        const seats = layout.waitingArea.seats, over = layout.waitingArea.overflow || [];
        let point;
        if (seat < seats.length) point = seats[seat];
        else if (over.length) {
          const o = over[(seat - seats.length) % over.length];
          point = [o[0], o[1] - 3 * Math.floor((seat - seats.length) / over.length)];
        } else point = seats[seat % seats.length];
        return { key: "seat" + seat, point, node: layout.waitingArea.node, action: "waiting", room: roomName };
      }
      case "in_briefing":
        return { key: "brief", point: R.briefGroup, node: R.outsideNode, action: "briefing", room: roomName };
      case "briefed":
        return { key: "brief", point: R.briefGroup, node: R.outsideNode, action: "waiting", room: roomName };
      case "in_game":
        return { key: "play", point: R.groupSpot, node: R.node, action: gs.h ? "listening" : "playing", room: roomName };
      default:
        return null; // done: handled by the caller (celebrate, then leave)
    }
  }

  function opStation(layout, replay, oid, os) {
    const sp = layout.spawns;
    if (!os.on) {
      return { key: os.gone ? "gone" : "off", point: sp.staff.at, node: sp.staff.node, hidden: true, action: "idle" };
    }
    if (os.task === "idle") {
      const spots = layout.reception.operatorSpots;
      return { key: "home", point: spots[oid % spots.length], node: layout.reception.node, action: "idle" };
    }
    let roomName;
    if (os.task === "prep") roomName = replay.roomName(os.obj);
    else roomName = replay.groupRoomName(os.obj);
    const R = roomCfg(layout, roomName);
    if (os.task === "briefing")
      return { key: "brief:" + os.obj, point: R.briefOperator, node: R.outsideNode, action: "briefing", room: roomName };
    if (os.task === "hint")
      return { key: "hint:" + os.obj, point: R.hintSpot, node: R.node, action: "giving_hint", room: roomName };
    return { key: "prep:" + os.obj, point: R.prepSpot, node: R.node, action: "preparing", room: roomName };
  }

  // ------------------------------------------------------------------ Motion
  /**
   * One character's movement: a list of segments {t0, station, pts, nodes, cum, L, dur}.
   * Segment k starts at the time the station changed and walks from wherever the
   * character was at that moment (possibly mid-walk) along the waypoint graph.
   */
  class Track {
    constructor(router, motion, initial, reduceMotion) {
      this.router = router;
      this.speed = motion.walkSpeed;
      this.maxWalk = motion.maxWalk;
      this.reduce = reduceMotion;
      const p = initial.point.slice();
      this.segs = [{ t0: -Infinity, station: initial, pts: [p], nodes: [initial.node], cum: [0], L: 0, dur: 0 }];
    }

    add(t, station) {
      const last = this.segs[this.segs.length - 1];
      if (last.station.key === station.key && last.station.action === station.action) return;
      const here = this.sample(last, t);
      // start routing from the node we were walking towards, or from where we stand
      let startNode;
      if (here.moving) {
        startNode = null;
        for (let i = here.leg + 1; i < last.nodes.length; i++) if (last.nodes[i]) { startNode = last.nodes[i]; break; }
        startNode = startNode || last.station.node;
      } else startNode = last.station.node || this.router.nearest(here.p);
      const endNode = station.node || this.router.nearest(station.point);
      const nodeIds = this.router.path(startNode, endNode);
      const pts = [here.p.slice()], nodes = [null];
      const push = (p, n) => {
        const prev = pts[pts.length - 1];
        if (Math.abs(prev[0] - p[0]) < 0.01 && Math.abs(prev[1] - p[1]) < 0.01) { if (n) nodes[nodes.length - 1] = n; return; }
        pts.push(p.slice()); nodes.push(n);
      };
      // A character that only shifts within one spot (same station point) does not route.
      if (U.dist(here.p, station.point) > 0.5) {
        for (const id of nodeIds) push(this.router.nodes[id], id);
      }
      push(station.point, null);
      const cum = [0];
      for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + U.dist(pts[i - 1], pts[i]));
      const L = cum[cum.length - 1];
      const dur = this.reduce || L === 0 ? 0 : Math.min(L / this.speed, this.maxWalk);
      this.segs.push({ t0: t, station, pts, nodes, cum, L, dur });
    }

    sample(seg, t) {
      if (seg.L === 0 || seg.dur === 0 || t >= seg.t0 + seg.dur) {
        const p = seg.pts[seg.pts.length - 1];
        return { p: p.slice(), moving: false, leg: seg.pts.length - 1, dir: null, f: 1 };
      }
      const f = U.clamp((t - seg.t0) / seg.dur, 0, 1);
      const d = f * seg.L;
      let i = 1;
      while (i < seg.cum.length - 1 && seg.cum[i] < d) i++;
      const a = seg.pts[i - 1], b = seg.pts[i];
      const span = seg.cum[i] - seg.cum[i - 1] || 1;
      const u = (d - seg.cum[i - 1]) / span;
      const dx = b[0] - a[0], dy = b[1] - a[1];
      const dir = Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
      return { p: [a[0] + dx * u, a[1] + dy * u], moving: true, leg: i - 1, dir, f };
    }

    at(t) {
      const k = U.lastLE(this.segs, t, (s) => s.t0);
      const seg = this.segs[Math.max(0, k)];
      const s = this.sample(seg, t);
      s.station = seg.station;
      s.since = seg.t0;
      s.hidden = !!seg.station.hidden && !s.moving;
      return s;
    }
  }

  /**
   * Motion for one replay: a Track per group and per operator, built once, in batch order.
   * Seats in the waiting area are handed out here too (first free seat, in the order the
   * groups arrived), so they are stable while scrubbing.
   */
  class Motion {
    constructor(replay, layout, opts = {}) {
      this.replay = replay;
      this.layout = layout;
      const motion = layout.motion;
      const router = (this.router = new Router(layout));
      const reduce = !!opts.reduceMotion;
      this.groupTracks = new Map();
      this.opTracks = new Map();
      this.seatOf = new Map();
      const takenSeats = new Set();

      const st0 = replay.init;
      for (const [gid] of replay.groups) {
        const s = groupStation(layout, replay, gid, st0.g[gid], 0);
        this.groupTracks.set(gid, new Track(router, motion, s, reduce));
      }
      for (const [oid] of replay.ops) {
        this.opTracks.set(oid, new Track(router, motion, opStation(layout, replay, oid, st0.o[oid]), reduce));
      }

      let prev = st0;
      replay.batches.forEach((b, bi) => {
        const st = replay.states[bi];
        const t = b.t;
        for (const [gid, track] of this.groupTracks) {
          const gs = st.g[gid];
          if (gs === prev.g[gid] && bi > 0) continue;            // unchanged entity
          // seats
          if (gs.s === "waiting" && !this.seatOf.has(gid)) {
            let seat = 0;
            while (takenSeats.has(seat)) seat++;
            takenSeats.add(seat);
            this.seatOf.set(gid, seat);
          } else if (gs.s !== "waiting" && this.seatOf.has(gid)) {
            takenSeats.delete(this.seatOf.get(gid));
            this.seatOf.delete(gid);
          }
          if (gs.s === "done") {
            if (prev.g[gid].s !== "done") {
              const info = replay.groups.get(gid);
              const R = layout.rooms[replay.roomName(info.room)];
              track.add(t, { key: "post", point: R.briefGroup, node: R.outsideNode,
                             action: gs.ok ? "celebrating" : "disappointed", room: replay.roomName(info.room) });
              const sp = layout.spawns.visitorOut;
              track.add(t + motion.celebrateFor, { key: "exit", point: sp.at, node: sp.node, hidden: true, action: "idle" });
            }
            continue;
          }
          track.add(t, groupStation(layout, replay, gid, gs, this.seatOf.get(gid) ?? 0));
        }
        for (const [oid, track] of this.opTracks) {
          const os = st.o[oid];
          if (os === prev.o[oid] && bi > 0) continue;
          track.add(t, opStation(layout, replay, oid, os));
        }
        prev = st;
      });

      // After closing time the remaining staff go home (decorative tail)
      const end = replay.tLast;
      const last = replay.states[replay.states.length - 1] || st0;
      for (const [oid, track] of this.opTracks) {
        if (last.o[oid].on) {
          const sp = layout.spawns.staff;
          track.add(end + 0.2, { key: "gone", point: sp.at, node: sp.node, hidden: true, action: "idle" });
        }
      }
    }

    group(gid, t) { return this.groupTracks.get(gid).at(t); }
    op(oid, t) { return this.opTracks.get(oid).at(t); }
  }
  LS.Motion = Motion;
  LS.stations = { groupStation, opStation };
})();
