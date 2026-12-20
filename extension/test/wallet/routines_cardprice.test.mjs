// A product title link reports the price printed elsewhere in its own card (Amazon-style results), not a neighbour's.
import test from "node:test";
import assert from "node:assert";
import { JSDOM } from "jsdom";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");
test("title link gets its own card's price", () => {
  const card = (t, p) => `<div class="card"><h2><a href="/dp/${t}">${t} Notebook</a></h2><div><span>4.3 stars</span></div><div><span>₹${p}</span></div></div>`;
  const dom = new JSDOM(`<body><div class="list">${card("A", 120)}${card("B", 249)}${card("C", 75)}${card("D", 310)}</div></body>`, { url: "https://shop.example/s", runScripts: "outside-only" });
  dom.window.HTMLElement.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 100, bottom: 20, width: 100, height: 20 });
  dom.window.eval(src);
  const out = dom.window.NimbusRoutines.run({ op: "elements", max: 80 }, dom.window.document);
  const by = Object.fromEntries(out.elements.filter((e) => /Notebook/.test(e.label)).map((e) => [e.label[0], e.price]));
  assert.deepStrictEqual(by, { A: "₹120", B: "₹249", C: "₹75", D: "₹310" });
});
