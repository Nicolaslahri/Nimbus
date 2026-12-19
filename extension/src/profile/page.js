// Functions injected into pages with chrome.scripting.executeScript({ func }). Each must be fully self-contained
// (no imports, no outer helpers): Chrome serialises the function source only. They keep their element list in
// globalThis.__nimbus.forms (isolated world, per frame), so a later call can find the same fields again.

// Lists fillable fields (open shadow roots included) of the frame this runs in.
export function pageCollectFields() {
  const ns = (globalThis.__nimbus = globalThis.__nimbus || {});
  const els = [];
  const roots = [document];
  const found = [];
  while (roots.length) {
    const root = roots.shift();
    for (const el of root.querySelectorAll("input, textarea, select, *")) {
      if (el.shadowRoot && el.shadowRoot.mode === "open") roots.push(el.shadowRoot);
      const tag = el.tagName.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") found.push(el);
    }
  }
  const text = (s, n) => String(s || "").replace(/\s+/g, " ").trim().slice(0, n || 80);
  const labelOf = (el) => {
    const doc = el.getRootNode();
    const byId = (id) => (doc.getElementById ? doc.getElementById(id) : document.getElementById(id));
    const aria = el.getAttribute("aria-label");
    if (aria) return text(aria);
    const lb = el.getAttribute("aria-labelledby");
    if (lb) {
      const t = lb.split(/\s+/).map((i) => { const n = byId(i); return n ? n.textContent : ""; }).join(" ");
      if (text(t)) return text(t);
    }
    if (el.labels && el.labels.length) return text([...el.labels].map((l) => l.textContent).join(" "));
    if (el.id) {
      const l = (doc.querySelector ? doc : document).querySelector('label[for="' + String(el.id).replace(/"/g, '\\"') + '"]');
      if (l) return text(l.textContent);
    }
    const wrap = el.closest && el.closest("label");
    if (wrap) return text(wrap.textContent);
    return "";
  };
  const visible = (el) => {
    if (el.type === "hidden" || el.hidden) return false;
    if (typeof el.checkVisibility === "function") return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    const st = getComputedStyle(el);
    return st.display !== "none" && st.visibility !== "hidden";
  };
  const out = [];
  for (const el of found) {
    if (el.disabled || el.readOnly || !visible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const type = tag === "input" ? (el.type || "text").toLowerCase() : tag;
    const label = labelOf(el);
    const sig = [tag, type, el.name || "", el.id || "", label].join("|").slice(0, 160);
    const ref = els.length;
    els.push(el);
    const filled = tag === "select" ? el.selectedIndex > 0 && !!el.value : !!el.value;
    const f = {
      ref, tag, type, name: text(el.name, 60), id: text(el.id, 60), label,
      placeholder: text(el.getAttribute("placeholder"), 60), aria: text(el.getAttribute("aria-label"), 60),
      autocomplete: text(el.getAttribute("autocomplete"), 60), origin: location.origin, required: !!el.required, filled, sig,
    };
    const form = el.form;
    if (form) f.form = text(form.getAttribute("aria-label") || form.getAttribute("name") || form.id || form.action, 80);
    if (tag === "select") f.options = [...el.options].slice(0, 40).map((o) => text(o.label || o.textContent, 40));
    out.push(f);
  }
  ns.forms = { els };
  return out;
}

// Shows a confirmation card in the page and resolves { ok } when the user clicks. Closed shadow root, and only
// trusted (real) clicks count, so page script cannot answer for the user.
export function pageConfirmFill(items, host, timeoutMs) {
  return new Promise((resolve) => {
    const prev = document.getElementById("__nimbus_confirm_host");
    if (prev) prev.remove();
    const hostEl = document.createElement("div");
    hostEl.id = "__nimbus_confirm_host";
    for (const d of "all:initial;position:fixed;inset:0;z-index:2147483647;display:block;visibility:visible;opacity:1;transform:none;filter:none;clip-path:none".split(";")) {
      const i = d.indexOf(":"); hostEl.style.setProperty(d.slice(0, i), d.slice(i + 1), "important");   // inline !important: page CSS cannot hide the card
    }
    const root = hostEl.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = [
      ".scrim{position:fixed;inset:0;background:rgba(10,11,22,.55);display:flex;align-items:center;justify-content:center;font:14px/1.45 'Google Sans Flex','Segoe UI',system-ui,sans-serif}",
      ".card{box-sizing:border-box;width:min(440px,92vw);max-height:80vh;overflow:auto;background:#1b1d30;color:#eef0ff;border:1px solid rgba(255,255,255,.14);border-radius:22px;padding:20px 22px;box-shadow:0 18px 60px rgba(0,0,0,.5)}",
      "h1{all:unset;display:block;font-size:16px;font-weight:600;margin-bottom:4px}",
      "p{margin:0 0 12px;color:#aab0d8;font-size:13px}",
      ".row{display:flex;justify-content:space-between;gap:16px;padding:7px 0;border-top:1px solid rgba(255,255,255,.08)}",
      ".k{color:#aab0d8;flex:0 0 40%}.v{text-align:right;word-break:break-word}",
      ".btns{display:flex;gap:10px;justify-content:flex-end;margin-top:16px}",
      "button{all:unset;cursor:pointer;padding:9px 18px;border-radius:10px;border:1px solid rgba(255,255,255,.14);color:#eef0ff}",
      "button.go{background:linear-gradient(90deg,#83e4fa,#bdaaff);color:#10111f;font-weight:600;border-radius:999px;border:0}",
      "button:focus-visible{outline:2px solid #83e4fa;outline-offset:2px}",
    ].join("");
    const scrim = document.createElement("div"); scrim.className = "scrim";
    const card = document.createElement("div"); card.className = "card"; card.setAttribute("role", "dialog");
    const h = document.createElement("h1"); h.textContent = "Fill these fields?";
    const p = document.createElement("p"); p.textContent = "Nimbus wants to type your saved details into " + host + ". It will not submit the form.";
    card.append(h, p);
    for (const it of items) {
      const row = document.createElement("div"); row.className = "row";
      const k = document.createElement("span"); k.className = "k"; k.textContent = it.label;
      const v = document.createElement("span"); v.className = "v"; v.textContent = it.value;
      row.append(k, v); card.append(row);
    }
    const btns = document.createElement("div"); btns.className = "btns";
    const no = document.createElement("button"); no.textContent = "Cancel";
    const yes = document.createElement("button"); yes.className = "go"; yes.textContent = "Fill";
    btns.append(no, yes); card.append(btns); scrim.append(card); root.append(style, scrim);
    let done = false;
    const finish = (ok) => { if (done) return; done = true; clearTimeout(t); document.removeEventListener("__nimbus_confirm_cancel", cancel); hostEl.remove(); resolve({ ok }); };
    const cancel = () => finish(false);
    const t = setTimeout(() => finish(false), timeoutMs || 120000);
    document.addEventListener("__nimbus_confirm_cancel", cancel);
    yes.addEventListener("click", (e) => { if (e.isTrusted) finish(true); });
    no.addEventListener("click", (e) => { if (e.isTrusted) finish(false); });
    document.documentElement.append(hostEl);   // no focus() on Fill: a trusted Enter key sent to the tab must not be able to press it
  });
}

export function pageCancelConfirm() {
  document.dispatchEvent(new CustomEvent("__nimbus_confirm_cancel"));
  return true;
}

// Types values into the fields found by pageCollectFields. Never submits. Re-checks every field first.
export function pageApplyFill(items) {
  const ns = globalThis.__nimbus && globalThis.__nimbus.forms;
  const results = [];
  const BAD = /^(password|hidden|file|submit|button|reset|image|checkbox|radio)$/;
  for (const it of items) {
    const el = ns && ns.els[it.ref];
    if (!el || !el.isConnected) { results.push({ ref: it.ref, ok: false, reason: "field is gone" }); continue; }
    const tag = el.tagName.toLowerCase();
    const type = tag === "input" ? (el.type || "text").toLowerCase() : tag;
    const sig = [tag, type, el.name || "", el.id || ""].join("|");
    if (!String(it.sig || "").startsWith(sig + "|")) { results.push({ ref: it.ref, ok: false, reason: "field changed" }); continue; }
    if (BAD.test(type) || /^(cc-|current-password|new-password|one-time-code)/.test(el.getAttribute("autocomplete") || "")) {
      results.push({ ref: it.ref, ok: false, reason: "not allowed" }); continue;
    }
    if (el.disabled || el.readOnly) { results.push({ ref: it.ref, ok: false, reason: "field is locked" }); continue; }
    try {
      if (tag === "select") {
        const want = String(it.value).toLowerCase();
        const opt = [...el.options].find((o) => o.value.toLowerCase() === want || (o.label || o.textContent || "").trim().toLowerCase() === want)
          || [...el.options].find((o) => (o.label || o.textContent || "").trim().toLowerCase().includes(want) && o.value);
        if (!opt) { results.push({ ref: it.ref, ok: false, reason: "no matching option" }); continue; }
        el.value = opt.value;
      } else {
        const proto = tag === "textarea" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, "value").set.call(el, String(it.value));
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      results.push({ ref: it.ref, ok: true });
    } catch (e) {
      results.push({ ref: it.ref, ok: false, reason: String((e && e.message) || e) });
    }
  }
  return results;
}
