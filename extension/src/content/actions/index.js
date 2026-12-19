// Nimbus page actions: dispatcher. ops/act.js calls globalThis.__nimbus.actions.run(op, args) in a frame and gets
// plain JSON back: {ok:true, ...result} or {ok:false, error:{code,message,hint,retryable}}. Never throws.
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const table = { click: A.click, hover: A.hover, drag: A.drag, type: A.type, key: A.key, select: A.select, upload: A.upload, scroll: A.scroll, wait_for: A.wait_for, rect: A.rect };
  for (const k of ["highlight", "unhighlight", "probe_el", "draw_anchor", "draw_rects", "draw_watch"]) if (A[k]) table[k] = A[k];   // review.js: look-only ops

  A.probe = async function probe(a) {   // is the target in this frame? (no side effects; lets ops/act.js pick the frame)
    const spec = A.specFrom(a);
    if (spec.n == null && !spec.selector && !spec.role && !spec.name && !spec.text) {
      return { found: a.probe_for === "upload" ? A.deepQueryAll("input[type=file]", { limit: 1 }).length > 0 : false };
    }
    let els = null;
    try { els = A.findAll(spec); } catch (e) { return { found: false }; }
    return { found: !!(els && els.length) };
  };
  table.probe = A.probe;
  A.ops = Object.keys(table);
  A.abort = function abort() { A.state.abortGen++; return { aborted: true }; };
  A.run = async function run(op, args) {
    const fn = table[op];
    if (!fn) return { ok: false, error: { code: "unsupported", message: "unknown page action " + op, hint: "", retryable: false } };
    A.state.inflight++;
    try {
      const r = await fn(args || {});
      return Object.assign({ ok: true }, r);
    } catch (e) {
      return { ok: false, error: A.toError(e) };
    } finally { A.state.inflight--; }
  };
  A.loaded = true;
})();
