// node extension/tests/run_all.cjs   (set NIMBUS_REQUIRE_CHROME=1 to fail instead of skipping when Chrome is missing)
const { spawnSync } = require("child_process"), path = require("path");
let bad = 0;
for (const f of ["origin", "unit", "pair", "fill", "broker", "cart", "background", "redteam", "shield"]) {
  const r = spawnSync(process.execPath, [path.join(__dirname, f + ".test.cjs")], { stdio: "inherit" });
  if (r.status !== 0) { bad++; console.log("FAILED: " + f); }
}
process.exit(bad ? 1 : 0);
