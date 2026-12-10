// Live Simulation viewer: playback, scrubbing, replay fidelity against Python, robustness.
const { test, expect } = require("@playwright/test");
const path = require("path");
const fs = require("fs");

const ROOT = path.resolve(__dirname, "..", "..");
const VIEWER = "file://" + path.join(ROOT, "viewer", "index.html");
const fixtures = () => JSON.parse(fs.readFileSync(path.join(__dirname, ".fixtures", "full_states.json"), "utf8"));

/** open the viewer and collect real errors (missing art files are expected, not errors) */
async function open(page, query = "") {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => {
    if (m.type() === "error" && !/Failed to load resource|ERR_FILE_NOT_FOUND/.test(m.text())) errors.push(m.text());
  });
  await page.goto(VIEWER + query);
  await page.waitForFunction(() => window.LS && window.LS.app);
  await page.evaluate(() => window.LS.app.ready);
  return errors;
}

test("loads with placeholders and no errors", async ({ page }) => {
  const errors = await open(page, "?mode=smart&day=5");
  // placeholders until art is in assets/, then the summary names the illustrated plan
  await expect(page.locator("#assetSummary")).toContainText(/Placeholders|illustrated floor plan/);
  await expect(page.locator(".stage canvas")).toHaveCount(1);
  await page.waitForTimeout(300);
  expect(errors).toEqual([]);
});

test("play advances the clock and pause holds it", async ({ page }) => {
  await open(page, "?mode=smart&day=5&speed=10");
  const t0 = await page.evaluate(() => LS.app.state.t);
  await page.click("#btnPlay");
  await page.waitForTimeout(600);
  await page.click("#btnPlay");
  const t1 = await page.evaluate(() => LS.app.state.t);
  expect(t1).toBeGreaterThan(t0 + 2);
  await page.waitForTimeout(500);
  expect(await page.evaluate(() => LS.app.state.t)).toBe(t1);
  expect(await page.evaluate(() => LS.app.state.playing)).toBe(false);
});

test("scrubbing rebuilds exactly the Python state (both policies)", async ({ page }) => {
  const fx = fixtures();
  await open(page, `?mode=compare&day=${fx.day}`);
  for (const pol of ["base", "smart"]) {
    for (const sample of fx[pol]) {
      // at the batch time and halfway to the next moment: both must show this batch's state
      for (const t of [sample.t, sample.t + 1e-4]) {
        const got = await page.evaluate(([p, tt]) => { LS.app.seek(tt); return LS.app.stateAt(p, tt); }, [pol, t]);
        expect(got, `${pol} at t=${t}`).toEqual(sample.state);
      }
    }
  }
});

test("the timeline input scrubs to the chosen time", async ({ page }) => {
  await open(page, "?mode=smart&day=5");
  await page.locator("#scrub").evaluate((el) => { el.value = "420.5"; el.dispatchEvent(new Event("input", { bubbles: true })); });
  expect(await page.evaluate(() => LS.app.state.t)).toBeCloseTo(420.5, 5);
  await expect(page.locator("#clock")).toHaveText("17:00");
});

test("step to next / previous event lands on Python batch times", async ({ page }) => {
  await open(page, "?mode=smart&day=5");
  const times = await page.evaluate(() => [...new Set(LS.app.events("smart").map((e) => e.t))]);
  await page.evaluate(() => LS.app.seek(100));
  for (let i = 0; i < 5; i++) {
    const before = await page.evaluate(() => LS.app.state.t);
    await page.click("#btnNext");
    const after = await page.evaluate(() => LS.app.state.t);
    expect(after).toBe(Math.min(...times.filter((x) => x > before + 1e-7)));
  }
  const before = await page.evaluate(() => LS.app.state.t);
  await page.keyboard.press("ArrowLeft");
  const prev = await page.evaluate(() => LS.app.state.t);
  expect(prev).toBe(Math.max(...times.filter((x) => x < before - 1e-7)));
});

