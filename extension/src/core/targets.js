// Tab and window targeting. Order: explicit tab id, else explicit window's active tab, else the active tab of the
// window the user was last in (normal windows only, never a popup/devtools window), else any active tab.

import { NimbusError } from "./errors.js";

const isId = (n) => Number.isInteger(n) && n >= 0;

export function createTargets(chromeApi, { log } = {}) {
  const tabsApi = () => chromeApi.tabs;

  async function getTab(tabId) {
    if (!isId(tabId)) throw new NimbusError("bad_args", "tab must be a non-negative integer id");
    try {
      const t = await tabsApi().get(tabId);
      if (!t) throw new NimbusError("no_tab", `No tab ${tabId}.`);
      return t;
    } catch (e) {
      if (e instanceof NimbusError) throw e;
      throw new NimbusError("no_tab", `No tab ${tabId}.`, { cause: e });
    }
  }

  /** @param {{tab?:number, windowId?:number}} want */
  async function resolveTab({ tab, windowId } = {}) {
    if (tab !== undefined && tab !== null) return getTab(Number(tab));
    if (windowId !== undefined && windowId !== null) {
      if (!isId(Number(windowId))) throw new NimbusError("bad_args", "windowId must be an integer");
      let r = [];
      try { r = await tabsApi().query({ active: true, windowId: Number(windowId) }); } catch (e) {
        throw new NimbusError("no_tab", `No window ${windowId}.`, { cause: e, hint: "That window is gone. List windows and pick another." });
      }
      if (!r.length) throw new NimbusError("no_tab", `Window ${windowId} has no active tab.`);
      return r[0];
    }
    const tries = [
      { active: true, lastFocusedWindow: true, windowType: "normal" },
      { active: true, currentWindow: true, windowType: "normal" },
      { active: true, windowType: "normal" },
      { active: true },
    ];
    for (const q of tries) {
      let r = [];
      try { r = await tabsApi().query(q); } catch (e) { log && log.debug && log.debug("tabs.query failed", e && e.message); continue; }
      if (r && r.length) {
        if (q.windowType && r.length > 1) {
          // several windows: prefer the focused one
          const f = r.find((t) => t.highlighted && t.windowId !== undefined);
          return f || r[0];
        }
        return r[0];
      }
    }
    throw new NimbusError("no_tab", "No browser tab is open.", { hint: "Open a browser window first." });
  }

  /** Frame checks: is frameId present in the tab? Needs webNavigation (optional); returns null when unknown. */
  async function frameExists(tabId, frameId) {
    const wn = chromeApi.webNavigation;
    if (!wn || !wn.getFrame) return null;
    try { return !!(await wn.getFrame({ tabId, frameId })); } catch (_) { return false; }
  }

  return { getTab, resolveTab, frameExists, isId };
}
