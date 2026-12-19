// Ops and UI commands the core owns: caps, ping, stop, status, reload_extension; UI: stop, logs, caps, perm_status.

export function registerBuiltins(api, { core }) {
  const { registerOp, registerUi } = api;
  const manifest = () => { try { return api.chrome.runtime.getManifest(); } catch (_) { return {}; } };

  async function perms() {
    const out = { host_all: false, downloads: false, debugger: false, granted: { permissions: [], origins: [] } };
    try {
      const p = await api.chrome.permissions.getAll();
      out.granted = { permissions: p.permissions || [], origins: p.origins || [] };
      out.host_all = out.granted.origins.some((o) => o === "<all_urls>" || o === "*://*/*" || o === "http://*/*" || o === "https://*/*");
      out.downloads = out.granted.permissions.includes("downloads");
      out.debugger = out.granted.permissions.includes("debugger");
    } catch (_) { /* permissions API missing in tests */ }
    return out;
  }

  registerOp("ping", async () => ({ pong: true, t: Date.now() }), { kind: "read", needsTab: false, lock: "none", timeout: 3000 });

  registerOp("caps", async () => {
    const m = manifest();
    return {
      name: m.name, version: m.version, protocol: 2, min_chrome: m.minimum_chrome_version,
      ops: api.listOps(), modules: core.modules, degraded: core.degraded(),
      permissions: await perms(), conflicts: core.registry.conflicts.slice(),
    };
  }, { kind: "read", needsTab: false, lock: "none", timeout: 5000 });

  registerOp("status", async () => ({
    inflight: core.router.inflight, snapshots: Object.keys(core.snapshots.entries()).length,
    locks: core.router.queue.size, modules: core.modules, degraded: core.degraded(), uptime_s: Math.round((Date.now() - core.startedAt) / 1000),
  }), { kind: "read", needsTab: false, lock: "none", timeout: 3000 });

  registerOp("stop", async (args) => api.stop(args && args.reason ? String(args.reason).slice(0, 40) : "daemon"), { kind: "act", needsTab: false, lock: "none", timeout: 5000, snap: false });

  registerOp("reload_extension", async () => {
    setTimeout(() => { try { api.chrome.runtime.reload(); } catch (_) { /* nothing to do */ } }, 100);   // after the reply is sent
    return { reloading: true };
  }, { kind: "act", needsTab: false, lock: "none", timeout: 3000, snap: false });

  registerUi("stop", async () => { const r = await api.stop("user"); return { ...r }; });
  registerUi("logs", async (msg) => ({ logs: api.log.entries(Math.min(500, Number(msg && msg.n) || 100)) }));
  registerUi("caps", async () => ({ ops: api.listOps().map((o) => o.name), modules: core.modules, degraded: core.degraded(), version: manifest().version }));
  registerUi("perm_status", async () => perms());
}
