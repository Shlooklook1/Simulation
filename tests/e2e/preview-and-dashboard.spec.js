// Asset preview tool and the existing dashboard.
const { test, expect } = require("@playwright/test");
const path = require("path");

const ROOT = path.resolve(__dirname, "..", "..");
const PREVIEW = "file://" + path.join(ROOT, "tools", "asset-preview.html");
const DASHBOARD = "file://" + path.join(ROOT, "results", "dashboard.html");

/** Draw a test strip in the browser and return it as a PNG buffer. */
async function makeStrip(page, { width, frames, liftFrame = -1, soft = false, feet = 39 }) {
  const b64 = await page.evaluate(({ width, frames, liftFrame, soft, feet }) => {
    const c = document.createElement("canvas");
    c.width = width; c.height = 40;
    const x = c.getContext("2d");
    for (let f = 0; f < frames; f++) {
      const lift = f === liftFrame ? 3 : 0, x0 = f * 32;
      x.fillStyle = "#2b231e"; x.fillRect(x0 + 4, feet - 36 - lift, 25, 37);     // a 25 x 37 person
      x.fillStyle = "#5f87a2"; x.fillRect(x0 + 6, feet - 22 - lift, 21, 12);
    }
    if (soft) { x.fillStyle = "rgba(95,135,162,0.5)"; x.fillRect(1, 20, 1, 1); }
    return c.toDataURL("image/png").split(",")[1];
  }, { width, frames, liftFrame, soft, feet });
  return Buffer.from(b64, "base64");
}

test("asset preview accepts a clean strip", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(PREVIEW);
  const buf = await makeStrip(page, { width: 128, frames: 4 });
  await page.setInputFiles("#file", { name: "walk_down.png", mimeType: "image/png", buffer: buf });
  await expect(page.locator("#report")).toContainText("Looks good");
  expect(await page.locator("#state").inputValue()).toBe("walk_down");
  expect(await page.locator("#frames").inputValue()).toBe("4");
  await expect(page.locator("#framesBox figure")).toHaveCount(4);
  expect([await page.locator("#fw").inputValue(), await page.locator("#fh").inputValue()]).toEqual(["32", "40"]);
  expect(await page.evaluate(() => AP.checks().find((c) => c.check === "Size").text)).toContain("25 × 37");
  expect(errors).toEqual([]);
});

test("asset preview flags width, feet, anchor and soft edges, and applies suggestions", async ({ page }) => {
  await page.goto(PREVIEW);
  const buf = await makeStrip(page, { width: 133, frames: 4, liftFrame: 2, soft: true, feet: 37 });
  await page.setInputFiles("#file", { name: "idle.png", mimeType: "image/png", buffer: buf });
  const checks = await page.evaluate(() => AP.checks());
  const by = (name) => checks.find((c) => c.check === name);
  expect(by("Width").level).toBe("error");
  expect(by("Feet").level).toBe("warn");
  expect(by("Soft pixels").level).toBe("warn");
  expect(by("Anchor y").text).toContain("Suggested anchor y: 37");
  await page.locator('#report li[data-check="Anchor y"] button').click();
  await expect(page.locator("#ay")).toHaveValue("37");
  await expect(page.locator("#snippet")).toContainText("anchor: [16, 37]");
  // speed and scale controls
  await page.locator("#fps").fill("12");
  await expect(page.locator("#snippet")).toContainText("fps: 12");
});

test("existing dashboard still works and links to the Live Simulation", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(DASHBOARD);
  await expect(page.locator("#viewTabs button")).toHaveCount(4);
  for (const view of ["base", "compare", "summary", "smart"]) {
    await page.click(`#viewTabs button[data-view="${view}"]`);
    await expect(page.locator(`#viewTabs button[data-view="${view}"]`)).toHaveClass(/on/);
  }
  const link = page.locator("#viewTabs a.tab-link");
  await expect(link).toHaveText("Live Simulation");
  await link.click();
  await page.waitForFunction(() => window.LS && window.LS.app);
  await expect(page.locator(".brand h1")).toHaveText("Live Simulation");
  expect(errors).toEqual([]);
});
