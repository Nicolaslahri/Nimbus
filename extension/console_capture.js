// Nimbus Hands: keeps the page's own recent errors in memory so "why did that fail" can read them.
// Runs in the page (MAIN world) at document start. Nothing leaves the page: the extension reads this list on request,
// only when the user asks Nimbus about an error. It records error-level console messages, uncaught errors and
// unhandled promise rejections, truncated, and the last 30 only.
(() => {
  if (window.__nimbusErrors) return;
  const list = [];
  Object.defineProperty(window, "__nimbusErrors", { value: list, enumerable: false, configurable: false });
  const add = (type, message, stack) => {
    list.push({ type, message: String(message).slice(0, 600), stack: String(stack || "").slice(0, 1500), at: Date.now() });
    if (list.length > 30) list.shift();
  };
  const orig = console.error;
  console.error = function (...args) {
    try {
      const err = args.find(a => a instanceof Error);
      add(err ? err.name : "console.error", args.map(a => (a instanceof Error ? a.message : typeof a === "string" ? a : (() => { try { return JSON.stringify(a); } catch (e) { return String(a); } })())).join(" "), err && err.stack);
    } catch (e) { /* never break the page */ }
    return orig.apply(this, args);
  };
  window.addEventListener("error", (e) => {
    add((e.error && e.error.name) || "Error", e.message || "script error", (e.error && e.error.stack) || (e.filename ? `${e.filename}:${e.lineno}:${e.colno}` : ""));
  });
  window.addEventListener("unhandledrejection", (e) => {
    const r = e.reason;
    add((r && r.name) || "UnhandledRejection", (r && r.message) || String(r), r && r.stack);
  });
})();
