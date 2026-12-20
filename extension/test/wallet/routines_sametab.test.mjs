// A same-site link that opens a new tab is followed in this tab, so the shopper keeps reading the page it opened.
import test from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");
test("click source has the same-tab rule for target=_blank same-origin links", () => {
  assert.match(src, /target"\) \|\| ""\)\.toLowerCase\(\) === "_blank"/);
  assert.match(src, /u\.origin === doc\.location\.origin/);
  assert.match(src, /doc\.location\.assign\(u\.href\)/);
});
