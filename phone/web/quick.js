// Nimbus phone: quick actions.
//
// A grid of one-tap tasks. Each tile is a label, an icon, one of the six desktop pastel hues and a prompt; tapping
// it runs the prompt on the PC as a normal task (same queue and same confirmations as typing). The list is the
// user's: "Edit" opens an editor sheet (name, what to do, icon, colour, order, delete). Saved on the PC.
//
// Loaded by app.js (MODULE_LIST). It registers:
//   tab    "quick"        the grid (the manifest shortcut "./#/quick" and "./#/quick?run=<id>" open it)
//   sheet  "quick-edit"   the editor, props {id?}
// and exports mountGrid(el, Nimbus, opts) so the home tab can show the same grid in a compact form.
//
// Server: GET/PUT /api/quick, POST /api/quick/reset, POST /api/quick/<id>/run  (phone/quick_actions.py).
// Every call is signed with the device key (crypto.js signedFetch). Text from the PC is only ever put in text nodes.

import * as C from "./crypto.js";

export const MAX_ACTIONS = 12;
export const LIMITS = { label: 24, prompt: 500 };
export const HUES = ["#ffd293", "#89e5ff", "#c9b5ff", "#8fefcd", "#ffb4ca", "#a2bdff"];
export const ICON_NAMES = ["weather", "timer", "bell", "screenshot", "audio", "cpu", "notes", "language", "note", "eye",
  "download", "list", "info", "bolt", "mic", "link", "image", "folder", "play", "mail"];
export const DEFAULTS = [
  { id: "weather", label: "Weather", icon: "weather", hue: HUES[0], prompt: "What's the weather today?" },
  { id: "timer", label: "Focus timer", icon: "timer", hue: HUES[1], prompt: "Set a 25 minute timer" },
  { id: "reminder", label: "Reminder", icon: "bell", hue: HUES[2], prompt: "Remind me in 30 minutes to stretch" },
  { id: "screenshot", label: "Screenshot", icon: "screenshot", hue: HUES[3], prompt: "Take a screenshot" },
  { id: "playing", label: "Now playing", icon: "audio", hue: HUES[4], prompt: "What's playing?" },
  { id: "system", label: "System stats", icon: "cpu", hue: HUES[5], prompt: "System stats" },
];

// Stroke icons in the shell's own format (segments split on " M"). The shell already has bolt, bell, link, mic,
// download, info, add, check, close, back, trash; these are the rest.
export const EXTRA_ICONS = {
  weather: "M9 20h8.5a3.5 3.5 0 0 0 .4-7A5 5 0 0 0 8.5 14 3 3 0 0 0 9 20z M4.5 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0 M7 2v1 M2 7h1 M3.5 3.5l.7.7 M10.5 3.5l-.7.7",
  timer: "M12 7v5l3 2 M12 21a8 8 0 1 0 0-16 8 8 0 0 0 0 16z M9.5 2h5",
  screenshot: "M3 5h18v11H3z M8 20h8 M12 16v4",
  audio: "M4 10v4 M8 6v12 M12 3v18 M16 8v8 M20 11v2",
  cpu: "M7 5h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M10 10h4v4h-4z M9 2v3 M15 2v3 M9 19v3 M15 19v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3",
  notes: "M7 3h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z M8.5 8h7 M8.5 12h7 M8.5 16h4",
  language: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M3 12h18 M12 3c2.5 2.5 3.5 5.5 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-5.5-3.5-9s1-6.5 3.5-9z",
  note: "M6 3h12a2 2 0 0 1 2 2v9l-6 6H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z M14 20v-4a2 2 0 0 1 2-2h4",
  eye: "M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z M12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
  list: "M9 6h11 M9 12h11 M9 18h11 M4 6l1 1 2-2 M4 12l1 1 2-2 M4 18l1 1 2-2",
  image: "M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z M9 11a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z M20 16l-5-5-9 9",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  play: "M8 5l11 7-11 7z",
  mail: "M5 5h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M3.5 7.5l8.5 6 8.5-6",
  reply: "M9 14L4 9l5-5 M4 9h9a7 7 0 0 1 7 7v2",
  text: "M5 7V5h14v2 M12 5v14 M9 19h6",
  open: "M14 4h6v6 M20 4l-9 9 M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z M14 3v5h5",
  edit: "M4 20h4L19 9l-4-4L4 16z M13 7l4 4",
  left: "M15 6l-6 6 6 6",
  right: "M9 6l6 6-6 6",
  paste: "M9 4h6v3H9z M15 5h2a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2",
};

