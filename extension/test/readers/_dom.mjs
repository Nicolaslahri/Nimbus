// Shared helper: a jsdom window with the reader content scripts loaded the way the extension injects them.
import { JSDOM } from "jsdom";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const SRC = join(dirname(fileURLToPath(import.meta.url)), "../../src/content/readers");
export const FILES = ["common.js", "media.js", "youtube.js", "gmail.js", "whatsapp.js", "gdocs.js", "generic.js"];

export function page(html, url, opts = {}) {
  const dom = new JSDOM(html, { url, runScripts: "outside-only", pretendToBeVisual: true, ...opts });
  const w = dom.window;
  if (opts.fetch) w.fetch = opts.fetch;
  for (const f of FILES) w.eval(readFileSync(join(SRC, f), "utf8"));
  const run = async (name, args) => w.__nimbus.readers.run(name, args || {});
  // unwrap the envelope the way ops/read.js does: throw on error
  const call = async (name, args) => {
    const r = await run(name, args);
    if (!r.ok) throw Object.assign(new Error(r.error.message), r.error);
    return JSON.parse(JSON.stringify(r.result));   // plain JSON, same as what crosses executeScript
  };
  return { dom, w, document: w.document, run, call };
}
