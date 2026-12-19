// Nimbus snapshot, part 1 of 3: accessibility helpers (role, accessible name, description, states, visibility).
// Classic content script (no imports). Injected by ops/state.js together with extract.js and snapshot.js, in that
// order, into every frame. Everything hangs off globalThis.__nimbus.a11y. Reads the page, never changes it.
(() => {
  const NS = (globalThis.__nimbus = globalThis.__nimbus || {});
  if (NS.a11y && NS.a11y.v === 2) return;

  // ---- text hygiene: page text is data, so strip what hides or reorders it
  const INVISIBLE = /[​-‏‪-‮⁠-⁤⁦-⁩﻿­؜]/g;
  const clean = (s) => String(s == null ? "" : s).replace(INVISIBLE, "").replace(/\s+/g, " ").trim();
  const cut = (s, n) => (s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s);

  // ---- per-run style cache (cleared by the snapshot engine before each read)
  let styleCache = new WeakMap();
  const resetCache = () => { styleCache = new WeakMap(); };
  function style(el) {
    let s = styleCache.get(el);
    if (!s) { s = getComputedStyle(el); styleCache.set(el, s); }
    return s;
  }

  const lower = (el) => (el.localName || el.tagName || "").toLowerCase();
  const attr = (el, n) => (el.getAttribute ? el.getAttribute(n) : null);
  const truthy = (v) => v === "true" || v === "";

  // composed parent: crosses shadow boundaries
  const up = (n) => n.parentNode ? (n.parentNode.nodeType === 11 && n.parentNode.host ? n.parentNode.host : n.parentNode) : null;

  // ---- hidden for naming: not rendered, aria-hidden, [hidden]
  function hiddenForName(el) {
    if (el.nodeType !== 1) return false;
    if (el.hidden || attr(el, "aria-hidden") === "true") return true;
    const t = lower(el);
    if (t === "script" || t === "style" || t === "template" || t === "noscript") return true;
    try { const s = style(el); if (s.display === "none" || s.visibility === "hidden" || s.visibility === "collapse") return true; } catch (e) { /* detached */ }
    return false;
  }

  // ---- roles
  const INPUT_ROLE = {
    button: "button", submit: "button", reset: "button", image: "button", checkbox: "checkbox", radio: "radio", range: "slider",
    number: "spinbutton", search: "searchbox", email: "textbox", tel: "textbox", url: "textbox", text: "textbox", password: "textbox",
    date: "textbox", "datetime-local": "textbox", month: "textbox", time: "textbox", week: "textbox", color: "button", file: "button",
  };
  const TAG_ROLE = {
    a: "", area: "", button: "button", nav: "navigation", main: "main", aside: "complementary", dialog: "dialog", form: "form",
    h1: "heading", h2: "heading", h3: "heading", h4: "heading", h5: "heading", h6: "heading", img: "img", ul: "list", ol: "list",
    menu: "list", li: "listitem", table: "table", tr: "row", td: "cell", th: "columnheader", thead: "rowgroup", tbody: "rowgroup",
    tfoot: "rowgroup", textarea: "textbox", progress: "progressbar", meter: "meter", output: "status", option: "option",
    optgroup: "group", fieldset: "group", details: "group", summary: "button", hr: "separator", article: "article",
    figure: "figure", p: "paragraph", blockquote: "blockquote", code: "code", pre: "generic", video: "video", audio: "audio",
    canvas: "canvas", iframe: "iframe", label: "label", legend: "legend", caption: "caption", svg: "img", math: "math", dl: "list",
    dt: "term", dd: "definition", section: "", header: "", footer: "", select: "", input: "", body: "document",
  };
  const NAME_FROM_CONTENT = new Set(["button", "link", "cell", "checkbox", "columnheader", "gridcell", "heading", "menuitem",
    "menuitemcheckbox", "menuitemradio", "option", "radio", "row", "rowheader", "switch", "tab", "tooltip", "treeitem",
    "listitem", "term", "generic", "paragraph", "label", "legend", "caption"]);

  function explicitRole(el) {
    const r = clean(attr(el, "role")).toLowerCase().split(" ")[0];
    return r && r !== "presentation" && r !== "none" ? r : "";
  }
  function inSectioning(el) {
    for (let p = up(el); p; p = up(p)) {
      const t = p.nodeType === 1 ? lower(p) : "";
      if (t === "article" || t === "aside" || t === "main" || t === "nav" || t === "section") return true;
    }
    return false;
  }
  function roleOf(el) {
    const ex = explicitRole(el);
    if (ex) return ex;
    const t = lower(el);
    if (t === "input") {
      const ty = (el.type || attr(el, "type") || "text").toLowerCase();
      if (attr(el, "list") && !/^(button|submit|reset|image|checkbox|radio|range|color|file)$/.test(ty)) return "combobox";
      return INPUT_ROLE[ty] || "textbox";
    }
    if (t === "select") return el.multiple || el.size > 1 ? "listbox" : "combobox";
    if (t === "a" || t === "area") return attr(el, "href") !== null ? "link" : "generic";
    if (t === "img") return attr(el, "alt") === "" && !attr(el, "aria-label") ? "presentation" : "img";
    if (t === "th") { const sc = attr(el, "scope"); return sc === "row" || sc === "rowgroup" ? "rowheader" : "columnheader"; }
    if (t === "td") { const tb = el.closest && el.closest("table"); return tb && explicitRole(tb) === "grid" ? "gridcell" : "cell"; }
    if (t === "header") return inSectioning(el) ? "generic" : "banner";
    if (t === "footer") return inSectioning(el) ? "generic" : "contentinfo";
    if (t === "section") return attr(el, "aria-label") || attr(el, "aria-labelledby") ? "region" : "generic";
    if (t === "form") return attr(el, "aria-label") || attr(el, "aria-labelledby") || attr(el, "name") ? "form" : "generic";
    if (t === "summary") return "button";
    if (TAG_ROLE[t]) return TAG_ROLE[t];
    if (el.isContentEditable && (attr(el, "contenteditable") === "" || attr(el, "contenteditable") === "true" || attr(el, "contenteditable") === "plaintext-only")) return "textbox";
    return "generic";
  }

  // ---- accessible name (accname 1.2, trimmed to what pages need)
  function childNodesOf(el) {
    if (el.shadowRoot) return el.shadowRoot.childNodes;
    if (lower(el) === "slot" && el.assignedNodes) {
      const a = el.assignedNodes({ flatten: true });
      if (a.length) return a;
    }
    return el.childNodes;
  }
  const BLOCKISH = /^(address|article|aside|blockquote|br|dd|details|dialog|div|dl|dt|fieldset|figcaption|figure|footer|form|h[1-6]|header|hr|li|main|nav|ol|p|pre|section|table|td|th|tr|ul)$/;

  function idRefs(el, name) {
    const v = attr(el, name);
    if (!v) return [];
    const root = el.getRootNode ? el.getRootNode() : document;
    const out = [];
    for (const id of v.split(/\s+/)) {
      if (!id) continue;
      let r = null;
      try { r = root.getElementById ? root.getElementById(id) : null; } catch (e) { r = null; }
      if (!r && root !== document) r = document.getElementById(id);
      if (r) out.push(r);
    }
    return out;
  }

  // text of a node's subtree as a name contribution
  function contentText(node, ctx, depth) {
    if (depth > 40) return "";
    if (node.nodeType === 3) return node.nodeValue;
    if (node.nodeType !== 1) return "";
    const el = node;
    if (!ctx.labelledby && hiddenForName(el)) return "";
    if (ctx.labelledby && ctx.visited.has(el) && depth > 0) return "";
    if (ctx.self === el) return "";
    const t = lower(el);
    // embedded controls inside a label contribute their value
    if (depth > 0 && (t === "input" || t === "textarea")) {
      if (/^(checkbox|radio|hidden|file|image|color)$/.test(el.type || "")) return "";
      if (/^(button|submit|reset)$/.test(el.type || "")) return el.value || "";
      if (el.type === "password") return "";
      return el.value || "";
    }
    if (depth > 0 && t === "select") { const o = el.selectedOptions && el.selectedOptions[0]; return o ? o.text : ""; }
    if (t === "img") return attr(el, "alt") || attr(el, "title") || "";
    if (t === "svg") {
      const tt = el.querySelector && el.querySelector(":scope > title");
      return attr(el, "aria-label") || (tt && tt.textContent) || "";
    }
    if (depth > 0) {
      const own = attr(el, "aria-label");
      if (own && clean(own)) return own;
    }
    let out = "";
    for (const c of childNodesOf(el)) {
      const part = contentText(c, ctx, depth + 1);
      if (!part) continue;
      out += (c.nodeType === 1 && BLOCKISH.test(lower(c))) ? " " + part + " " : part;
    }
    return BLOCKISH.test(t) ? " " + out + " " : out;
  }

  function nameFromLabels(el) {
    const parts = [];
    let labels = null;
    try { labels = el.labels; } catch (e) { labels = null; }
    if (labels && labels.length) {
      for (const l of labels) parts.push(clean(contentText(l, { visited: new Set(), labelledby: false, self: el }, 1)));
    } else if (el.id && el.getRootNode) {
      const root = el.getRootNode();
      let ls = [];
      try { ls = root.querySelectorAll ? root.querySelectorAll('label[for="' + CSS.escape(el.id) + '"]') : []; } catch (e) { ls = []; }
      for (const l of ls) parts.push(clean(contentText(l, { visited: new Set(), labelledby: false, self: el }, 1)));
    }
    return clean(parts.filter(Boolean).join(" "));
  }

  function nameOf(el, opts) {
    opts = opts || {};
    const t = lower(el);
    const ctx = { visited: new Set([el]), labelledby: false };
    // 1. aria-labelledby
    const refs = idRefs(el, "aria-labelledby");
    if (refs.length) {
      const lc = { visited: new Set(refs), labelledby: true };
      const s = clean(refs.map((r) => contentText(r, lc, 0)).join(" "));
      if (s) return s;
    }
    // 2. aria-label
    const al = clean(attr(el, "aria-label"));
    if (al) return al;
    // 3. native
    if (t === "input") {
      const ty = (el.type || "text").toLowerCase();
      if (ty === "image") { const a = clean(attr(el, "alt")); if (a) return a; }
      const lab = nameFromLabels(el);
      if (lab) return lab;
      if (ty === "submit" || ty === "button" || ty === "reset") {
        const v = clean(el.value);
        if (v) return v;
        return ty === "submit" ? "Submit" : ty === "reset" ? "Reset" : "";
      }
      if (ty === "image") return "Submit";
    } else if (t === "select" || t === "textarea" || t === "meter" || t === "progress" || t === "output") {
      const lab = nameFromLabels(el);
      if (lab) return lab;
    } else if (t === "img" || t === "area") {
      const a = clean(attr(el, "alt"));
      if (a) return a;
    } else if (t === "fieldset") {
      const lg = el.querySelector(":scope > legend");
      if (lg) return clean(contentText(lg, ctx, 1));
    } else if (t === "table") {
      const cp = el.querySelector(":scope > caption");
      if (cp) return clean(contentText(cp, ctx, 1));
    } else if (t === "figure") {
      const cp = el.querySelector(":scope > figcaption");
      if (cp) return clean(contentText(cp, ctx, 1));
    } else if (t === "svg") {
      const s = clean(contentText(el, ctx, 1));
      if (s) return s;
    } else if (t === "details") {
      const sm = el.querySelector(":scope > summary");
      if (sm) return clean(contentText(sm, ctx, 1));
    }
    // 4. name from content
    const role = opts.role || roleOf(el);
    if (NAME_FROM_CONTENT.has(role) || t === "a" || t === "button" || t === "summary" || opts.content) {
      const c = clean(contentText(el, ctx, 0));
      if (c) return c;
    }
    // 5. fallbacks: title, placeholder, alt, value
    const ti = clean(attr(el, "title"));
    if (ti) return ti;
    const ph = clean(attr(el, "placeholder"));
    if (ph) return ph;
    if (t === "input" || t === "textarea" || t === "select") {
      const nm = el.type === "password" ? "" : "";
      if (nm) return nm;
    }
    const al2 = clean(attr(el, "alt"));
    if (al2) return al2;
    if (t === "input" && /^(button|submit|reset)$/.test(el.type || "")) return clean(el.value);
    return "";
  }

  function descriptionOf(el) {
    const refs = idRefs(el, "aria-describedby");
    if (refs.length) {
      const s = clean(refs.map((r) => contentText(r, { visited: new Set(refs), labelledby: true }, 0)).join(" "));
      if (s) return s;
    }
    const ti = clean(attr(el, "title"));
    return ti;
  }

  // A short stand-in for an unlabeled icon button: id, test id, or a telling class token.
  function hintOf(el) {
    for (const a of ["data-testid", "data-test", "data-qa", "name", "id"]) {
      const v = clean(attr(el, a));
      if (v && v.length <= 30 && !/\d{4,}/.test(v) && !/^[a-f0-9-]{12,}$/i.test(v)) return v;
    }
    const cls = String(attr(el, "class") || "");
    const m = cls.match(/\b[\w-]*(close|menu|search|next|prev|previous|cart|play|pause|more|share|like|nav|back|settings|toggle|submit|cancel|add|remove|delete|edit|save|expand|collapse|filter|sort|download|upload|copy|send|login|logout|profile)[\w-]*\b/i);
    return m ? m[0].slice(0, 30) : "";
  }

  // ---- states
  function isSecret(el) {
    const t = lower(el);
    if (t !== "input" && t !== "textarea") return false;
    try { const NW = globalThis.NimbusWallet; if (NW && NW.mask && NW.mask.isMasked(el)) return true; } catch (e) { /* helper missing: the checks below still apply */ }   // also anything the wallet filled
    if ((el.type || "") === "password") return true;
    const ac = (attr(el, "autocomplete") || "").toLowerCase();
    if (/(^|\s)(cc-|one-time-code|new-password|current-password)/.test(ac)) return true;
    const nm = ((attr(el, "name") || "") + " " + (attr(el, "id") || "")).toLowerCase();
    return /(card.?num|cc.?num|cvv|cvc|security.?code|\bssn\b|passw|otp|pin.?code)/.test(nm);
  }

  function statesOf(el, role, focusedEl) {
    const st = [];
    const t = lower(el);
    let level = 0;
    let ariaChecked = attr(el, "aria-checked");
    if (role === "checkbox" || role === "radio" || role === "switch" || role === "menuitemcheckbox" || role === "menuitemradio") {
      if (t === "input" && (el.type === "checkbox" || el.type === "radio")) {
        if (el.indeterminate) st.push("mixed"); else st.push(el.checked ? "checked" : "unchecked");
      } else if (ariaChecked === "mixed") st.push("mixed");
      else st.push(ariaChecked === "true" ? "checked" : "unchecked");
    } else if (ariaChecked === "true") st.push("checked");
    const sel = attr(el, "aria-selected");
    if (t === "option" ? el.selected : sel === "true") st.push("selected");
    const ex = attr(el, "aria-expanded");
    if (ex === "true") st.push("expanded"); else if (ex === "false") st.push("collapsed");
    else if (t === "summary" && el.parentElement && lower(el.parentElement) === "details") st.push(el.parentElement.open ? "expanded" : "collapsed");
    else if (t === "details") st.push(el.open ? "expanded" : "collapsed");
    const pr = attr(el, "aria-pressed");
    if (pr === "true") st.push("pressed"); else if (pr === "mixed") st.push("mixed");
    let dis = false;
    try { dis = !!el.matches(":disabled"); } catch (e) { dis = !!el.disabled; }
    if (dis || attr(el, "aria-disabled") === "true") st.push("disabled");
    if (el.required || attr(el, "aria-required") === "true") st.push("required");
    let inv = attr(el, "aria-invalid") === "true";
    if (!inv) { try { inv = el.matches(":user-invalid"); } catch (e) { /* older engines */ } }
    if (inv) st.push("invalid");
    if (el.readOnly || attr(el, "aria-readonly") === "true") st.push("readonly");
    const cur = attr(el, "aria-current");
    if (cur && cur !== "false") st.push("current");
    const hp = attr(el, "aria-haspopup");
    if (hp && hp !== "false") st.push("popup");
    if (attr(el, "aria-busy") === "true") st.push("busy");
    if (t === "textarea" || attr(el, "aria-multiline") === "true") st.push("multiline");
    if (t === "input" && el.type === "file") st.push("file");
    if (focusedEl && el === focusedEl) st.push("focused");
    if (role === "heading") level = +attr(el, "aria-level") || (/^h[1-6]$/.test(t) ? +t[1] : 0);
    return { state: st, level };
  }

  function fieldValue(el, role) {
    const t = lower(el);
    if (isSecret(el)) return undefined;
    if (t === "input") {
      const ty = el.type;
      if (/^(button|submit|reset|image|checkbox|radio|file|color|hidden)$/.test(ty)) {
        if (ty === "file") return el.files && el.files.length ? Array.from(el.files).map((f) => f.name).join(", ").slice(0, 60) : "";
        return undefined;
      }
      return cut(String(el.value || ""), 60);
    }
    if (t === "textarea") return cut(String(el.value || ""), 60);
    if (t === "select") {
      const o = Array.from(el.selectedOptions || []).map((x) => clean(x.text));
      return cut(o.join(", "), 60);
    }
    if (role === "slider" || role === "spinbutton" || role === "progressbar" || role === "meter") {
      const v = attr(el, "aria-valuetext") || attr(el, "aria-valuenow") || (el.value !== undefined ? el.value : "");
      return v === "" || v == null ? undefined : String(v).slice(0, 30);
    }
    if (el.isContentEditable && role === "textbox") return cut(clean(el.innerText || el.textContent), 60);
    if (role === "combobox" || role === "textbox" || role === "searchbox") {
      const v = el.value !== undefined ? el.value : attr(el, "aria-valuetext");
      return v ? cut(String(v), 60) : undefined;
    }
    return undefined;
  }

  // ---- geometry and visibility
  function related(a, b) {
    // a, b elements; true when one is a composed ancestor of the other
    for (let n = a; n; n = up(n)) if (n === b) return true;
    for (let n = b; n; n = up(n)) if (n === a) return true;
    return false;
  }
  function hiddenAncestor(el) {
    for (let n = el; n; n = up(n)) {
      if (n.nodeType !== 1) continue;
      if (n.hasAttribute("inert")) return "inert";
      if (n.getAttribute("aria-hidden") === "true") return "aria-hidden";
    }
    return "";
  }
  // Rendered and not transparent. checkVisibility covers display:none and visibility:hidden on any ancestor.
  function rendered(el) {
    if (typeof el.checkVisibility === "function") {
      try { return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true, opacityProperty: true, visibilityProperty: true }); } catch (e) { /* fall through */ }
    }
    for (let n = el; n && n.nodeType === 1; n = up(n)) {
      const s = style(n);
      if (s.display === "none" || s.visibility === "hidden" || s.visibility === "collapse") return false;
      if ((s.opacity !== "" && parseFloat(s.opacity) === 0)) return false;
    }
    return true;
  }
  // true when the point at the center (or an inset point) of rect hits el or something inside/around it
  function reachable(el, rect, vis) {
    const root = el.getRootNode && el.getRootNode();
    const probe = (root && root.nodeType === 11 && root.elementFromPoint) ? root : document;
    if (typeof probe.elementFromPoint !== "function") return { ok: true };
    // vis: visible region in this frame's own viewport coordinates
    const l = Math.max(rect.left, 0, vis ? vis[0] : 0), t = Math.max(rect.top, 0, vis ? vis[1] : 0);
    const r = Math.min(rect.right, innerWidth, vis ? vis[2] : innerWidth), b = Math.min(rect.bottom, innerHeight, vis ? vis[3] : innerHeight);
    if (r - l < 1 || b - t < 1) return { ok: true };
    const pts = [[(l + r) / 2, (t + b) / 2], [l + (r - l) * 0.25, t + (b - t) * 0.5], [l + (r - l) * 0.75, t + (b - t) * 0.5], [l + 2, t + 2], [r - 2, b - 2]];
    let blocker = null;
    for (const [x, y] of pts) {
      let hit = null;
      try { hit = probe.elementFromPoint(x, y); } catch (e) { return { ok: true }; }
      if (!hit) continue;
      // drill into an open shadow root the hit lives under
      while (hit.shadowRoot && hit.shadowRoot.elementFromPoint) {
        const inner = hit.shadowRoot.elementFromPoint(x, y);
        if (!inner || inner === hit) break;
        hit = inner;
      }
      if (related(hit, el)) return { ok: true };
      if (el.labels && Array.prototype.some.call(el.labels, (lb) => related(hit, lb))) return { ok: true };
      if (!blocker) blocker = hit;
    }
    return { ok: false, by: blocker };
  }

  NS.a11y = {
    v: 2, clean, cut, resetCache, style, lower, attr, up, roleOf, explicitRole, nameOf, descriptionOf, hintOf, statesOf, fieldValue,
    isSecret, hiddenForName, hiddenAncestor, rendered, reachable, related, childNodesOf, contentText, idRefs, truthy,
  };
})();