const CACHE_KEY = "nimbus.quick.v1";
const CSS_ID = "nimbus-quick-css";

// ------------------------------------------------------------ pure helpers (unit tested in node) ---
export function moveItem(list, index, delta) {
  const j = index + delta;
  if (index < 0 || index >= list.length || j < 0 || j >= list.length) return list.slice();
  const out = list.slice();
  const [it] = out.splice(index, 1);
  out.splice(j, 0, it);
  return out;
}

export function validateDraft(d) {
  const label = String(d.label || "").trim();
  const prompt = String(d.prompt || "").trim();
  if (!label) return "Give it a name.";
  if (label.length > LIMITS.label) return "The name can be up to " + LIMITS.label + " characters.";
  if (!prompt) return "Say what Nimbus should do.";
  if (prompt.length > LIMITS.prompt) return "That is a bit long. Up to " + LIMITS.prompt + " characters.";
  return "";
}

export function applyDraft(list, draft) {
  const item = { label: draft.label.trim(), prompt: draft.prompt.trim(), icon: draft.icon, hue: draft.hue };
  if (draft.id) return list.map((a) => (a.id === draft.id ? { ...a, ...item } : a));
  if (list.length >= MAX_ACTIONS) return list.slice();
  return list.concat([item]);   // no id yet: the PC makes one
}

export function removeItem(list, id) { return list.filter((a) => a.id !== id); }

export function nextHue(list) { return HUES[list.length % HUES.length]; }

export function pickLabelFit(label) { return label.length > 14 ? "long" : ""; }

// ------------------------------------------------------------ signed requests ---
// opts: {json} or {blob, contentType}. Returns {status, data}; status 0 means the PC could not be reached.
export async function apiRequest(Nimbus, method, path, opts = {}) {
  const idn = Nimbus.identity;
  if (!idn) return { status: 0, data: null, error: "not_paired" };
  const init = { method, headers: {} };
  if (opts.json !== undefined) { init.body = JSON.stringify(opts.json); init.headers["Content-Type"] = "application/json"; }
  if (opts.blob) { init.body = opts.blob; init.headers["Content-Type"] = opts.contentType || "application/octet-stream"; }
  try {
    const res = await C.signedFetch(idn, path, init, undefined, idn.origin || "");
    let data = null;
    try { data = await res.json(); } catch { /* not json */ }
    return { status: res.status, data };
  } catch (e) {
    return { status: 0, data: null, error: "unreachable" };
  }
}

export function errorText(r) {
  if (r.status === 0) return "PC not reachable. Try again when it is back.";
  if (r.data && r.data.error) return String(r.data.error);
  if (r.status === 429) return "Slow down a little, then try again.";
  return "Something went wrong. Try again.";
}

// ------------------------------------------------------------ setup ---
export function installIcons(Nimbus) {
  const target = Nimbus.ui && Nimbus.ui.ICONS;
  if (!target) return;
  for (const [k, v] of Object.entries(EXTRA_ICONS)) if (!(k in target)) target[k] = v;
}

export function ensureStyles(doc = document) {
  if (doc.getElementById(CSS_ID)) return;
  const l = doc.createElement("link");
  l.id = CSS_ID; l.rel = "stylesheet"; l.href = new URL("./quick.css", import.meta.url).href;
  doc.head.append(l);
}

