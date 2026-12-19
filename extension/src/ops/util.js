// Shared helpers for the tabs, downloads and forms ops (owned by the tabs-downloads-forms part).

// Builds an error carrying the protocol v2 fields (code, hint, retryable). Uses the core NimbusError class when the
// registry api provides it, so the router formats it; otherwise a plain Error with the same fields.
export function makeError(api, code, message, hint, retryable) {
  const Cls = api && api.errors && api.errors.NimbusError;
  let e;
  try { e = Cls ? new Cls(code, message, { hint, retryable: !!retryable }) : new Error(message); } catch (_) { e = new Error(message); }
  if (!(e instanceof Error)) e = new Error(message);
  e.code = code; e.hint = hint; e.retryable = !!retryable;
  if (e.message !== message && !e.message) e.message = message;
  return e;
}

export function isInt(n) { return Number.isInteger(n) && n >= 0; }

// Reads an arg by name from v2 `args` or the flat v1 request (the router may pass either).
export function arg(args, name, dflt) {
  return args && args[name] !== undefined ? args[name] : dflt;
}

export function clip(s, n) {
  s = String(s == null ? "" : s);
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

export function withTimeout(promise, ms, onTimeout) {
  let t;
  return Promise.race([
    promise.finally(() => clearTimeout(t)),
    new Promise((resolve) => { t = setTimeout(() => resolve(onTimeout()), ms); }),
  ]);
}

export function hostOf(url) {
  try { return new URL(url).hostname; } catch (_) { return ""; }
}

// URLs the service worker can not script or capture.
export function isRestrictedUrl(url) {
  if (!url) return true;
  return /^(chrome|chrome-extension|chrome-untrusted|devtools|edge|brave|about|view-source|chrome-search):/i.test(url) ||
    /^https?:\/\/(chromewebstore\.google\.com|chrome\.google\.com\/webstore|microsoftedge\.microsoft\.com\/addons)/i.test(url);
}
