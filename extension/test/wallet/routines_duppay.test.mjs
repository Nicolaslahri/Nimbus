// The same pay control drawn twice is one action; two different pay controls stay ambiguous.
import test from "node:test";
import assert from "node:assert";
import { JSDOM } from "jsdom";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");
function run(html) {
  const dom = new JSDOM(`<body>${html}</body>`, { url: "https://shop.example/checkout", runScripts: "outside-only" });
  dom.window.HTMLElement.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 100, bottom: 20, width: 100, height: 20 });
  dom.window.TextEncoder = TextEncoder;
  dom.window.eval(src);
  return dom.window.NimbusRoutines.run({ op: "find_control", tiers: [{ css: "button", text: "^\\s*pay (with|using)\\b", innermost: true }] }, dom.window.document);
}
test("twin identical pay buttons -> found", () => {
  const out = run(`<form action="/order"><button>Pay with credit card **0007</button></form><form action="/order"><button>Pay with credit card **0007</button></form>`);
  assert.strictEqual(out.status, "found");
});
test("identical ADD buttons with no shared target stay ambiguous", () => {
  const out = run(`<div><button>Pay with card</button></div><div><button>Pay with card</button></div>`);
  assert.strictEqual(out.status, "ambiguous");
});
test("two different pay buttons -> ambiguous", () => {
  const out = run(`<button>Pay with credit card **0007</button><button>Pay with UPI</button>`);
  assert.strictEqual(out.status, "ambiguous");
});
