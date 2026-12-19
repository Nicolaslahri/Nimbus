// Service-worker side of the popup and options page. The UI sends { type: 'nimbus:ui', cmd, ... } (see messages.js);
// core/events.js routes it to the handlers registered here. Module #9 of background.js: it needs the bridge client
// (created by bridge.register) and the safety store (api.safety, set by safety.register).

import { getClient } from "../bridge/index.js";
import { getProfile, saveProfile } from "../profile/store.js";
import { listFiles } from "../profile/files.js";
import { normalizeHost } from "../safety/store.js";
import { toUiStatus, siteModeFromLevel, levelFromSiteMode, profileToSchema, profileToUi, hostFromOrigin, stripWildcard } from "./status.js";

export function register(api) {
  const chromeApi = api.chrome;
  const bridge = async () => {
    const c = getClient();
    if (!c) throw new Error("Nimbus is still starting. Try again in a moment.");
    await c.start();
    return c;
  };
  const store = () => {
    if (!api.safety || !api.safety.store) throw new Error("Site settings are not available.");
    return api.safety.store;
  };
  const status = async () => toUiStatus((await bridge()).getStatus());

  api.registerUi("status", async () => status());

  api.registerUi("pair", async (msg) => {
    const code = String(msg.code || "").trim();
    if (!code) throw new Error("No pairing code.");
    const c = await bridge();
    await c.setConfig({ token: code, enabled: true });
    c.ensureConnected("manual");
    return status();
  });
  api.registerUi("unpair", async () => { const c = await bridge(); await c.setConfig({ token: "" }); return status(); });
  api.registerUi("connect", async () => { const c = await bridge(); await c.setConfig({ enabled: true }); c.ensureConnected("manual"); return status(); });
  api.registerUi("disconnect", async () => { const c = await bridge(); await c.setConfig({ enabled: false }); return status(); });

  api.registerUi("site_get", async (msg) => {
    const origin = String(msg.origin || "");
    const r = await store().resolve(origin.endsWith("/") ? origin : origin + "/");
    let granted = true;
    if (/^https?:/i.test(origin) && chromeApi && chromeApi.permissions) {
      try { granted = await chromeApi.permissions.contains({ origins: [new URL(origin).origin + "/*"] }); } catch { granted = false; }
    }
    return { origin, mode: siteModeFromLevel(r.level, r.source), source: r.source, reason: r.why || "", granted };
  });
  api.registerUi("site_set", async (msg) => {
    const host = hostFromOrigin(msg.origin);
    if (!host) throw new Error("This page cannot be changed.");
    await store().setSite(host, levelFromSiteMode(msg.mode));
    api.broadcast && api.broadcast("site", { origin: msg.origin });
    return {};
  });

  api.registerUi("settings_get", async () => {
    const [s, c, p, files] = await Promise.all([store().get(), bridge(), getProfile(), listFiles().catch(() => [])]);
    return {
      port: c.getStatus().port,
      blocklist: s.blocklist,
      readonlyList: Object.entries(s.sites).filter(([, l]) => l === "readonly").map(([h]) => h),
      profile: profileToUi(p.profile),
      files,
    };
  });
  api.registerUi("settings_set", async (msg) => {
    if (msg.port !== undefined) { const c = await bridge(); await c.setConfig({ port: msg.port }); }
    if (Array.isArray(msg.blocklist)) await store().update({ blocklist: [...new Set(msg.blocklist.map(stripWildcard).filter(Boolean))] });
    if (Array.isArray(msg.readonlyList)) {
      const want = new Set(msg.readonlyList.map(stripWildcard).filter(Boolean).map(normalizeHost));
      const now = await store().get();
      for (const [h, l] of Object.entries(now.sites)) if (l === "readonly" && !want.has(h)) await store().setSite(h, null);
      for (const h of want) if (now.sites[h] !== "readonly") await store().setSite(h, "readonly");
    }
    if (msg.profile && typeof msg.profile === "object") await saveProfile(undefined, profileToSchema(msg.profile));
    return {};
  });
  // The worker reads the file bytes from the same IndexedDB the options page writes to, so there is nothing to mirror.
  api.registerUi("files_changed", async () => ({}));
}
