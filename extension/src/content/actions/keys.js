// Nimbus page actions: typing and key presses. Needs util.js and pointer.js.
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const lc = A.lc;
  const { fail, resolve, ready, specFrom, winOf, docOf, describe, sleep, frame, deepActive, guard, deepQueryAll, isVisible } = A;

  const KEYS = {   // key -> [code, keyCode]
    Enter: ["Enter", 13], Tab: ["Tab", 9], Escape: ["Escape", 27], Backspace: ["Backspace", 8], Delete: ["Delete", 46],
    " ": ["Space", 32], Space: ["Space", 32], ArrowUp: ["ArrowUp", 38], ArrowDown: ["ArrowDown", 40], ArrowLeft: ["ArrowLeft", 37], ArrowRight: ["ArrowRight", 39],
    Home: ["Home", 36], End: ["End", 35], PageUp: ["PageUp", 33], PageDown: ["PageDown", 34], Insert: ["Insert", 45],
    F1: ["F1", 112], F2: ["F2", 113], F3: ["F3", 114], F4: ["F4", 115], F5: ["F5", 116], F6: ["F6", 117], F7: ["F7", 118], F8: ["F8", 119], F9: ["F9", 120], F10: ["F10", 121], F11: ["F11", 122], F12: ["F12", 123],
  };
  const ALIAS = { esc: "Escape", return: "Enter", enter: "Enter", del: "Delete", delete: "Delete", backspace: "Backspace", tab: "Tab", space: "Space", up: "ArrowUp", down: "ArrowDown", left: "ArrowLeft", right: "ArrowRight",
    pageup: "PageUp", pagedown: "PageDown", home: "Home", end: "End", escape: "Escape", insert: "Insert" };
  const MOD = { ctrl: "ctrlKey", control: "ctrlKey", shift: "shiftKey", alt: "altKey", option: "altKey", meta: "metaKey", cmd: "metaKey", command: "metaKey", win: "metaKey", super: "metaKey" };

  function parseCombo(s) {
    s = String(s == null ? "" : s);
    if (!s) fail("bad_args", "key is empty", "Pass a key like Enter, Escape, ArrowDown or Control+A.");
    let parts, last;
    if (s.length === 1) { parts = []; last = s; }
    else if (s.endsWith("++")) { parts = s.slice(0, -2).split("+").map((x) => x.trim()).filter(Boolean); last = "+"; }
    else { parts = s.split("+").map((x) => x.trim()); last = parts.pop(); }
    const mods = { ctrlKey: false, shiftKey: false, altKey: false, metaKey: false };
    for (const p of parts) { const k = MOD[p.toLowerCase()]; if (!k) fail("bad_args", "unknown modifier " + p, "Use Control, Shift, Alt or Meta."); mods[k] = true; }
    let key = ALIAS[last.toLowerCase()] || last;
    if (key.length === 1 && mods.shiftKey && /[a-z]/.test(key)) key = key.toUpperCase();
    let code, keyCode;
    if (KEYS[key]) { [code, keyCode] = KEYS[key]; if (key === "Space") key = " "; }
    else if (key.length === 1) {
      const u = key.toUpperCase();
      if (/[A-Z]/.test(u)) { code = "Key" + u; keyCode = u.charCodeAt(0); }
      else if (/[0-9]/.test(u)) { code = "Digit" + u; keyCode = u.charCodeAt(0); }
      else { code = ""; keyCode = key.charCodeAt(0); }
    } else fail("bad_args", "unknown key " + last, "Use names like Enter, Escape, Tab, ArrowDown, PageDown or a single character.");
    return { key, code, keyCode, mods, printable: key.length === 1 && !mods.ctrlKey && !mods.metaKey && !mods.altKey };
  }

  function kev(el, type, k, extra) {
    const init = Object.assign({ key: k.key, code: k.code, keyCode: k.keyCode, which: k.keyCode, bubbles: true, cancelable: true, composed: true, view: winOf(el) }, k.mods, extra || {});
    return el.dispatchEvent(new KeyboardEvent(type, init));
  }

  const isTextControl = (el) => el && (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && !/^(checkbox|radio|button|submit|reset|file|image|range|color)$/i.test(el.type)));
  function editableHost(el) {   // the element that owns the editing (contenteditable attribute), null when not editable
    for (let n = el; n && n.nodeType === 1; n = A.parentComposed(n)) {
      const v = n.getAttribute("contenteditable");
      if (v === null) continue;
      return String(v).toLowerCase() === "false" ? null : n;
    }
    return el && el.isContentEditable ? el : null;
  }

  function nativeSetter(el, v) {
    const proto = el.tagName === "TEXTAREA" ? winOf(el).HTMLTextAreaElement.prototype : winOf(el).HTMLInputElement.prototype;
    const d = Object.getOwnPropertyDescriptor(proto, "value");
    if (d && d.set) d.set.call(el, v); else el.value = v;   // the native setter skips React's value tracker, so the input event is seen as a change
  }
  function selRange(el) {
    try { if (el.selectionStart != null) return [el.selectionStart, el.selectionEnd]; } catch (e) { /* types without selection */ }
    return [String(el.value).length, String(el.value).length];
  }
  function setCaret(el, p) { try { el.setSelectionRange(p, p); } catch (e) { /* none */ } }
  function ie(el, type, init) {
    const C = typeof InputEvent === "function" ? InputEvent : Event;
    return el.dispatchEvent(new C(type, Object.assign({ bubbles: true, cancelable: type === "beforeinput", composed: true }, init)));
  }

  // insert (or delete) at the caret of an input/textarea the way the browser would; false when the page cancelled it
  function insertInto(el, str, inputType) {
    let v = String(el.value);
    let [s, e] = selRange(el);
    if (inputType === "deleteContentBackward" && s === e && s > 0) s -= 1;
    else if (inputType === "deleteContentForward" && s === e && e < v.length) e += 1;
    if (!ie(el, "beforeinput", { inputType, data: str || null })) return false;
    let ins = str || "";
    if (ins && el.maxLength > 0) { const room = el.maxLength - (v.length - (e - s)); ins = ins.slice(0, Math.max(0, room)); }
    nativeSetter(el, v.slice(0, s) + ins + v.slice(e));
    setCaret(el, s + ins.length);
    ie(el, "input", { inputType, data: str || null });
    return true;
  }

  function selectAllIn(el) {
    if (isTextControl(el)) { try { el.setSelectionRange(0, String(el.value).length); } catch (e) { /* none */ } return; }
    const doc = docOf(el), root = el.getRootNode && el.getRootNode();
    const sel = (root && root.getSelection ? root.getSelection() : null) || doc.getSelection();
    if (sel) { sel.removeAllRanges(); const r = doc.createRange(); r.selectNodeContents(el); sel.addRange(r); }
  }
  function caretToEnd(el) {
    if (isTextControl(el)) { const n = String(el.value).length; setCaret(el, n); return; }
    const doc = docOf(el), sel = doc.getSelection();
    if (sel) { const r = doc.createRange(); r.selectNodeContents(el); r.collapse(false); sel.removeAllRanges(); sel.addRange(r); }
  }

  function tabbables(doc) {
    const all = deepQueryAll('a[href],button,input:not([type=hidden]),select,textarea,summary,[tabindex],[contenteditable=""],[contenteditable=true]', { root: doc });
    return all.filter((e) => !e.disabled && e.getAttribute("tabindex") !== "-1" && isVisible(e));
  }

  // Default actions a synthetic key does not get for free
  function defaultAction(el, k, a) {
    const doc = docOf(el);
    const tag = el.tagName;
    const text = isTextControl(el), host = editableHost(el);
    if (k.mods.ctrlKey || k.mods.metaKey) {
      if (/^a$/i.test(k.key)) { selectAllIn(host || el); return "select_all"; }
      return null;
    }
    switch (k.key) {
      case "Enter": {
        if (tag === "BUTTON" || tag === "SUMMARY" || (tag === "A" && el.href) || (tag === "INPUT" && /^(button|submit|reset|image|checkbox|radio)$/i.test(el.type)) || el.getAttribute("role") === "button" || el.getAttribute("role") === "link") { el.click(); return "click"; }
        if (tag === "TEXTAREA") return insertInto(el, "\n", "insertLineBreak") ? "newline" : null;
        if (tag === "INPUT" && el.form) {
          const f = el.form;
          const sub = f.querySelector('button[type=submit],input[type=submit],button:not([type])');
          if (sub) sub.click(); else if (f.querySelectorAll("input:not([type=hidden]):not([type=checkbox]):not([type=radio])").length === 1) { if (f.requestSubmit) f.requestSubmit(); else f.submit(); }
          return "submit";
        }
        if (host) { if (doc.execCommand) { try { if (doc.execCommand("insertParagraph")) return "paragraph"; } catch (e) { /* none */ } } return null; }
        return null;
      }
      case " ": case "Space":
        if (tag === "BUTTON" || (tag === "INPUT" && /^(button|submit|reset|checkbox|radio)$/i.test(el.type)) || el.getAttribute("role") === "button" || el.getAttribute("role") === "checkbox") { el.click(); return "click"; }
        break;
      case "Backspace": if (text) return insertInto(el, "", "deleteContentBackward") ? "delete" : null; if (host && doc.execCommand) { try { doc.execCommand("delete"); return "delete"; } catch (e) { /* none */ } } break;
      case "Delete": if (text) return insertInto(el, "", "deleteContentForward") ? "delete" : null; if (host && doc.execCommand) { try { doc.execCommand("forwardDelete"); return "delete"; } catch (e) { /* none */ } } break;
      case "Tab": {
        const list = tabbables(doc);
        const i = list.indexOf(el);
        const next = list[(i + (k.mods.shiftKey ? -1 : 1) + list.length) % list.length];
        if (next && next !== el) { next.focus({ preventScroll: false }); return "focus"; }
        return null;
      }
      case "ArrowDown": case "ArrowUp":
        if (tag === "SELECT") { const d = k.key === "ArrowDown" ? 1 : -1; const i = Math.max(0, Math.min(el.options.length - 1, el.selectedIndex + d)); if (i !== el.selectedIndex) { el.selectedIndex = i; ie(el, "input", {}); el.dispatchEvent(new Event("change", { bubbles: true })); } return "select"; }
        if (text && tag === "TEXTAREA") break;
        break;
      case "ArrowLeft": case "ArrowRight": case "Home": case "End": if (text) { const [s] = selRange(el); const n = String(el.value).length; const p = k.key === "Home" ? 0 : k.key === "End" ? n : Math.max(0, Math.min(n, s + (k.key === "ArrowRight" ? 1 : -1))); setCaret(el, p); return "caret"; } break;
      default:
    }
    if (k.printable && text) return insertInto(el, k.key, "insertText") ? "insert" : null;
    if (k.printable && host && doc.execCommand) { try { if (doc.execCommand("insertText", false, k.key)) return "insert"; } catch (e) { /* none */ } }
    // nothing focused takes the key: page-level scrolling keys
    if ((el === doc.body || el === doc.documentElement) && /^(PageDown|PageUp|Home|End|ArrowDown|ArrowUp| )$/.test(k.key)) {
      const w = winOf(el);
      const dy = k.key === "PageDown" || k.key === " " ? w.innerHeight * 0.9 : k.key === "PageUp" ? -w.innerHeight * 0.9 : k.key === "ArrowDown" ? 60 : k.key === "ArrowUp" ? -60 : 0;
      if (k.key === "Home") w.scrollTo(0, 0); else if (k.key === "End") w.scrollTo(0, doc.documentElement.scrollHeight); else w.scrollBy(0, dy);
      return "scroll";
    }
    return null;
  }

  async function pressOn(el, spec, a) {
    const k = parseCombo(spec);
    guard("key", el);
    if (isTextControl(el) && k.printable) guard("type", el);
    const downOk = kev(el, "keydown", k);
    let did = null;
    if (downOk) {
      if (k.printable || k.key === "Enter") kev(el, "keypress", k, { charCode: k.key === "Enter" ? 13 : k.key.charCodeAt(0) });
      did = defaultAction(el, k, a);
    }
    kev(el, "keyup", k);
    return { key: spec, default_prevented: !downOk, effect: did };
  }

  A.key = async function key(a) {
    let el;
    const spec = specFrom(a);
    if (spec.n != null || spec.selector || spec.role || spec.name || spec.text) el = (await resolve(spec, a.wait_ms != null ? Number(a.wait_ms) : 0, "key")).el;
    else el = deepActive(document) || document.body;
    A.guard("key", el);   // refuses when focus is on Nimbus's own banner (a trusted Enter there would answer a confirmation)
    if (el !== document.body && spec.n != null || spec.selector) { try { el.focus({ preventScroll: true }); } catch (e) { /* none */ } }
    if (a.prepare) return { target: describe(el) };
    const keys = Array.isArray(a.keys) ? a.keys : [a.key];
    const rep = Math.max(1, Math.min(200, Number(a.repeat) || 1));
    const results = [];
    for (let r = 0; r < rep; r++) for (const kk of keys) {
      const cur = a.n == null && !a.selector ? (deepActive(document) || document.body) : el;
      results.push(await pressOn(cur, kk, a));
    }
    await frame();
    const last = results[results.length - 1];
    return { pressed: keys.join(" "), times: rep, effect: last && last.effect, default_prevented: results.some((x) => x.default_prevented), target: describe(deepActive(document) || el) };
  };

  // ---- typing
  function typeIntoControl(el, text, a) {
    const type = lc(el.type);
    const direct = /^(date|time|datetime-local|month|week|color|range)$/.test(type);
    if (el.readOnly) fail("bad_args", "the field is read-only", "Pick another field, or click the control that edits it.");
    let value = String(el.value);
    const append = a.mode === "append" || a.append === true;
    if (direct) {
      nativeSetter(el, append ? value + text : text);
      ie(el, "input", { inputType: "insertReplacementText", data: text });
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { mode: "direct" };
    }
    if (!append) {
      selectAllIn(el);
      if (value) insertInto(el, "", "deleteContentBackward");
      if (String(el.value) !== "") { nativeSetter(el, ""); ie(el, "input", { inputType: "deleteContentBackward" }); }
    } else caretToEnd(el);
    const chars = Array.from(text);
    const perKey = chars.length > 0 && chars.length <= (a.key_events_limit != null ? Number(a.key_events_limit) : 60) && !a.fast;
    let cancelled = 0;
    if (perKey) {
      for (const ch of chars) {
        const nl = ch === "\n";
        const k = parseCombo(nl ? "Enter" : ch === " " ? "Space" : ch);
        if (!kev(el, "keydown", k)) { cancelled++; kev(el, "keyup", k); continue; }
        kev(el, "keypress", k, { charCode: nl ? 13 : ch.charCodeAt(0) });
        if (nl && el.tagName !== "TEXTAREA") { kev(el, "keyup", k); continue; }
        if (!insertInto(el, nl ? "\n" : ch, nl ? "insertLineBreak" : "insertText")) cancelled++;
        kev(el, "keyup", k);
      }
    } else if (chars.length) {
      const first = parseCombo(chars[0] === " " ? "Space" : chars[0] === "\n" ? "Enter" : chars[0]);
      kev(el, "keydown", first);
      if (!insertInto(el, text, "insertText")) cancelled++;
      kev(el, "keyup", first);
    }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { mode: perKey ? "keys" : "bulk", cancelled };
  }

  function typeIntoEditable(host, text, a) {
    const doc = docOf(host);
    const append = a.mode === "append" || a.append === true;
    if (append) caretToEnd(host); else selectAllIn(host);
    const lines = text.split("\n");
    const first = text ? parseCombo(text[0] === " " ? "Space" : text[0] === "\n" ? "Enter" : text[0]) : null;
    if (first) kev(host, "keydown", first);
    if (!text) {
      if (!append) { const ok = ie(host, "beforeinput", { inputType: "deleteContentBackward" }); if (ok) { let done = false; try { done = doc.execCommand && doc.execCommand("delete"); } catch (e) { /* none */ } if (!done) host.textContent = ""; ie(host, "input", { inputType: "deleteContentBackward" }); } }
      return { mode: "clear" };
    }
    let how = "execCommand";
    lines.forEach((line, i) => {
      if (i > 0) {
        if (ie(host, "beforeinput", { inputType: "insertParagraph" })) {
          let ok = false; try { ok = doc.execCommand && doc.execCommand("insertParagraph"); } catch (e) { /* none */ }
          if (!ok) { insertNode(host, doc.createElement("br")); ie(host, "input", { inputType: "insertParagraph" }); how = "dom"; }
        }
      }
      if (!line) return;
      if (!ie(host, "beforeinput", { inputType: "insertText", data: line })) { how = "page-handled"; return; }
      let ok = false;
      try { ok = !!(doc.execCommand && doc.execCommand("insertText", false, line)); } catch (e) { ok = false; }
      if (!ok) { insertNode(host, doc.createTextNode(line)); ie(host, "input", { inputType: "insertText", data: line }); how = "dom"; }
    });
    if (first) kev(host, "keyup", parseCombo(text[text.length - 1] === " " ? "Space" : text[text.length - 1] === "\n" ? "Enter" : text[text.length - 1]));
    return { mode: how };
  }
  function insertNode(host, node) {
    const doc = docOf(host), sel = doc.getSelection();
    let r = sel && sel.rangeCount ? sel.getRangeAt(0) : null;
    if (!r || !host.contains(r.commonAncestorContainer)) { r = doc.createRange(); r.selectNodeContents(host); r.collapse(false); }
    r.deleteContents(); r.insertNode(node); r.setStartAfter(node); r.collapse(true);
    if (sel) { sel.removeAllRanges(); sel.addRange(r); }
  }

  function findEditable(el) {
    if (isTextControl(el) || editableHost(el)) return el;
    const inner = deepQueryAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]),textarea,[contenteditable=""],[contenteditable=true]', { root: el, limit: 5 });
    return inner.find(isVisible) || null;
  }

  A.type = async function type(a) {
    const text = a.text == null ? "" : String(a.text);
    let el;
    const spec = specFrom(Object.assign({}, a, { text: undefined }));   // `text` is what to type here, not a way to find the field
    if (a.__el) el = a.__el;
    else if (spec.n != null || spec.selector || spec.role || spec.name) el = (await resolve(spec, a.wait_ms != null ? Number(a.wait_ms) : (spec.selector ? 4000 : 0), "type")).el;
    else el = deepActive(document);
    if (!el || el === document.body) fail("bad_args", "no field is focused and none was named", "Pass n or selector for the field, or click it first.");
    const field = findEditable(el);
    if (!field) fail("bad_args", "that element is not a text field", "Pick an input, textarea or editable area (use click for buttons, select for dropdowns).", { target: describe(el) });
    if (field.tagName === "INPUT" && /^(checkbox|radio|button|submit|reset|file|image)$/i.test(field.type)) {
      fail("bad_args", "an input of type " + field.type + " takes no text", field.type === "file" ? "Use upload_set." : "Use click.");
    }
    if (field.disabled) fail("bad_args", "the field is disabled", "It cannot be typed into until the page enables it.", { reason: "disabled" });
    guard("type", field);
    await ready(field, Object.assign({}, a, { force: true }), "type");
    try { field.focus({ preventScroll: true }); } catch (e) { /* none */ }
    if (a.prepare) { selectAllIn(field); return { target: describe(field), selected_all: true }; }
    const host = isTextControl(field) ? null : editableHost(field);
    const info = host ? typeIntoEditable(host, text, a) : typeIntoControl(field, text, a);
    await frame();
    const got = host ? host.textContent : String(field.value);
    const want = text.replace(/\n/g, "");
    const norm = (s) => String(s).replace(/\s+/g, "");   // line breaks become <br>/blocks in editors, so compare without whitespace
    const append = a.mode === "append" || a.append === true;
    let verified = !text || (append ? norm(got).includes(norm(text)) : (norm(got) === norm(text) || norm(got).includes(norm(text))) || (field.maxLength > 0 && got.length === field.maxLength));
    let how = info.mode;
    if (!verified && !info.cancelled && info.mode !== "page-handled") {   // last resort: set it wholesale and announce it
      if (host) { host.textContent = append ? got + text : text; ie(host, "input", { inputType: "insertReplacementText", data: text }); }
      else { nativeSetter(field, append ? got + text : text); ie(field, "input", { inputType: "insertReplacementText", data: text }); field.dispatchEvent(new Event("change", { bubbles: true })); }
      how = "forced";
      const g2 = host ? host.textContent : String(field.value);
      verified = norm(g2).includes(norm(want));
    }
    let submitted = null;
    if (a.enter || a.submit) { const r = await pressOn(field, "Enter", a); submitted = r.effect || "enter"; }
    const out = { typed: text.length, verified, mode: how, target: describe(field) };
    if (info.cancelled) out.page_cancelled = info.cancelled;
    if (field.maxLength > 0 && text.length > field.maxLength) out.truncated_to = field.maxLength;
    if (submitted) out.enter = submitted;
    return out;
  };
})();