function readCache() {
  try {
    const d = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
    return Array.isArray(d) && d.length <= MAX_ACTIONS ? d.filter((a) => a && typeof a.id === "string" && typeof a.label === "string") : null;
  } catch { return null; }
}
function writeCache(list) { try { localStorage.setItem(CACHE_KEY, JSON.stringify(list)); } catch { /* private mode */ } }

// One shared list for the tab, the editor and anything embedding the grid.
export function createStore(Nimbus) {
  const listeners = new Set();
  const s = {
    actions: readCache() || DEFAULTS.map((a) => ({ ...a })),
    loaded: false, offline: false, max: MAX_ACTIONS,
    on(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    emit() { for (const fn of listeners) { try { fn(s); } catch (e) { console.error("quick", e); } } },
    async load() {
      const r = await apiRequest(Nimbus, "GET", "/api/quick");
      if (r.status === 200 && r.data && Array.isArray(r.data.actions)) {
        s.actions = r.data.actions; s.max = r.data.max || MAX_ACTIONS; s.offline = false; writeCache(s.actions);
      } else { s.offline = r.status === 0; }
      s.loaded = true; s.emit();
      return s;
    },
    async save(list) {
      const r = await apiRequest(Nimbus, "PUT", "/api/quick", { json: { actions: list } });
      if (r.status === 200 && r.data && r.data.actions) { s.actions = r.data.actions; writeCache(s.actions); s.emit(); return { ok: true }; }
      return { ok: false, error: errorText(r) };
    },
    async reset() {
      const r = await apiRequest(Nimbus, "POST", "/api/quick/reset");
      if (r.status === 200 && r.data && r.data.actions) { s.actions = r.data.actions; writeCache(s.actions); s.emit(); return { ok: true }; }
      return { ok: false, error: errorText(r) };
    },
    async run(id) {
      const r = await apiRequest(Nimbus, "POST", "/api/quick/" + encodeURIComponent(id) + "/run");
      return r.status === 200 ? { ok: true } : { ok: false, error: errorText(r) };
    },
  };
  return s;
}

// ------------------------------------------------------------ the grid ---
export function mountGrid(el, Nimbus, opts = {}) {
  const { h, icon } = Nimbus.ui;
  const store = opts.store || (Nimbus.quickStore ||= createStore(Nimbus));
  const compact = !!opts.compact;
  let editing = false;
  const grid = h("div", { class: "qa-grid" + (compact ? " compact" : ""), role: "list" });
  const editBtn = h("button", { class: "btn selected violet", onclick: () => { editing = !editing; paint(); } });
  const note = h("div", { class: "fine qa-note", hidden: true });
  const foot = h("div", { class: "qa-foot", hidden: true });

  async function runTile(a, tile) {
    if (tile.classList.contains("sending")) return;
    tile.classList.add("sending");
    const r = await store.run(a.id);
    tile.classList.remove("sending");
    if (r.ok) {
      tile.classList.add("sent");
      setTimeout(() => tile.classList.remove("sent"), 900);
      Nimbus.toast("Sent to your PC");
    } else {
      Nimbus.toast(r.error, "bad");
    }
  }

  function tile(a, i) {
    const t = h("button", { class: "qa-tile", role: "listitem", "aria-label": editing ? "Edit " + a.label : a.label,
      onclick: () => (editing ? Nimbus.openSheet("quick-edit", { id: a.id }) : runTile(a, t)) },
      icon(a.icon && a.icon in Nimbus.ui.ICONS ? a.icon : "bolt", "s24"),
      h("span", { class: "qa-label", text: a.label }),
      editing ? h("span", { class: "qa-pen" }, icon("edit", "s16")) : null);
    t.style.setProperty("--accent", HUES.includes(a.hue) ? a.hue : HUES[0]);
    t.style.setProperty("--i", String(i));
    return t;
  }

  function paint() {
    const list = store.actions;
    editBtn.replaceChildren(editing ? icon("check") : icon("edit"), editing ? "Done" : "Edit");
    editBtn.setAttribute("aria-pressed", String(editing));
    const tiles = list.map(tile);
    if (editing && list.length < store.max) {
      const add = h("button", { class: "qa-tile add", role: "listitem", "aria-label": "Add a quick action", onclick: () => Nimbus.openSheet("quick-edit", {}) },
        icon("add", "s24"), h("span", { class: "qa-label", text: "Add" }));
      add.style.setProperty("--i", String(list.length));
      tiles.push(add);
    }
    grid.replaceChildren(...tiles);
    if (!list.length && !editing) grid.replaceChildren(h("div", { class: "empty qa-empty", text: "No quick actions yet. Tap Edit to add one." }));
    note.hidden = !(store.offline && store.loaded);
    note.textContent = "PC not reachable. Showing the last list.";
    foot.hidden = !editing;
    foot.replaceChildren(
      h("div", { class: "fine", text: "Up to " + store.max + " actions. Each one runs as a normal task, so Nimbus still asks before anything risky." }),
      h("button", { class: "btn selected danger", onclick: async () => {
        const r = await store.reset();
        Nimbus.toast(r.ok ? "Back to the default list" : r.error, r.ok ? "" : "bad");
      } }, icon("refresh"), "Reset to defaults"));
  }

  if (!compact) {
    el.append(h("div", { class: "row between qa-head" },
      h("div", {}, h("h2", { class: "title", text: "Quick actions" }), h("div", { class: "cap", text: "One tap, runs on your PC" })),
      editBtn));
  } else {
    el.append(h("div", { class: "row between qa-head" }, h("div", { class: "heading" }, icon("bolt"), "Quick actions"), editBtn));
  }
  el.append(grid, note, foot);
  const off = store.on(paint);
  paint();
  store.load();
  return { refresh: () => store.load(), close() { off(); }, setEditing(v) { editing = !!v; paint(); } };
}

// ------------------------------------------------------------ the editor ---
function mountEditor(el, props, Nimbus) {
  const { h, icon } = Nimbus.ui;
  const store = Nimbus.quickStore ||= createStore(Nimbus);
  const existing = props && props.id ? store.actions.find((a) => a.id === props.id) : null;
  const draft = existing ? { ...existing } : { id: "", label: "", prompt: "", icon: "bolt", hue: nextHue(store.actions) };

  const name = h("input", { class: "input", type: "text", maxlength: String(LIMITS.label), autocomplete: "off", placeholder: "Weather", "aria-label": "Name", value: draft.label });
  name.value = draft.label;
  const prompt = h("textarea", { class: "input", rows: "3", maxlength: String(LIMITS.prompt), placeholder: "What's the weather today?", "aria-label": "What should Nimbus do?" });
  prompt.value = draft.prompt;
  const count = h("span", { class: "fine num", hidden: true });
  const err = h("div", { class: "qa-err", role: "alert", hidden: true });
  const icons = h("div", { class: "qa-icons", role: "radiogroup", "aria-label": "Icon" });
  const hues = h("div", { class: "qa-hues", role: "radiogroup", "aria-label": "Colour" });
  const save = h("button", { class: "btn primary", onclick: () => doSave() }, "Save");

  function paintPickers() {
    icons.replaceChildren(...ICON_NAMES.map((n) => {
      const b = h("button", { class: "qa-pick" + (draft.icon === n ? " on" : ""), role: "radio", "aria-checked": String(draft.icon === n), "aria-label": n,
        onclick: () => { draft.icon = n; paintPickers(); } }, icon(n in Nimbus.ui.ICONS ? n : "bolt", "s24"));
      b.style.setProperty("--accent", draft.hue);
      return b;
    }));
    hues.replaceChildren(...HUES.map((c) => {
      const b = h("button", { class: "qa-hue" + (draft.hue === c ? " on" : ""), role: "radio", "aria-checked": String(draft.hue === c), "aria-label": "Colour " + (HUES.indexOf(c) + 1),
        onclick: () => { draft.hue = c; paintPickers(); } }, h("span", {}));
      b.style.setProperty("--accent", c);
      return b;
    }));
  }
  function fail(m) { err.hidden = !m; err.textContent = m || ""; }
  prompt.addEventListener("input", () => { count.hidden = prompt.value.length < LIMITS.prompt - 100; count.textContent = prompt.value.length + " / " + LIMITS.prompt; fail(""); });
  name.addEventListener("input", () => fail(""));

  async function doSave() {
    draft.label = name.value; draft.prompt = prompt.value;
    const bad = validateDraft(draft);
    if (bad) { fail(bad); return; }
    save.disabled = true;
    const r = await store.save(applyDraft(store.actions, draft));
    save.disabled = false;
    if (!r.ok) { fail(r.error); return; }
    Nimbus.toast("Saved");
    Nimbus.closeSheet("quick-edit");
  }
  async function move(delta) {
    const i = store.actions.findIndex((a) => a.id === draft.id);
    const r = await store.save(moveItem(store.actions, i, delta));
    if (!r.ok) fail(r.error);
  }

  paintPickers();
  const rows = [
    h("label", { class: "qa-field" }, h("span", { class: "cap", text: "Name" }), name),
    h("label", { class: "qa-field" }, h("span", { class: "row between" }, h("span", { class: "cap", text: "What should Nimbus do?" }), count), prompt),
    h("div", { class: "qa-field" }, h("span", { class: "cap", text: "Icon" }), icons),
    h("div", { class: "qa-field" }, h("span", { class: "cap", text: "Colour" }), hues),
    err,
  ];
  if (existing) {
    const i = store.actions.findIndex((a) => a.id === existing.id);
    rows.push(h("div", { class: "row qa-order" },
      h("span", { class: "cap grow", text: "Position " + (i + 1) + " of " + store.actions.length }),
      h("button", { class: "btn selected", "aria-label": "Move earlier", disabled: i <= 0, onclick: () => move(-1) }, icon("left"), "Earlier"),
      h("button", { class: "btn selected", "aria-label": "Move later", disabled: i >= store.actions.length - 1, onclick: () => move(1) }, "Later", icon("right"))));
  }
  const del = existing ? h("button", { class: "btn selected danger", onclick: async () => {
    if (del.dataset.sure !== "1") { del.dataset.sure = "1"; del.replaceChildren(icon("trash"), "Delete it?"); return; }
    const r = await store.save(removeItem(store.actions, existing.id));
    if (r.ok) { Nimbus.toast("Removed"); Nimbus.closeSheet("quick-edit"); } else fail(r.error);
  } }, icon("trash"), "Delete") : null;
  rows.push(h("div", { class: "row between qa-actions" }, del || h("span", {}), save));
  el.append(...rows);
  setTimeout(() => { if (!existing) name.focus(); }, 320);
  return {};
}

// ------------------------------------------------------------ registration ---
export default function register(Nimbus) {
  installIcons(Nimbus);
  ensureStyles();
  const store = Nimbus.quickStore ||= createStore(Nimbus);
  Nimbus.registerTab({
    id: "quick", label: "Quick", icon: "bolt", order: 40,
    mount(el) {
      const g = mountGrid(el, Nimbus, { store });
      if (typeof Nimbus.shareEntry === "function") el.append(Nimbus.shareEntry());
      return { show() { g.refresh(); }, hide() { g.setEditing(false); } };
    },
  });
  Nimbus.registerSheet({ id: "quick-edit", title: (p) => (p && p.id ? "Edit quick action" : "New quick action"), mount: mountEditor });

  // "./#/quick?run=<id>": the home-screen shortcut. Run it once and clear the address so a refresh does not repeat it.
  Nimbus.on("route", async (r) => {
    const id = r && r.tab === "quick" && r.query && r.query.run;
    if (!id) return;
    try { Nimbus.router.go("quick", "", {}, { replace: true }); } catch { /* router not ready */ }
    const known = store.actions.find((a) => a.id === id);
    const res = await store.run(id);
    Nimbus.toast(res.ok ? "Sent: " + (known ? known.label : "quick action") : res.error, res.ok ? "" : "bad");
  });
}
