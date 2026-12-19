// Shared setup for the page-snapshot tests: a jsdom page (with the harness layout stubs) with the three content scripts injected.
import { loadFixture, loadHTML, sleep } from "../harness/index.js";
export { sleep };
export const SCRIPTS = [...["origin", "mask", "frames", "cart"].map((f) => `wallet/${f}.js`), ...["a11y", "extract", "snapshot"].map((f) => `src/content/snapshot/${f}.js`)];

export async function open(html, opts = {}) {
  const page = opts.fixture ? await loadFixture(opts.fixture, opts) : await loadHTML(html, opts);
  for (const s of SCRIPTS) page.inject(s);
  const win = page.window;
  const run = async (op, args = {}) => JSON.parse(JSON.stringify(await win.__nimbus.snapshot.run(op, args)));
  const state = (args) => run("state", args);
  return { page, win, doc: win.document, run, state, close: () => page.close() };
}
export const byName = (r, name) => (r.elements || []).find((e) => e.name === name);
export const names = (r) => (r.elements || []).map((e) => e.name);
