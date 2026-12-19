// Wires chrome.* events to the hook bus, the snapshot tracker and the daemon event sink. Must run synchronously at
// service-worker start (MV3 only delivers events to listeners registered in the first turn).

import { classifyUrl } from "./restricted.js";

export function wireChromeEvents({ chromeApi, registry, snapshots, emit, log, stop, ui, hasUi, isUiSender }) {
  const c = chromeApi;
  if (!c) return () => {};
  const off = [];
  const on = (ev, fn) => { try { if (ev && ev.addListener) { ev.addListener(fn); off.push(() => ev.removeListener && ev.removeListener(fn)); } } catch (e) { log.warn("listener failed", e && e.message); } };

  const tabEvent = (ev) => registry.notify("onTabEvent", ev);

  if (c.tabs) {
    on(c.tabs.onCreated, (tab) => {
      tabEvent({ type: "created", tabId: tab.id, windowId: tab.windowId });
      emit("tab", { type: "created", tab: tab.id, window: tab.windowId });
    });
    on(c.tabs.onRemoved, (tabId, info) => {
      snapshots.invalidate(tabId);
      tabEvent({ type: "removed", tabId, windowId: info && info.windowId, windowClosing: !!(info && info.isWindowClosing) });
      emit("tab", { type: "removed", tab: tabId });
    });
    on(c.tabs.onActivated, (info) => {
      tabEvent({ type: "activated", tabId: info.tabId, windowId: info.windowId });
      emit("tab", { type: "activated", tab: info.tabId, window: info.windowId });
    });
    on(c.tabs.onReplaced, (added, removed) => {
      snapshots.invalidate(removed); snapshots.invalidate(added);
      tabEvent({ type: "replaced", tabId: added, replacedTabId: removed });
    });
    on(c.tabs.onUpdated, (tabId, change, tab) => {
      const navigating = change.status === "loading" || change.url !== undefined;
      if (navigating) {
        snapshots.invalidate(tabId);
        tabEvent({ type: "navigated", tabId, url: change.url || (tab && tab.url) || "", status: change.status });
      }
      if (change.url !== undefined || change.status !== undefined || change.title !== undefined) {
        tabEvent({ type: "updated", tabId, change });
      }
      if (change.status === "complete") {
        const url = (tab && tab.url) || "";
        emit("nav", { tab: tabId, url, status: "complete", restricted: classifyUrl(url).restricted });
      }
    });
  }

  if (c.runtime) {
    on(c.runtime.onStartup, () => registry.notify("onStartup", { reason: "startup" }));
    on(c.runtime.onInstalled, (d) => registry.notify("onStartup", { reason: (d && d.reason) || "installed", previousVersion: d && d.previousVersion }));
    on(c.runtime.onMessage, (msg, sender, sendResponse) => {
      // Only claim commands registered through registerUi; the rest belong to the bridge's or safety's own listeners.
      if (!msg || msg.type !== "nimbus:ui" || !hasUi(msg.cmd)) return false;
      if (!isUiSender(sender)) { sendResponse({ ok: false, error: { code: "blocked_by_policy", message: "Only the Nimbus popup and options page may send commands." } }); return false; }
      ui(msg, sender).then(sendResponse, (e) => sendResponse({ ok: false, error: { code: "internal", message: String((e && e.message) || e) } }));
      return true;
    });
  }

  if (c.commands) on(c.commands.onCommand, (cmd) => { if (cmd === "stop-nimbus") stop("shortcut"); });

  return () => off.forEach((f) => f());
}
