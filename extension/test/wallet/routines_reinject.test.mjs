// The broker injects wallet/routines.js before every routine. A second load must keep the first instance (and its
// element refs): otherwise every click on a ref from the previous read is "stale_ref" (live 2026-12-21, Blinkit ADD).
import test from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");

test("injecting routines.js again keeps the same instance and its refs", () => {
  const win = {};
  const ctx = vm.createContext({ window: win, TextEncoder, console });
  vm.runInContext(src, ctx);
  const first = win.NimbusRoutines;
  assert.ok(first && first.__keepRefs === true);
  vm.runInContext(src, ctx);          // the broker's next inject
  assert.strictEqual(win.NimbusRoutines, first);
});
