// Nimbus phone: hash router with a "layer" stack for sheets, so the Android
// back button closes the top sheet before it leaves the tab.
//   #/home  #/talk  #/settings/devices?x=1   ->  {tab, sub, query}
import { Emitter } from "./ws.js";

export function parseHash(hash, fallback = "home") {
  const raw = String(hash || "").replace(/^#\/?/, "");
  const [path, qs = ""] = raw.split("?");
  const parts = path.split("/").filter(Boolean).map((p) => { try { return decodeURIComponent(p); } catch { return p; } });
  const query = {};
  for (const [k, v] of new URLSearchParams(qs)) query[k] = v;
  return { tab: parts[0] || fallback, sub: parts.slice(1).join("/"), query, raw };
}

export function buildHash(tab, sub = "", query = {}) {
  const qs = new URLSearchParams(query).toString();
  return "#/" + [tab, ...(sub ? sub.split("/") : [])].map(encodeURIComponent).join("/") + (qs ? "?" + qs : "");
}

export class Router extends Emitter {
  constructor({ win = globalThis.window, known = () => true, fallback = "home" } = {}) {
    super();
    this.win = win;
    this.known = known;
    this.fallback = fallback;
    this.layers = [];
    this._silent = 0;
    this.current = null;
    this._hc = () => this._route();
    this._pop = (e) => this._popstate(e);
  }

  start() {
    this.win.addEventListener("hashchange", this._hc);
    this.win.addEventListener("popstate", this._pop);
    this._route(true);
  }

  stop() {
    this.win.removeEventListener("hashchange", this._hc);
    this.win.removeEventListener("popstate", this._pop);
  }

  _route(initial = false) {
    let r = parseHash(this.win.location.hash, this.fallback);
    if (!this.known(r.tab)) {
      r = { tab: this.fallback, sub: "", query: {}, raw: "" };
      this.win.history.replaceState(this.win.history.state, "", buildHash(this.fallback)); // keep the address bar honest
    }
    const same = this.current && this.current.tab === r.tab && this.current.sub === r.sub && JSON.stringify(this.current.query) === JSON.stringify(r.query);
    if (same && !initial) return;
    this.closeAllLayers();
    const prev = this.current;
    this.current = r;
    this.emit("route", { ...r, prev });
  }

  go(tab, sub = "", query = {}, { replace = false } = {}) {
    const h = buildHash(tab, sub, query);
    if (replace) this.win.history.replaceState(this.win.history.state, "", h);
    if (replace || this.win.location.hash === h) this._route();
    else this.win.location.hash = h; // hashchange does the rest
  }

  back() { this.win.history.back(); }

  // ---- layers (sheets, dialogs) ----
  pushLayer(key) {
    this.layers.push(key);
    this.win.history.pushState({ nimbusDepth: this.layers.length }, "");
  }

  closeLayer(key) {
    const i = this.layers.lastIndexOf(key);
    if (i < 0) return;
    if (i === this.layers.length - 1) {
      this.layers.pop();
      this._silent++;
      this.win.history.back();
    } else {
      this.layers.splice(i, 1);
    }
  }

  // remove a layer without touching history (used when one sheet replaces another)
  dropLayer(key) {
    const i = this.layers.lastIndexOf(key);
    if (i >= 0) this.layers.splice(i, 1);
  }

  closeAllLayers() {
    while (this.layers.length) this.emit("layer-pop", this.layers.pop());
  }

  _popstate(e) {
    if (this._silent) { this._silent--; return; }
    const depth = (e && e.state && e.state.nimbusDepth) || 0;
    while (this.layers.length > depth) this.emit("layer-pop", this.layers.pop());
  }
}
