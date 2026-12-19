// Shared setup for the page-actions tests: a fixture page with the content scripts injected.
import { loadFixture, loadHTML, FIXTURES, sleep } from "../harness/index.js";
export { sleep };
export const WALLET = ["origin", "mask", "frames", "cart"].map((f) => `wallet/${f}.js`);   // masking and the pay-control classifier (always injected with the page scripts)
export const SCRIPTS = [...WALLET, ...["util", "pointer", "keys", "form", "wait", "review", "wallet_guard", "index"].map((f) => `src/content/actions/${f}.js`)];

export async function open(fixture, opts = {}) {
  const page = opts.html ? await loadHTML(opts.html, opts) : await loadFixture(FIXTURES[fixture] || fixture, opts);
  for (const s of SCRIPTS) page.inject(s);
  const win = page.window;
  const run = async (op, args = {}) => JSON.parse(JSON.stringify(await win.eval(`globalThis.__nimbus.actions.run(${JSON.stringify(op)}, ${JSON.stringify(args)})`)));
  const log = (...types) => {   // record events on the page: log("click","input") then page.eval("window.__ev")
    win.__ev = win.__ev || [];
    for (const t of types) win.document.addEventListener(t, (e) => win.__ev.push([e.type, e.target && (e.target.id || e.target.tagName), e.key || e.inputType || undefined]), true);
  };
  return { page, win, doc: win.document, run, log, ev: () => JSON.parse(JSON.stringify(win.__ev || [])), close: () => page.close() };
}
export const ok = (r) => { if (!r.ok) throw new Error("expected ok, got " + JSON.stringify(r.error)); return r; };
