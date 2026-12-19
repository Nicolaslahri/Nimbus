// Content-script injection helpers. Content scripts are classic files injected on demand with scripting.executeScript
// (never declared statically: the extension does nothing on a page until the daemon asks). They share one namespace,
// globalThis.__nimbus[<ns>], and return JSON. A page-side failure is returned as {__nimbus_error:{code,message}} and
// re-thrown here as a NimbusError, so op code can use plain try/throw on both sides.

import { NimbusError, fromChrome } from "./errors.js";

// Runs inside the page. Must be self-contained.
function pageCall(ns, method, args) {
  try {
    const root = globalThis.__nimbus;
    const mod = root && root[ns];
    if (!mod || typeof mod[method] !== "function") return { __nimbus_missing: true };
    const out = mod[method](...args);
    if (out && typeof out.then === "function") {
      return out.then((v) => (v === undefined ? null : v), (e) => ({ __nimbus_error: { code: (e && e.code) || "internal", message: String((e && e.message) || e), hint: e && e.hint } }));
    }
    return out === undefined ? null : out;
  } catch (e) {
    return { __nimbus_error: { code: (e && e.code) || "internal", message: String((e && e.message) || e), hint: e && e.hint } };
  }
}

function pageProbe(ns) {
  const root = globalThis.__nimbus;
  return !!(root && root[ns]);
}

export function createInjector(chromeApi, { log } = {}) {
  const scripting = () => {
    if (!chromeApi.scripting) throw new NimbusError("unsupported", "chrome.scripting is not available.");
    return chromeApi.scripting;
  };

  function target(tabId, { frameId, frameIds, allFrames, documentIds } = {}) {
    const t = { tabId };
    if (documentIds) t.documentIds = documentIds;
    else if (allFrames && frameId === undefined && !frameIds) t.allFrames = true;
    else if (frameIds) t.frameIds = frameIds;
    else if (frameId !== undefined && frameId !== null) t.frameIds = [frameId];
    return t;
  }

  /**
   * Low level executeScript with error mapping. Returns [{frameId, documentId, result}].
   * @param {number} tabId
   * @param {{func?:Function, args?:any[], files?:string[], frameId?:number, frameIds?:number[], allFrames?:boolean, world?:"ISOLATED"|"MAIN", url?:string}} o
   */
  async function exec(tabId, o = {}) {
    const inj = { target: target(tabId, o) };
    if (o.files) inj.files = o.files; else { inj.func = o.func; inj.args = o.args || []; }
    if (o.world) inj.world = o.world;
    if (o.injectImmediately) inj.injectImmediately = true;
    let res;
    try { res = await scripting().executeScript(inj); } catch (e) {
      throw fromChrome(e, { url: o.url, tabId, frameId: o.frameId });
    }
    if (!Array.isArray(res)) res = [];
    for (const r of res) {
      if (r && r.error) throw fromChrome(new Error(typeof r.error === "string" ? r.error : r.error.message || "script error"), { url: o.url, tabId });
    }
    return res;
  }

  /** Inject `files` if namespace `ns` is not yet defined in the target frame(s). Cheap probe first. */
  async function ensure(tabId, ns, files, o0 = {}) {
    const { files: _ignored, ...o } = o0;
    const probe = await exec(tabId, { ...o, func: pageProbe, args: [ns] });
    const missing = probe.filter((r) => !r.result).map((r) => r.frameId);
    if (!probe.length) throw new NimbusError("frame_gone", "No frame answered.");
    if (missing.length) {
      await exec(tabId, { files, frameIds: missing, url: o.url });
    }
    return { injected: missing, frames: probe.map((r) => r.frameId) };
  }

  /**
   * Call globalThis.__nimbus[ns][method](...args) in a frame (default: top). Returns the JSON result.
   * With allFrames returns [{frameId, result}] instead.
   * If the namespace is missing and `files` is given, injects it and retries once.
   */
  async function call(tabId, ns, method, args = [], o0 = {}) {
    const { files, ...o } = o0;
    const run = () => exec(tabId, { ...o, func: pageCall, args: [ns, method, args] });
    let res = await run();
    if (res.some((r) => r.result && r.result.__nimbus_missing)) {
      if (!files) throw new NimbusError("unsupported", `Page script "${ns}" is not loaded in this frame.`, { hint: "Reload the tab or read the page again." });
      await ensure(tabId, ns, files, o);
      res = await run();
    }
    const unwrap = (r) => {
      const v = r.result;
      if (v && typeof v === "object" && v.__nimbus_error) {
        const er = v.__nimbus_error;
        throw new NimbusError(er.code, er.message, er.hint ? { hint: er.hint } : {});
      }
      if (v && typeof v === "object" && v.__nimbus_missing) throw new NimbusError("frame_gone", `Page script "${ns}" missing after injection.`);
      return v;
    };
    if (o.allFrames) return res.map((r) => ({ frameId: r.frameId, result: unwrap(r) }));
    if (!res.length) throw new NimbusError("frame_gone", "The frame did not answer.");
    return unwrap(res[0]);
  }

  return { exec, ensure, call, target };
}
