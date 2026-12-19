// Structured errors for the Nimbus Hands protocol v2. Every failure that reaches the daemon is a NimbusError
// {code, message, hint, retryable}. Anything else thrown inside an op is wrapped as `internal`.

export const CODES = Object.freeze([
  "restricted_page", "no_tab", "stale_ref", "stale_snapshot", "not_visible", "blocked_by_overlay", "frame_gone",
  "timeout", "blocked_by_policy", "needs_confirm", "site_readonly", "stopped", "bad_args", "unsupported", "internal",
]);

// Codes a caller can usefully retry as is (after a fresh read where noted in the hint).
const RETRYABLE = new Set(["stale_ref", "stale_snapshot", "frame_gone", "timeout", "blocked_by_overlay", "not_visible", "internal"]);

const HINTS = {
  restricted_page: "This page cannot be read or controlled (browser-internal or store page). Navigate to a normal web page first.",
  no_tab: "The tab is gone. List the tabs, then pick one.",
  stale_ref: "The element is gone or changed. Read the page again and use the new number.",
  stale_snapshot: "The page changed since that snapshot. Read the page again (state) and retry with the new snap.",
  not_visible: "The element is off screen or hidden. Scroll to it or read the page again.",
  blocked_by_overlay: "Something covers the element (dialog, banner). Close it first, then retry.",
  frame_gone: "The frame was removed or navigated. Read the page again.",
  timeout: "The page or tab did not answer in time. Retry, or wait for the page to finish loading.",
  blocked_by_policy: "Nimbus is not allowed to do this on this site.",
  needs_confirm: "The user must confirm this action first.",
  site_readonly: "This site is read-only for Nimbus. The user can change it in the popup.",
  stopped: "The user pressed Stop.",
  bad_args: "Check the arguments of the call.",
  unsupported: "This operation is not available in this build or on this page.",
  internal: "Unexpected failure inside the extension.",
};

export class NimbusError extends Error {
  /**
   * @param {string} code one of CODES
   * @param {string} [message]
   * @param {{hint?:string, retryable?:boolean, detail?:object, cause?:any}} [opts]
   */
  constructor(code, message, opts = {}) {
    super(message || code);
    this.name = "NimbusError";
    this.code = CODES.includes(code) ? code : "internal";
    this.hint = opts.hint !== undefined ? opts.hint : HINTS[this.code];
    this.retryable = opts.retryable !== undefined ? !!opts.retryable : RETRYABLE.has(this.code);
    if (opts.detail !== undefined) this.detail = opts.detail;
    if (opts.cause !== undefined) this.cause = opts.cause;
  }
  toJSON() { return toWire(this); }
}

export function make(code, message, opts) { return new NimbusError(code, message, opts); }

// Fields a caller needs to act on an error (the safety part sets them on the error object): without confirm_id the
// daemon cannot repeat a call the user approved. Primitive values only, so nothing page-sized or cyclic goes out.
export const WIRE_EXTRAS = ["confirm_id", "reason", "summary", "expires_ms", "rule", "matches", "n"];
export function copyExtras(from, to) {
  for (const k of WIRE_EXTRAS) {
    const v = from[k];
    if (to[k] === undefined && (typeof v === "string" || typeof v === "number" || typeof v === "boolean")) to[k] = typeof v === "string" ? v.slice(0, 300) : v;
  }
  return to;
}

/** Wire shape of any thrown value: {code, message, hint, retryable[, detail]}. */
export function toWire(e) {
  if (e && typeof e === "object" && typeof e.code === "string" && CODES.includes(e.code)) {
    const o = { code: e.code, message: String(e.message || e.code) };
    const hint = e.hint !== undefined ? e.hint : HINTS[e.code];
    if (hint) o.hint = String(hint);
    o.retryable = e.retryable !== undefined ? !!e.retryable : RETRYABLE.has(e.code);
    if (e.detail !== undefined) o.detail = e.detail;
    copyExtras(e, o);
    return o;
  }
  return { code: "internal", message: String((e && e.message) || e || "unknown error").slice(0, 500), hint: HINTS.internal, retryable: true };
}

/**
 * Turn the strings chrome.* APIs and page scripts throw into NimbusErrors. Order matters: most specific first.
 * @param {any} e
 * @param {{url?:string, tabId?:number, frameId?:number}} [ctx]
 */
export function fromChrome(e, ctx = {}) {
  if (e instanceof NimbusError) return e;
  if (e && typeof e === "object" && typeof e.code === "string" && CODES.includes(e.code)) return e; // duck-typed (ops/util.js)
  const msg = String((e && e.message) || e || "");
  const m = msg.toLowerCase();
  const noUrl = !ctx.url;
  if (/no tab with id|tab (was )?closed|the tab was closed|invalid tab id|tabs cannot be edited right now/.test(m)) {
    if (/cannot be edited right now/.test(m)) return new NimbusError("internal", "The tab is being dragged; try again in a moment.", { retryable: true });
    return new NimbusError("no_tab", msg, { cause: e });
  }
  if (/frame with id \d+ (was )?removed|no frame with id|frame.*(was|has been) (removed|detached)|frame was removed/.test(m)) return new NimbusError("frame_gone", msg, { cause: e });
  if (/extensions gallery cannot be scripted|chrome web store|cannot access (a )?chrome:|cannot access contents of (the )?(url|page) "?(chrome|edge|brave|about|devtools|view-source|chrome-extension)/.test(m)) {
    return new NimbusError("restricted_page", msg, { cause: e });
  }
  if (/cannot access contents of (the )?(url|page)|missing host permission|extension manifest must request permission|cannot access .* with (the )?(extension|activetab)/.test(m)) {
    return new NimbusError("restricted_page", msg, {
      cause: e, detail: { reason: "no_host_permission" },
      hint: noUrl
        ? "Nimbus has no access to this site. Open the Nimbus popup on this tab and grant access, or click the toolbar icon once."
        : "This page blocks extensions or Nimbus lacks access to it. Grant site access in the popup, or use another page.",
    });
  }
  if (/receiving end does not exist|could not establish connection|message port closed|context invalidated|the message port closed/.test(m)) {
    return new NimbusError("frame_gone", msg, { cause: e, hint: "The page script is not there (page reloading or navigated). Wait for load and read the page again." });
  }
  if (/no window with id|window.*not found/.test(m)) return new NimbusError("no_tab", msg, { cause: e, hint: "That window is gone. List windows and pick another." });
  if (/timed? ?out/.test(m)) return new NimbusError("timeout", msg, { cause: e });
  if (/invalid value for|invalid argument|error in invocation|expected|required property/.test(m) && /scripting|tabs\.|windows\./.test(m)) {
    return new NimbusError("bad_args", msg, { cause: e });
  }
  // v1 page scripts threw "element 3 is gone; read the page again"
  if (/element \d+ is gone|element .* (is )?gone|stale element/.test(m)) return new NimbusError("stale_ref", msg, { cause: e });
  if (/nothing matches|no element/.test(m)) return new NimbusError("stale_ref", msg, { cause: e, retryable: false });
  return new NimbusError("internal", msg.slice(0, 500) || "failed", { cause: e });
}
