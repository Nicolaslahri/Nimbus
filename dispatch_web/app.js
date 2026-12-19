"use strict";
const $ = id => document.getElementById(id);
const KEY = "nimbus-dispatch-token";
let token = localStorage.getItem(KEY) || "";
let polling = new Set();

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.body ? "POST" : (opts.method || "GET"),
    headers: Object.assign({"Content-Type": "application/json"}, token ? {Authorization: "Bearer " + token} : {}),
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = {};
  try { data = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401 && token && !path.startsWith("/api/pair")) { signOut(); throw new Error("Pair this phone again"); }
  if (!r.ok) throw new Error(data.error || ("Error " + r.status));
  return data;
}

function show(paired) { $("pair").hidden = paired; $("main").hidden = !paired; }
function signOut() { token = ""; localStorage.removeItem(KEY); show(false); }
function say(el, text, err) { el.textContent = text || ""; el.classList.toggle("err", !!err); }

// ---- pairing: the link carries the code in the #fragment
(function readFragment() {
  const m = /code=([A-Za-z0-9-]+)/.exec(location.hash);
  if (m) { $("code").value = m[1]; history.replaceState(null, "", location.pathname); }
})();
$("pairForm").addEventListener("submit", async e => {
  e.preventDefault();
  say($("pairMsg"), "Pairing...");
  try {
    const d = await api("/api/pair", {body: {code: $("code").value, name: navigator.userAgent.slice(0, 40)}});
    token = d.token; localStorage.setItem(KEY, token);
    say($("pairMsg"), ""); start();
  } catch (err) { say($("pairMsg"), err.message, true); }
});
$("logout").addEventListener("click", async () => { try { await api("/api/logout", {body: {}}); } catch (e) {} signOut(); });

// ---- sending
$("taskForm").addEventListener("submit", async e => {
  e.preventDefault();
  const text = $("text").value.trim();
  if (!text) return;
  $("send").disabled = true; say($("msg"), "");
  try {
    const t = await api("/api/tasks", {body: {text}});
    $("text").value = ""; render(t, true); follow(t.id, 0);
  } catch (err) { say($("msg"), err.message, true); }
  $("send").disabled = false;
});

// ---- dictation (the phone's own speech recognition, where the browser has it)
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SR) {
  $("mic").hidden = false;
  let rec = null;
  $("mic").addEventListener("click", () => {
    if (rec) { rec.stop(); return; }
    rec = new SR(); rec.interimResults = true; rec.lang = navigator.language || "en-US";
    const base = $("text").value ? $("text").value + " " : "";
    rec.onresult = ev => { let s = ""; for (const r of ev.results) s += r[0].transcript; $("text").value = base + s; };
    rec.onend = () => { rec = null; $("mic").textContent = "Dictate"; };
    rec.onerror = () => { rec = null; $("mic").textContent = "Dictate"; };
    $("mic").textContent = "Stop"; rec.start();
  });
}

// ---- tasks: one card each, filled from the event stream
const state = {};  // id -> {el, events}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

function render(t, top) {
  let s = state[t.id];
  if (!s) {
    s = state[t.id] = {el: el("div", "task"), seen: new Set()};
    s.el.append(el("div", "ask"), el("div", "st"), el("ul", "ev"), el("div", "confirm"), el("div", "ans"));
    const c = el("button", "ghost", "Cancel"); c.className = "ghost"; c.addEventListener("click", () => api("/api/tasks/" + t.id + "/cancel", {body: {}}).catch(() => {}));
    s.cancel = c; s.el.append(c);
    const box = $("tasks"); top || !box.firstChild ? box.prepend(s.el) : box.append(s.el);
  }
  const [ask, st, ev, conf, ans] = s.el.children;
  ask.textContent = t.text;
  st.textContent = ({queued: "waiting for your PC", running: "running", done: "done", failed: "didn't finish", cancelled: "cancelled"})[t.state] || t.state;
  s.el.className = "task " + t.state;
  s.cancel.hidden = !(t.state === "queued" || t.state === "running");
  for (const e of t.events || []) {
    if (s.seen.has(e.i)) continue; s.seen.add(e.i);
    if (e.kind === "card" && e.card) {
      const li = el("li", "card"); li.append(el("b", "", e.card.title || e.card.label || e.card.type || "")); 
      const body = e.card.text || e.card.value || ""; if (body) li.append(document.createTextNode(String(body)));
      ev.append(li);
    } else if (["status", "step", "say", "started", "queued", "confirmed", "declined"].includes(e.kind) && e.text) {
      ev.append(el("li", e.kind === "say" ? "say" : "", e.text));
    }
  }
  conf.replaceChildren(); conf.hidden = !t.confirm;
  if (t.confirm) {
    conf.append(el("div", "", "Nimbus asks: " + t.confirm.summary));
    const row = el("div", "row");
    const yes = el("button", "", "Yes, do it"), no = el("button", "no", "No");
    const send = ok => api("/api/tasks/" + t.id + "/confirm", {body: {id: t.confirm.id, ok}}).catch(() => {});
    yes.addEventListener("click", () => send(true)); no.addEventListener("click", () => send(false));
    row.append(yes, no); conf.append(row);
  }
  const final = t.state === "done" ? t.result : (t.state === "failed" || t.state === "cancelled") ? t.error : "";
  ans.textContent = final || ""; ans.hidden = !final; ans.classList.toggle("err", t.state !== "done");
  if (ev.children.length > 40) ev.removeChild(ev.firstChild);
}

async function follow(id, since) {
  if (polling.has(id)) return; polling.add(id);
  try {
    while (token) {
      const t = await api("/api/tasks/" + id + "?since=" + since + "&wait=20");
      render(t);
      since = t.n;
      if (!["queued", "running"].includes(t.state)) break;
    }
  } catch (err) { await new Promise(r => setTimeout(r, 3000)); polling.delete(id); if (token) follow(id, since); return; }
  polling.delete(id);
}

async function start() {
  if (!token) { show(false); return; }
  show(true);
  try {
    const d = await api("/api/state");
    $("busy").hidden = !d.busy;
    for (const t of d.tasks.slice().reverse()) {
      const full = await api("/api/tasks/" + t.id);
      render(full, true);
      if (t.state === "queued" || t.state === "running") follow(t.id, full.n);
    }
  } catch (err) { if (token) say($("msg"), err.message, true); }
}

if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => {});
start();
