// Op registry and hook bus. Parts never edit each other's files: they call register(api) with
//   api.registerOp(name, handler, meta)   handler(args, ctx) -> result (any JSON-able value), throw NimbusError on failure
//   api.registerHook(kind, fn)            see HOOK_KINDS
//   api.registerUi(cmd, handler)          popup/options commands: handler(msg, sender) -> object merged into {ok:true,...}
//
// Op meta: { kind: 'read'|'act'|'nav'|'sensitive', needsTab: bool, frames: bool, timeout?: ms,
//            allowRestricted?: bool (run even on chrome:// etc, default true only for kind 'nav'),
//            snap?: bool (check req.snap against the last snapshot of the tab; default true for act/sensitive),
//            lock?: 'shared'|'exclusive'|'none' (default shared for read, exclusive otherwise; ops without a tab never lock) }
//
// Hook kinds and signatures (all may be async; first-registered runs first):
//   beforeOp(ctx)            throw NimbusError('blocked_by_policy'|'needs_confirm'|'site_readonly') to veto. Fails closed.
//   afterOp(ctx, result)     ctx.ok tells success. Return a value to replace the result (fencing). Throwing fails closed.
//   onStop(info)             user pressed Stop: abort in-flight work. info = {reason}
//   onTabEvent(ev)           ev = {type:'created'|'updated'|'activated'|'removed'|'navigated'|'replaced', tabId, ...}
//   onStartup(info)          browser start / extension install or update. info = {reason, previousVersion?}
//   onStatus(status)         bridge state changed (bridge reports it through api.reportStatus)

export const HOOK_KINDS = Object.freeze(["beforeOp", "afterOp", "onStop", "onTabEvent", "onStartup", "onStatus"]);
export const OP_KINDS = Object.freeze(["read", "act", "nav", "sensitive"]);

export function normalizeMeta(meta = {}) {
  const kind = OP_KINDS.includes(meta.kind) ? meta.kind : "act";   // fail closed: an op that does not say it only reads is treated as one that acts
  const needsTab = meta.needsTab === undefined ? true : !!meta.needsTab;
  return {
    kind,
    needsTab,
    frames: !!meta.frames,
    timeout: Number.isFinite(meta.timeout) ? meta.timeout : undefined,
    allowRestricted: meta.allowRestricted === undefined ? kind === "nav" : !!meta.allowRestricted,
    snap: meta.snap === undefined ? kind === "act" || kind === "sensitive" : !!meta.snap,
    lock: meta.lock || (kind === "read" ? "shared" : "exclusive"),
    ...(meta.owner ? { owner: String(meta.owner) } : {}),
  };
}

export function createRegistry({ log } = {}) {
  const ops = new Map();
  const hooks = Object.fromEntries(HOOK_KINDS.map((k) => [k, []]));
  const ui = new Map();
  const conflicts = [];
  const warn = (...a) => { try { log && log.warn && log.warn(...a); } catch (_) { /* logging must not throw */ } };

  function registerOp(name, handler, meta) {
    if (typeof name !== "string" || !name || typeof handler !== "function") throw new TypeError("registerOp(name, handler, meta)");
    if (ops.has(name)) { conflicts.push(name); warn("op re-registered, last one wins:", name); }
    ops.set(name, { name, handler, meta: normalizeMeta(meta) });
  }
  function registerHook(kind, fn) {
    if (!HOOK_KINDS.includes(kind)) throw new TypeError("unknown hook kind " + kind);
    if (typeof fn !== "function") throw new TypeError("hook must be a function");
    hooks[kind].push(fn);
    return () => { const i = hooks[kind].indexOf(fn); if (i >= 0) hooks[kind].splice(i, 1); };
  }
  function registerUi(cmd, handler) {
    if (typeof cmd !== "string" || typeof handler !== "function") throw new TypeError("registerUi(cmd, handler)");
    if (ui.has(cmd)) { conflicts.push("ui:" + cmd); warn("ui command re-registered, last one wins:", cmd); }
    ui.set(cmd, handler);
  }
  const getOp = (name) => ops.get(name);
  const listOps = () => [...ops.values()].map((o) => ({ name: o.name, ...o.meta }));
  const getHooks = (kind) => hooks[kind] || [];
  const getUi = (cmd) => ui.get(cmd);

  /** Run hooks in order. mode 'all': run every hook, collect errors; 'chain': pass the value along; 'veto': first throw wins. */
  async function runHooks(kind, ...args) {
    for (const fn of getHooks(kind).slice()) await fn(...args);
  }
  async function chainHooks(kind, ctx, value) {
    let v = value;
    for (const fn of getHooks(kind).slice()) {
      const r = await fn(ctx, v);
      if (r !== undefined) v = r;
    }
    return v;
  }
  /** Notification hooks: every hook runs even when one throws; errors are logged, never propagated. */
  async function notify(kind, ...args) {
    for (const fn of getHooks(kind).slice()) {
      try { await fn(...args); } catch (e) { warn(kind + " hook failed:", e && e.message); }
    }
  }

  return { registerOp, registerHook, registerUi, getOp, listOps, getHooks, getUi, runHooks, chainHooks, notify, conflicts, _ops: ops };
}

// Process-wide default instance: modules that call `import { registerOp } from '../registry.js'` (instead of using the
// api they are handed) land in the same registry the router reads.
export const defaultRegistry = createRegistry();
export const registerOp = defaultRegistry.registerOp;
export const registerHook = defaultRegistry.registerHook;
export const registerUi = defaultRegistry.registerUi;
export const getOp = defaultRegistry.getOp;
export const listOps = defaultRegistry.listOps;
