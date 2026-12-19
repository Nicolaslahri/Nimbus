// Runs in the PAGE's own world (injected by ops/act.js with world: "MAIN" only when wait_for asks for network_idle).
// Counts requests in flight and tells the isolated content script through a document event. Reads and sends nothing else.
(function () {
  "use strict";
  if (window.__nimbusNetHook) return;
  window.__nimbusNetHook = true;
  let inflight = 0, last = performance.now();
  const emit = () => { try { document.dispatchEvent(new CustomEvent("__nimbus_net", { detail: JSON.stringify({ inflight, last }) })); } catch (e) { /* ignore */ } };
  const begin = () => { inflight++; last = performance.now(); emit(); };
  const end = () => { inflight = Math.max(0, inflight - 1); last = performance.now(); emit(); };
  const f = window.fetch;
  if (typeof f === "function") window.fetch = function () { begin(); const p = f.apply(this, arguments); p.then(end, end); return p; };
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function () { begin(); let done = false; const fin = () => { if (!done) { done = true; end(); } }; this.addEventListener("loadend", fin); return send.apply(this, arguments); };
  emit();
})();
