// Export the replay if needed and write the Python state fixtures the tests compare against.
const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

module.exports = async () => {
  const root = path.resolve(__dirname, "..", "..");
  const py = process.env.PYTHON || "python3";
  if (!fs.existsSync(path.join(root, "viewer", "data", "replay.js")))
    execFileSync(py, ["export_replay.py"], { cwd: root, stdio: "inherit" });
  execFileSync(py, ["tests/test_replay.py", "--fixtures-only"], { cwd: root, stdio: "inherit" });
  if (!fs.existsSync(path.join(root, "results", "dashboard.html")))
    execFileSync(py, ["dashboard.py", "--no-png"], { cwd: root, stdio: "inherit" });
};
