// A page's add-to-cart control is listed even when it comes after the cap of ordinary controls (Amazon product pages).
import test from "node:test";
import assert from "node:assert";
import { JSDOM } from "jsdom";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");
test("add to cart after 150 links is still listed", () => {
  const links = Array.from({ length: 150 }, (_, i) => `<a href="/p${i}">Link ${i}</a>`).join("");
  const dom = new JSDOM(`<body>${links}<form><input type="submit" value="Add to Cart"></form></body>`, { url: "https://shop.example/item", runScripts: "outside-only" });
  // jsdom has no layout: give every element a size so it counts as visible
  dom.window.HTMLElement.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 100, bottom: 20, width: 100, height: 20 });
  dom.window.eval(src);
  const out = dom.window.NimbusRoutines.run({ op: "elements", max: 80 }, dom.window.document);
  assert.ok(out.ok);
  assert.ok(out.elements.some((e) => /add to cart/i.test(e.label)), "add to cart listed");
  assert.ok(out.elements.length <= 100);
});
