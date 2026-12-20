// A transparent submit input labelled by an aria-hidden span elsewhere (Amazon's Add to Cart) is listed with its label.
import test from "node:test";
import assert from "node:assert";
import { JSDOM } from "jsdom";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");
test("labelledby + opacity 0.01 overlay input is listed as Add to Cart", () => {
  const links = Array.from({ length: 120 }, (_, i) => `<a href="/p${i}">Link ${i}</a>`).join("");
  const html = `<body>${links}<span class="a-button"><input id="atc" type="submit" style="opacity:0.01" aria-labelledby="atc-text"><span id="atc-text" aria-hidden="true">Add to Cart</span></span></body>`;
  const dom = new JSDOM(html, { url: "https://shop.example/dp/1", runScripts: "outside-only" });
  dom.window.HTMLElement.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 100, bottom: 20, width: 100, height: 20 });
  dom.window.eval(src);
  const out = dom.window.NimbusRoutines.run({ op: "elements", max: 80 }, dom.window.document);
  assert.ok(out.elements.some((e) => e.kind === "button" && /add to cart/i.test(e.label)), JSON.stringify(out.elements.slice(-3)));
});
