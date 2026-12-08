// Playwright tests for the Live Simulation viewer, the asset preview tool and the dashboard.
// Run from tests/e2e:  npm install && npx playwright test
const { defineConfig } = require("@playwright/test");

module.exports = defineConfig({
  testDir: ".",
  timeout: 60_000,
  globalSetup: require.resolve("./global-setup.js"),
  reporter: [["list"]],
  use: { browserName: "chromium", viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 },
});
