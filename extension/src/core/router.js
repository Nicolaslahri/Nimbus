// Op router: normalises a request, targets a tab, runs hooks, takes the per-tab lock, checks the snapshot id,
// runs the handler under a timeout/abort, applies afterOp hooks (fencing) and returns an outcome
// { ok:true, result, timing } | { ok:false, error:{code,message,hint,retryable}, timing }.
// The bridge turns the outcome into the right wire shape (v1 or v2).

import { NimbusError, fromChrome, toWire } from "./errors.js";
import { classifyUrl, tabUrl, restrictedMessage } from "./restricted.js";
import { TabQueue } from "./queue.js";

export const DEFAULT_TIMEOUT = 20000;
export const NAV_TIMEOUT = 35000;
export const MIN_TIMEOUT = 200;
export const MAX_TIMEOUT = 180000;
const SLOW_MS = 5000;
const KEEPALIVE_MS = 20000;

/** Accept a v2 request, a v1 flat request, or the bridge's normalised form. Idempotent. */
export function normalizeRequest(msg) {
  if (!msg || typeof msg !== "object") throw new NimbusError("bad_args", "request must be an object");
  if (msg.args && typeof msg.args === "object" && !Array.isArray(msg.args)) {
    const out = { id: msg.id, v: msg.v === 1 ? 1 : 2, op: msg.op, args: msg.args };
    for (const k of ["tab", "frame", "snap", "timeout", "windowId"]) if (msg[k] !== undefined) out[k] = msg[k];
    return out;
  }
  const { id, op, v, ...flat } = msg;
  const out = { id, v: 1, op, args: flat };
  if (flat.windowId !== undefined) out.windowId = flat.windowId;
  return out;
}

