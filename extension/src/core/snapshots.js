// Remembers, per tab, the id of the last page snapshot handed to the daemon so an action that carries `snap` can be
// refused (stale_snapshot) when the page navigated or the element map was invalidated since. Mirrored to
// storage.session so a service-worker restart does not turn every in-flight snapshot into "unknown".

import { NimbusError } from "./errors.js";

const KEY = "core.snaps";

export function createSnapshotTracker({ storage, log, debounceMs = 150 } = {}) {
  /** @type {Map<number,string>} */
  const snaps = new Map();
  let timer = null;
  let loaded = false;
  const ready = (async () => {
    try {
      const saved = storage ? await storage.session.get(KEY, null) : null;
      if (saved && typeof saved === "object") for (const [k, v] of Object.entries(saved)) if (!snaps.has(Number(k))) snaps.set(Number(k), v);
    } catch (e) { log && log.warn && log.warn("snapshot restore failed", e); }
    loaded = true;
  })();

  function persist() {
    if (!storage || timer) return;
    timer = setTimeout(async () => {
      timer = null;
      try { await storage.session.set(KEY, Object.fromEntries(snaps)); } catch (_) { /* session storage is best effort */ }
    }, debounceMs);
    if (timer && typeof timer.unref === "function") timer.unref();
  }

  const key = (v) => (v === undefined || v === null ? null : String(v));
  return {
    ready,
    get loaded() { return loaded; },
    get(tabId) { return snaps.get(tabId); },
    set(tabId, snap) {
      const k = key(snap);
      if (k === null || tabId === undefined || tabId === null) return;
      snaps.set(tabId, k);
      persist();
    },
    invalidate(tabId) { if (snaps.delete(tabId)) persist(); },
    clear() { snaps.clear(); persist(); },
    /** Throws stale_snapshot unless `snap` is the current snapshot of the tab. */
    check(tabId, snap) {
      const want = key(snap);
      if (want === null) return;
      const have = snaps.get(tabId);
      if (have === undefined) {
        throw new NimbusError("stale_snapshot", "No current snapshot for this tab (it navigated, reloaded or was never read).", { detail: { given: want } });
      }
      if (have !== want) {
        throw new NimbusError("stale_snapshot", `Snapshot ${want} is out of date (current is ${have}).`, { detail: { given: want, current: have } });
      }
    },
    entries() { return Object.fromEntries(snaps); },
  };
}