test("simultaneous events at 17:00 are shown in the engine's order", async ({ page }) => {
  await open(page, "?mode=base&day=5");
  await page.evaluate(() => LS.app.seek(420));
  const at17 = await page.evaluate(() => LS.app.events("base").filter((e) => e.t === 420).map((e) => [e.k, e.ph]));
  // handlers first (shift ends, their handovers / interruptions / departures), then dispatch
  const firstDispatch = at17.findIndex(([, ph]) => ph === "d");
  expect(at17[0][0]).toBe("shift_end");
  if (firstDispatch >= 0) expect(at17.slice(firstDispatch).every(([, ph]) => ph === "d")).toBe(true);
  const log = await page.evaluate(() => LS.app.logText());
  const ends = log.map((x, i) => [x, i]).filter(([x]) => /17:00.*'s shift ends/.test(x)).map(([, i]) => i);
  const homes = log.map((x, i) => [x, i]).filter(([x]) => /17:00.*goes home/.test(x)).map(([, i]) => i);
  expect(ends.length).toBe(3);
  expect(homes.length).toBe(3);
  for (let k = 0; k < 3; k++) expect(ends[k]).toBeLessThan(homes[k]);
});

test("operators stand where their Python task is", async ({ page }) => {
  await open(page, "?mode=smart&day=5");
  const bad = await page.evaluate(() => {
    const L = window.FLOOR_LAYOUT, out = [];
    for (let t = 0; t < 760; t += 3) {
      const st = LS.app.stateAt("smart", t), sc = LS.app.sceneAt("smart", t);
      for (const o of sc.ops) {
        const os = st.o[o.id];
        if (os.task !== o.task) out.push(["task", t, o.id]);
        if (o.moving || os.task === "idle") continue;
        const room = os.task === "prep" ? os.obj : null;
        const expectKey = os.task === "briefing" ? "brief:" + os.obj : os.task === "hint" ? "hint:" + os.obj : "prep:" + room;
        if (o.station !== expectKey) out.push(["station", t, o.id, o.station, expectKey]);
      }
    }
    return out;
  });
  expect(bad).toEqual([]);
});

test("interrupted preparations show as interrupted until resumed", async ({ page }) => {
  await open(page, "?mode=base&day=5");
  const checked = await page.evaluate(() => {
    const evs = LS.app.events("base"), out = { n: 0, bad: [] };
    for (const e of evs.filter((x) => x.k === "prep_interrupt")) {
      out.n++;
      const sameBatchResume = evs.some((x) => x.b === e.b && x.k === "prep_start" && x.r === e.r);
      const vis = LS.app.roomVisualAt("base", e.t + 1e-6, e.r);
      if (sameBatchResume ? vis !== "preparing" : vis !== "prep_interrupted") out.bad.push([e.t, e.r, vis]);
      const resume = evs.find((x) => x.i > e.i && x.k === "prep_start" && x.r === e.r);
      if (!resume || !resume.resume) out.bad.push(["no resume", e.t, e.r]);
      else if (LS.app.roomVisualAt("base", resume.t + 1e-6, e.r) !== "preparing") out.bad.push(["not preparing", resume.t]);
    }
    return out;
  });
  expect(checked.n).toBeGreaterThan(0);
  expect(checked.bad).toEqual([]);
});

test("shift changes never duplicate an operator; groups are never in two places", async ({ page }) => {
  await open(page, "?mode=compare&day=6");
  for (const pol of ["base", "smart"]) {
    const res = await page.evaluate((p) => {
      const out = [];
      const st0 = LS.app.state;
      for (let t = st0.tStart; t <= st0.tEnd; t += 0.5) {
        const sc = LS.app.sceneAt(p, t), st = LS.app.stateAt(p, t);
        const opIds = sc.ops.map((o) => o.id), gIds = sc.groups.map((g) => g.id);
        if (new Set(opIds).size !== opIds.length) out.push(["dup op", t]);
        if (new Set(gIds).size !== gIds.length) out.push(["dup group", t]);
        for (const o of sc.ops) if (st.o[o.id].gone && !o.moving) out.push(["gone but drawn", t, o.id]);
        for (const g of sc.groups) if (st.g[g.id].s === "booked") out.push(["booked but drawn", t, g.id]);
        // a group's drawn station must agree with its Python status
        for (const g of sc.groups) {
          const s = st.g[g.id].s, k = g.station;
          const ok = { waiting: /^seat/, in_briefing: /^brief$/, briefed: /^brief$/, in_game: /^play$/, done: /^(post|exit)$/ }[s];
          if (ok && !ok.test(k)) out.push(["station", t, g.id, s, k]);
        }
      }
      return out;
    }, pol);
    expect(res, pol).toEqual([]);
  }
});

test("missing or broken sprites never crash the viewer", async ({ page }) => {
  const errors = await open(page, "?mode=smart&day=5&t=300");
  await page.evaluate(async () => {
    const A = LS.app.assets();
    // a fake operator look with only a malformed idle strip (33 x 20 px)
    const c = document.createElement("canvas");
    c.width = 33; c.height = 20;
    c.getContext("2d").fillRect(0, 0, 33, 20);
    const img = new Image();
    await new Promise((r) => { img.onload = r; img.src = c.toDataURL(); });
    A.images.set("characters/operators/broken/idle.png", img);
    A.variants.operators = ["broken"];
    A.images.set("floorplan/background.png", null);
    LS.app.play();
  });
  await page.waitForTimeout(800);
  const fallback = await page.evaluate(() => LS.app.assets().character("operators", 0, "walk_left").state);
  expect(fallback).toBe("idle");
  expect(errors).toEqual([]);
});

test("side-by-side shares one clock and one booking set", async ({ page }) => {
  await open(page, "?mode=compare&day=5");
  await expect(page.locator(".stage")).toHaveCount(2);
  await page.evaluate(() => LS.app.seek(500));
  const same = await page.evaluate(() => {
    const a = LS.app.stateAt("base", 500), b = LS.app.stateAt("smart", 500);
    return JSON.stringify(Object.keys(a.g).sort()) === JSON.stringify(Object.keys(b.g).sort());
  });
  expect(same).toBe(true);
  const kpis = await page.locator(".stage .kpis").allTextContents();
  expect(kpis.length).toBe(2);
  for (const k of kpis) expect(k).toContain("Prep interruptions");
  const fx = fixtures();
  const end = await page.evaluate(() => [LS.app.kpiAt("base", 1e9), LS.app.kpiAt("smart", 1e9)]);
  expect(end[0].games).toBe(fx.base_summary.games);
  expect(end[1].interrupts).toBe(fx.smart_summary.prep_interruptions);
});

test("day selection, restart and clicking to inspect", async ({ page }) => {
  await open(page, "?mode=smart&day=5");
  await page.getByRole("radio", { name: "Sun" }).click();
  expect(await page.evaluate(() => LS.app.state.day)).toBe(0);
  await page.evaluate(() => LS.app.seek(200));
  await page.click("#btnRestart");
  expect(await page.evaluate(() => LS.app.state.t)).toBe(await page.evaluate(() => LS.app.state.tStart));
  // click the first visible group on the canvas
  await page.evaluate(() => LS.app.seek(120));
  const target = await page.evaluate(() => {
    const g = LS.app.sceneAt("smart", 120).groups.find((x) => !x.moving);
    return g && { id: g.id, x: g.x, y: g.y - Math.round(window.FLOOR_LAYOUT.figure.height / 2) };
  });
  expect(target).toBeTruthy();
  const box = await page.locator(".stage canvas").boundingBox();
  const W = await page.evaluate(() => window.FLOOR_LAYOUT.world);
  await page.mouse.click(box.x + (target.x / W.width) * box.width, box.y + (target.y / W.height) * box.height);
  await expect(page.locator("#inspectBody")).toContainText(`Group ${target.id}`);
});

// ------------------------------------------------------------------ scale and compare layout

test("the 960 x 576 world shows at full size on a laptop (single policy)", async ({ page }) => {
  await open(page, "?mode=smart&day=5");                    // 1440 x 900 @2x (config)
  const size = await page.evaluate(() => LS.app.canvasSize("smart"));
  expect(size).toMatchObject({ w: 960, h: 576, shown: true });
});

test("compare on a laptop: switch view, one full-size world, both KPI rows, T switches", async ({ page }) => {
  await open(page, "?mode=compare&day=5");
  expect(await page.evaluate(() => LS.app.state.view)).toBe("switch");
  const shown = await page.evaluate(() => ["base", "smart"].map((p) => LS.app.canvasSize(p)));
  expect(shown.filter((s) => s.shown)).toHaveLength(1);
  expect(shown.find((s) => s.shown).w).toBe(960);
  await expect(page.locator(".stage .kpis span:visible")).toHaveCount(14);   // 7 per policy, both rows
  // same group selected on both sides; switching keeps it and keeps the clock
  await page.evaluate(() => { LS.app.seek(300); LS.app.select({ type: "group", id: LS.app.sceneAt("smart", 300).groups[0].id }); });
  const before = await page.evaluate(() => [LS.app.state.focus, LS.app.state.t]);
  await page.keyboard.press("t");
  const after = await page.evaluate(() => [LS.app.state.focus, LS.app.state.t]);
  expect(after).toEqual([before[0] === "base" ? "smart" : "base", before[1]]);
  expect(await page.evaluate((p) => LS.app.canvasSize(p).shown, after[0])).toBe(true);
  await expect(page.locator("#inspectBody")).toContainText(`${after[0] === "base" ? "base" : "smart"} policy run`);
  await page.getByRole("radio", { name: /Base policy/ }).last().click();
  expect(await page.evaluate(() => LS.app.state.focus)).toBe("base");
});

test("compare on a large monitor: side by side, both worlds crisp at full size", async ({ browser }) => {
  const page = await browser.newPage({ viewport: { width: 2560, height: 1360 }, deviceScaleFactor: 1 });
  await open(page, "?mode=compare&day=5");
  expect(await page.evaluate(() => LS.app.state.view)).toBe("split");
  for (const p of ["base", "smart"]) expect(await page.evaluate((x) => LS.app.canvasSize(x), p)).toMatchObject({ w: 960, h: 576, shown: true });
  // the layout button forces the other view
  await page.click("#btnSplit");
  expect(await page.evaluate(() => LS.app.state.view)).toBe("switch");
  await page.close();
});

test("floor-plan template downloads at the world size", async ({ page }) => {
  await open(page, "?mode=smart&day=5");
  const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#btnTemplate")]);
  expect(dl.suggestedFilename()).toBe("floorplan-template-960x576.png");
  const buf = fs.readFileSync(await dl.path());
  expect([buf.readUInt32BE(16), buf.readUInt32BE(20)]).toEqual([960, 576]);   // PNG IHDR width/height
});

test("a floor plan of the wrong size is flagged, and still drawn to fit", async ({ page }) => {
  const errors = await open(page, "?mode=smart&day=5&t=200");
  const note = await page.evaluate(async () => {
    const A = LS.app.assets(), c = document.createElement("canvas");
    c.width = 640; c.height = 384;
    c.getContext("2d").fillRect(0, 0, 640, 384);
    const img = new Image();
    await new Promise((r) => { img.onload = r; img.src = c.toDataURL(); });
    A.images.set("floorplan/background.png", img);
    const entry = A.report.find((r) => r.path === "floorplan/background.png");   // recorded as missing at load
    entry.ok = true;
    A.checkStrips();
    LS.app.seek(201);
    return A.report.find((r) => r.path === "floorplan/background.png").note;
  });
  expect(note).toContain("expected 960x576");
  expect(errors).toEqual([]);
});