export function createRouter({ registry, chromeApi, targets, snapshots, log, queue = new TabQueue(), api, now = () => (globalThis.performance ? performance.now() : Date.now()), isDegraded = () => null }) {
  const inflight = new Set();   // {id, op, tabId, controller, started}
  let stopGen = 0;
  let keepTimer = null;

  function keepAlive() {
    if (keepTimer || !chromeApi || !chromeApi.runtime || !chromeApi.runtime.getPlatformInfo) return;
    keepTimer = setInterval(() => {
      if (!inflight.size) { clearInterval(keepTimer); keepTimer = null; return; }
      try { const p = chromeApi.runtime.getPlatformInfo(); if (p && p.catch) p.catch(() => {}); } catch (_) { /* resets the idle timer */ }
    }, KEEPALIVE_MS);
    if (keepTimer && typeof keepTimer.unref === "function") keepTimer.unref();
  }

  function clampTimeout(entry, req) {
    const base = entry.meta.timeout ?? (entry.meta.kind === "nav" ? NAV_TIMEOUT : DEFAULT_TIMEOUT);
    let t = Number(req.timeout);
    if (!Number.isFinite(t) || t <= 0) t = base;
    return Math.min(MAX_TIMEOUT, Math.max(MIN_TIMEOUT, t));
  }

  function aliasOp(req) {
    // v1 daemons send {op:"reload"} after an update on disk: that means "reload the extension", not "reload the tab".
    if (req.op === "reload" && req.v !== 2) return "reload_extension";
    return req.op;
  }

  /**
   * @param {object} rawReq request in any accepted shape
   * @param {{parent?:object}} [opts] parent ctx: a batch step runs inside its parent's lock, signal and time budget
   */
  async function handle(rawReq, opts = {}) {
    const t0 = now();
    const timing = { queued_ms: 0, run_ms: 0, total_ms: 0 };
    let ctx = null;
    let release = null;
    let entry = null;
    const controller = new AbortController();
    const rec = { id: rawReq && rawReq.id, op: rawReq && rawReq.op, tabId: null, controller, started: Date.now() };
    let timer = null;
    const parent = opts.parent || null;
    const onParentAbort = () => controller.abort(parent.signal.reason);
    const ext = opts.signal || null;   // the bridge's own abort signal for this request
    const onExtAbort = () => controller.abort(new NimbusError("stopped", "Stopped."));
    if (ext) { if (ext.aborted) controller.abort(new NimbusError("stopped", "Stopped.")); else ext.addEventListener("abort", onExtAbort, { once: true }); }
    try {
      const req = normalizeRequest(rawReq);
      const opName = aliasOp(req);
      rec.op = opName;
      entry = registry.getOp(opName);
      if (!entry) {
        const names = registry.listOps().map((o) => o.name);
        throw new NimbusError("unsupported", `Unknown op "${String(opName).slice(0, 40)}".`, { hint: "Known ops: " + names.join(", "), retryable: false });
      }
      const deg = isDegraded(entry);
      if (deg) throw new NimbusError("blocked_by_policy", deg, { retryable: false });
      const args = req.args && typeof req.args === "object" ? req.args : {};
      const timeoutMs = parent ? Math.max(MIN_TIMEOUT, Number(req.timeout) || MAX_TIMEOUT) : clampTimeout(entry, req);
      if (parent) {
        if (parent.signal.aborted) throw parent.signal.reason || new NimbusError("stopped", "Stopped.");
        parent.signal.addEventListener("abort", onParentAbort, { once: true });
      }
      inflight.add(rec);
      keepAlive();
      const myGen = stopGen;
      timer = setTimeout(() => controller.abort(new NimbusError("timeout", `${opName} did not finish in ${timeoutMs} ms.`)), timeoutMs);
      const signal = controller.signal;

      const frameId = req.frame ?? args.frame ?? args.frameId;
      const windowId = req.windowId ?? args.windowId;
      ctx = {
        id: req.id, op: opName, v: req.v, args, meta: entry.meta, req, signal, api,
        tab: null, tabId: null, url: "", windowId, frameId: frameId === undefined || frameId === null ? undefined : Number(frameId),
        snap: req.snap, timing, startedAt: Date.now(), ok: undefined, error: undefined, parent,
        _tabPromise: null,
      };
      ctx.getTab = async () => {
        if (ctx.tab) return ctx.tab;
        if (!ctx._tabPromise) {
          ctx._tabPromise = targets.resolveTab({ tab: req.tab ?? args.tab, windowId }).then((t) => {
            ctx.tab = t; ctx.tabId = t.id; ctx.url = tabUrl(t); rec.tabId = t.id; ctx.windowId = ctx.windowId ?? t.windowId;
            return t;
          }, (e) => { ctx._tabPromise = null; throw e; });
        }
        return ctx._tabPromise;
      };
      ctx.call = (op, a = {}, o = {}) => handle({ id: `${req.id}.${op}`, v: 2, op, args: a, tab: o.tab ?? ctx.tabId ?? undefined, frame: o.frame, snap: o.snap, timeout: o.timeout }, { parent: ctx })
        .then((out) => { if (out.ok) return out.result; throw Object.assign(new NimbusError(out.error.code, out.error.message, { hint: out.error.hint, retryable: out.error.retryable, detail: out.error.detail }), {}); });

      // --- target tab
      if (entry.meta.needsTab) {
        const tab = await raceAbort(ctx.getTab(), signal);
        const info = classifyUrl(ctx.url);
        if (info.restricted && !entry.meta.allowRestricted) {
          throw new NimbusError("restricted_page", restrictedMessage(ctx.url, info.reason), { detail: { reason: info.reason, tabId: tab.id } });
        }
      }

      // --- lock (a child of a batch runs inside the parent's lock when it targets the same tab)
      const lockMode = entry.meta.lock;
      if (entry.meta.needsTab && lockMode !== "none" && !(parent && parent.tabId === ctx.tabId)) {
        const tq = now();
        release = await queue.acquire(ctx.tabId, lockMode === "shared" ? "r" : "w", signal);
        timing.queued_ms = Math.round(now() - tq);
        if (timing.queued_ms > 5 && entry.meta.needsTab) {
          // the page may have navigated while we waited
          try { ctx.tab = await targets.getTab(ctx.tabId); ctx.url = tabUrl(ctx.tab); } catch (e) { throw fromChrome(e, { url: ctx.url }); }
          const info2 = classifyUrl(ctx.url);
          if (info2.restricted && !entry.meta.allowRestricted) throw new NimbusError("restricted_page", restrictedMessage(ctx.url, info2.reason), { detail: { reason: info2.reason } });
        }
      }
      if (myGen !== stopGen && !signal.aborted) throw new NimbusError("stopped", "Stopped before it started.");

      // --- policy hooks (fail closed: a throwing hook vetoes, whatever it threw)
      try { await registry.runHooks("beforeOp", ctx); } catch (e) {
        if (e instanceof NimbusError || (e && typeof e.code === "string")) throw e;
        log && log.error && log.error("beforeOp hook failed", e);
        throw new NimbusError("blocked_by_policy", "A safety check failed, so Nimbus did not act.", { retryable: false, cause: e });
      }

      // --- stale snapshot
      if (entry.meta.snap && req.snap !== undefined && req.snap !== null && ctx.tabId !== null) snapshots.check(ctx.tabId, req.snap);

      // --- run
      const tr = now();
      let result;
      try {
        result = await raceAbort(Promise.resolve().then(() => entry.handler(args, ctx)), signal);
      } catch (e) {
        throw e instanceof NimbusError ? e : fromChrome(e, { url: ctx.url, tabId: ctx.tabId, frameId: ctx.frameId });
      } finally { timing.run_ms = Math.round(now() - tr); }
      if (result === undefined) result = {};

      // bookkeeping: remember the snapshot id a read returned; a navigation op invalidates the tab's snapshot
      if (ctx.tabId !== null && result && typeof result === "object" && (typeof result.snap === "string" || typeof result.snap === "number")) {
        snapshots.set(ctx.tabId, result.snap);
      } else if (ctx.tabId !== null && entry.meta.kind === "nav") {
        snapshots.invalidate(ctx.tabId);
      }

      // --- fencing etc. (fail closed: if a result cannot be fenced it is not returned)
      ctx.ok = true;
      // A batch step's text is fenced once, as part of the parent's result, so children skip afterOp.
      try { if (!parent) result = await registry.chainHooks("afterOp", ctx, result); } catch (e) {
        log && log.error && log.error("afterOp hook failed", e);
        throw new NimbusError("blocked_by_policy", "A safety filter failed, so the page text was withheld.", { retryable: false, cause: e });
      }
      return finish({ ok: true, result });
    } catch (e0) {
      let e = e0;
      if (!(e instanceof NimbusError)) e = fromChrome(e, { url: ctx && ctx.url, tabId: ctx && ctx.tabId });
      // an abort carries its own reason (timeout / stopped); an AbortError from elsewhere is a stop
      if (e.name === "AbortError") e = new NimbusError("stopped", "Stopped.");
      if (ctx) { ctx.ok = false; ctx.error = e; }
      return finish({ ok: false, error: toWire(e) });
    } finally {
      if (timer) clearTimeout(timer);
      if (parent) parent.signal.removeEventListener("abort", onParentAbort);
      if (ext) ext.removeEventListener("abort", onExtAbort);
      if (release) release();
      inflight.delete(rec);
    }

    function finish(out) {
      timing.total_ms = Math.round(now() - t0);
      out.timing = timing;
      if (timing.total_ms > SLOW_MS && log && log.info) log.info(`slow op ${rec.op} ${timing.total_ms}ms (queued ${timing.queued_ms}, run ${timing.run_ms})`);
      if (!out.ok && ctx && !parent && registry.getHooks("afterOp").length) {
        // let observers see failures too (logging, indicator); they cannot alter the error
        registry.notify("afterOp", ctx, undefined);
      }
      return out;
    }
  }

  function raceAbort(p, signal) {
    if (signal.aborted) { p.catch && p.catch(() => {}); return Promise.reject(signal.reason || new NimbusError("stopped", "Stopped.")); }
    return new Promise((resolve, reject) => {
      const on = () => reject(signal.reason || new NimbusError("stopped", "Stopped."));
      signal.addEventListener("abort", on, { once: true });
      p.then((v) => { signal.removeEventListener("abort", on); resolve(v); }, (e) => { signal.removeEventListener("abort", on); reject(e); });
    });
  }

  /** Abort everything in flight and everything queued. */
  async function stop(info = "user") {
    const o = typeof info === "string" ? { reason: info } : (info || {});
    const reason = o.reason || o.source || "user";
    stopGen++;
    const count = inflight.size;
    const err = () => new NimbusError("stopped", reason === "user" ? "Stopped by the user." : `Stopped (${reason}).`);
    for (const r of [...inflight]) { try { r.controller.abort(err()); } catch (_) { /* already done */ } }
    await registry.notify("onStop", { source: "user", ...o, reason });
    return { stopped: true, aborted: count };
  }

  return {
    handle, stop, queue,
    get inflight() { return [...inflight].map((r) => ({ id: r.id, op: r.op, tab: r.tabId, ms: Date.now() - r.started })); },
    get stopGeneration() { return stopGen; },
  };
}
