// Nimbus page actions: dropdowns, file inputs, scrolling, element rectangles. Needs util.js and pointer.js.
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const { fail, resolve, ready, specFrom, winOf, docOf, describe, sleep, frame, deepQueryAll, isVisible, clean, lc, nameOf, roleOf, until, rectOf, deepFromPoint } = A;

  const fireInput = (el) => {
    el.dispatchEvent(new (typeof InputEvent === "function" ? InputEvent : Event)("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  };

  // ---- select
  function wantedList(a) {
    const v = a.options != null ? a.options : a.values != null ? a.values : a.option != null ? a.option : a.value != null ? a.value : a.label != null ? a.label : null;
    if (v == null && a.index == null) fail("bad_args", "select needs the option to choose", "Pass option (its text or value) or index (1-based).");
    return v == null ? [] : Array.isArray(v) ? v.map(String) : [String(v)];
  }
  function pickOption(sel, want) {
    const opts = Array.from(sel.options);
    const w = lc(clean(want));
    return opts.find((o) => o.value === want) || opts.find((o) => lc(clean(o.label || o.textContent)) === w) ||
      opts.find((o) => lc(o.value) === w) || opts.find((o) => lc(clean(o.label || o.textContent)).includes(w)) || null;
  }
  async function selectNative(el, a) {
    const want = wantedList(a);
    const chosen = [];
    for (const w of want) {
      const o = pickOption(el, w);
      if (!o) {
        const have = Array.from(el.options).map((x) => clean(x.label || x.textContent)).filter(Boolean);
        fail("bad_args", "no option like \"" + w + "\" in this dropdown", "Choices: " + have.slice(0, 25).join(" | ") + (have.length > 25 ? " ..." : ""), { options: have.slice(0, 60) });
      }
      chosen.push(o);
    }
    if (a.index != null) {
      const o = el.options[Number(a.index) - 1];
      if (!o) fail("bad_args", "the dropdown has " + el.options.length + " options, asked for " + a.index, "Use index between 1 and " + el.options.length + ".");
      chosen.push(o);
    }
    if (chosen.some((o) => o.disabled)) fail("bad_args", "that option is disabled", "Pick one that is enabled.");
    if (chosen.length > 1 && !el.multiple) fail("bad_args", "this dropdown takes one choice", "Pass a single option.");
    if (a.prepare) return { target: describe(el) };
    try { el.focus({ preventScroll: true }); } catch (e) { /* none */ }
    if (el.multiple) { for (const o of Array.from(el.options)) o.selected = a.add ? o.selected : false; for (const o of chosen) o.selected = true; }
    else el.selectedIndex = chosen[0].index;
    fireInput(el);
    await frame();
    const now = Array.from(el.selectedOptions).map((o) => clean(o.label || o.textContent));
    return { selected: now, value: el.value, native: true };
  }

  async function selectCustom(el, a) {
    const want = wantedList(a);
    const text = want[0] || "";
    const role = roleOf(el);
    const doc = docOf(el);
    let list = role === "listbox" ? el : null;
    if (!list) {
      await A.click({ __el: el, force: a.force });
      const id = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
      list = await until(() => {
        const byId = id && doc.getElementById(id);
        if (byId && isVisible(byId)) return byId;
        const open = deepQueryAll('[role=listbox],[role=menu],ul[class*=option],ul[class*=dropdown],[class*=select-menu]', { root: doc }).filter(isVisible);
        return open[open.length - 1] || null;
      }, a.wait_ms != null ? Number(a.wait_ms) : 2000, 80);
      if (list && list.__err) throw list.__err;
    }
    if (!list) fail("not_visible", "the dropdown did not open", "Click it yourself and read the page, then click an option by number.");
    const items = deepQueryAll('[role=option],[role=menuitem],[role=menuitemradio],li,option', { root: list }).filter(isVisible);
    let it;
    if (a.index != null) it = items[Number(a.index) - 1];
    else { const w = lc(clean(text)); it = items.find((i) => lc(nameOf(i)) === w) || items.find((i) => lc(nameOf(i)).includes(w)); }
    if (!it) fail("bad_args", "no option like \"" + text + "\" in the open list", "Options: " + items.slice(0, 25).map(nameOf).join(" | "), { options: items.slice(0, 60).map(nameOf) });
    await A.click({ __el: it, force: true });
    return { selected: [nameOf(it)], native: false };
  }

  A.select = async function select(a) {
    const { el } = await resolve(specFrom(a), a.wait_ms != null ? Number(a.wait_ms) : (a.selector ? 4000 : 0), "select");
    if (el.tagName === "SELECT") { if (!a.prepare) await ready(el, Object.assign({}, a, { force: true }), "select"); return selectNative(el, a); }
    if (el.tagName === "INPUT" && el.list) {   // datalist: just set the value
      const want = wantedList(a)[0];
      const o = Array.from(el.list.options).find((x) => lc(x.value) === lc(want) || lc(clean(x.label)) === lc(want));
      el.focus(); const set = Object.getOwnPropertyDescriptor(winOf(el).HTMLInputElement.prototype, "value").set; set.call(el, o ? o.value : want); fireInput(el);
      return { selected: [el.value], native: true };
    }
    if (/^(checkbox|switch|radio)$/.test(roleOf(el)) && a.checked != null) {
      const on = el.checked != null ? el.checked : el.getAttribute("aria-checked") === "true";
      if (on !== !!a.checked) await A.click({ __el: el });
      return { checked: !!a.checked };
    }
    return selectCustom(el, a);
  };

  // ---- upload
  function b64ToFile(f) {
    const bin = atob(String(f.data_base64 || f.b64 || ""));
    const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    return new File([u8], f.name || "file", { type: f.type || "application/octet-stream", lastModified: f.last_modified || Date.now() });
  }
  function acceptOk(input, file) {
    const acc = clean(input.accept);
    if (!acc) return true;
    const name = lc(file.name), type = lc(file.type);
    return acc.split(",").map((s) => lc(s.trim())).filter(Boolean).some((t) => t.startsWith(".") ? name.endsWith(t) : t.endsWith("/*") ? type.startsWith(t.slice(0, -1)) : type === t);
  }
  function findFileInput(el) {
    if (el.tagName === "INPUT" && lc(el.type) === "file") return el;
    if (el.tagName === "LABEL" && el.control && lc(el.control.type) === "file") return el.control;
    const sel = 'input[type=file]';
    const inside = deepQueryAll(sel, { root: el, limit: 1 })[0];
    if (inside) return inside;
    for (let p = el.parentElement, i = 0; p && i < 4; p = p.parentElement, i++) { const f = p.querySelector(sel); if (f) return f; }
    const all = deepQueryAll(sel);
    return all.length === 1 ? all[0] : null;
  }
  A.upload = async function upload(a) {
    const files = (a.files || []).map(b64ToFile);
    if (!files.length) fail("bad_args", "no file to upload", "Pass files chosen in the Nimbus options page.");
    const spec = specFrom(a);
    let el, hasTarget = spec.n != null || spec.selector || spec.role || spec.name || spec.text;
    if (hasTarget) el = (await resolve(spec, a.wait_ms != null ? Number(a.wait_ms) : (spec.selector ? 4000 : 0), "upload")).el;
    else { const all = deepQueryAll("input[type=file]"); if (all.length !== 1) fail("bad_args", all.length ? "several file inputs; say which" : "no file input on this page", all.length ? "Pass n or selector of the one to use." : "Open the upload dialog first, then retry."); el = all[0]; }
    const input = findFileInput(el);
    if (input) {
      if (input.disabled) fail("bad_args", "the file input is disabled", "The page has not enabled uploads yet.");
      if (files.length > 1 && !input.multiple) fail("bad_args", "this input takes one file", "Upload one file at a time.");
      if (!a.ignore_accept) { const bad = files.find((f) => !acceptOk(input, f)); if (bad) fail("bad_args", bad.name + " is not an accepted type (" + input.accept + ")", "Choose a file of the accepted type."); }
      if (a.prepare) return { input: true };
      let done = false;
      try {
        const dt = new DataTransfer();
        for (const f of files) dt.items.add(f);
        input.files = dt.files; done = input.files && input.files.length === files.length;
      } catch (e) { /* no DataTransfer */ }
      if (!done) {   // environments where the files property cannot be assigned
        const list = Object.assign(files.slice(), { item: (i) => files[i] });
        Object.defineProperty(input, "files", { configurable: true, value: list });
        done = true;
      }
      input.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      await frame();
      return { uploaded: files.map((f) => ({ name: f.name, size: f.size, type: f.type })), via: "input" };
    }
    // a drop zone: drop the files on it
    if (a.prepare) return { input: false };
    const dt = typeof DataTransfer === "function" ? (() => { const d = new DataTransfer(); files.forEach((f) => d.items.add(f)); return d; })() : { files, types: ["Files"], items: files, getData: () => "" };
    await ready(el, Object.assign({}, a, { force: true }), "upload");
    const r = rectOf(el), p = [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
    for (const t of ["dragenter", "dragover", "drop"]) {
      const ev = typeof DragEvent === "function" ? new DragEvent(t, { bubbles: true, cancelable: true, composed: true, clientX: p[0], clientY: p[1], dataTransfer: dt }) : new Event(t, { bubbles: true, cancelable: true });
      if (!ev.dataTransfer) Object.defineProperty(ev, "dataTransfer", { value: dt });
      el.dispatchEvent(ev);
    }
    await frame();
    return { uploaded: files.map((f) => ({ name: f.name, size: f.size, type: f.type })), via: "drop" };
  };

  // ---- scroll
  function scrollableY(el) {
    const cs = winOf(el).getComputedStyle(el);
    return /(auto|scroll|overlay)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight + 1;
  }
  function scrollableX(el) {
    const cs = winOf(el).getComputedStyle(el);
    return /(auto|scroll|overlay)/.test(cs.overflowX) && el.scrollWidth > el.clientWidth + 1;
  }
  function nearestScrollable(el, horizontal) {
    for (let n = el; n; n = A.parentComposed(n)) if (n.nodeType === 1 && (horizontal ? scrollableX(n) : scrollableY(n))) return n;
    return null;
  }
  function primaryScroller() {
    const doc = document;
    const se = doc.scrollingElement || doc.documentElement;
    if (se.scrollHeight > se.clientHeight + 1 && !/hidden/.test(getComputedStyle(doc.documentElement).overflowY)) return se;
    const mid = deepFromPoint(doc, Math.round(innerWidth / 2), Math.round(innerHeight / 2));
    const near = mid && nearestScrollable(mid);
    if (near) return near;
    let best = null, area = 0;
    let n = 0;
    for (const el of doc.querySelectorAll("*")) {
      if (++n > 4000) break;
      if (!scrollableY(el)) continue;
      const r = el.getBoundingClientRect();
      const ar = r.width * r.height;
      if (ar > area && r.bottom > 0 && r.top < innerHeight) { area = ar; best = el; }
    }
    return best || se;
  }
  const isRoot = (c) => c === document.scrollingElement || c === document.documentElement || c === document.body;
  const pos = (c) => (isRoot(c) ? { y: Math.round(window.scrollY), x: Math.round(window.scrollX), h: c.scrollHeight, ch: window.innerHeight, w: c.scrollWidth, cw: window.innerWidth }
    : { y: Math.round(c.scrollTop), x: Math.round(c.scrollLeft), h: c.scrollHeight, ch: c.clientHeight, w: c.scrollWidth, cw: c.clientWidth });

  // a.smooth: glide there with an ease-out curve (owner 2026-12-21: single scrolls should move like the slow loop)
  function glide(cont, dy, dx, ms) {
    return new Promise((res) => {
      const root = isRoot(cont);
      const sy = root ? window.scrollY : cont.scrollTop, sx = root ? window.scrollX : cont.scrollLeft;
      const set = (y, x) => { if (root) window.scrollTo({ top: y, left: x, behavior: "instant" }); else { cont.scrollTop = y; cont.scrollLeft = x; } };
      const t0 = performance.now(), ease = (t) => 1 - Math.pow(1 - t, 3);
      let done = false;
      const finish = () => { if (!done) { done = true; set(sy + dy, sx + dx); res(); } };
      const step = (now) => {
        if (done) return;
        const p = Math.min(1, (now - t0) / ms), e = ease(p);
        set(sy + dy * e, sx + dx * e);
        if (p < 1) requestAnimationFrame(step); else finish();
      };
      requestAnimationFrame(step);
      setTimeout(finish, ms + 250);          // a hidden tab gets no frames: land anyway
    });
  }

  A.scroll = async function scroll(a) {
    const spec = specFrom(a);
    const named = spec.n != null || spec.selector || spec.role || spec.name || spec.text;
    let target = null;
    if (named) target = (await resolve(spec, a.wait_ms != null ? Number(a.wait_ms) : 0, "scroll")).el;
    const hasDelta = a.dy != null || a.dx != null || a.to || a.pages != null || a.by != null;
    if (target && !hasDelta) {   // bring the element into view
      target.scrollIntoView({ block: a.block || "center", inline: "nearest", behavior: "instant" });
      await frame();
      const r = rectOf(target);
      return { scrolled_to: describe(target).name || describe(target).tag, in_view: A.inViewport(target), y: Math.round(window.scrollY), box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] };
    }
    const cont = target ? (nearestScrollable(target, a.dy == null && a.dx != null) || (target.ownerDocument.scrollingElement)) : primaryScroller();
    const before = pos(cont);
    let dy = 0, dx = 0;
    if (a.to === "top") dy = -before.y; else if (a.to === "bottom" || a.to === "end") dy = before.h - before.ch - before.y;
    else if (a.to === "left") dx = -before.x; else if (a.to === "right") dx = before.w - before.cw - before.x;
    else if (a.pages != null) dy = Number(a.pages) * before.ch * 0.9;
    else { dy = a.dy != null ? Number(a.dy) : a.by != null ? Number(a.by) : (a.dx != null ? 0 : 600); dx = Number(a.dx || 0); }
    // pages that handle the wheel themselves (virtual lists, maps) get to see it first
    const wr = isRoot(cont) ? { left: 0, top: 0, width: innerWidth, height: innerHeight } : cont.getBoundingClientRect();
    const wheel = new WheelEvent("wheel", { bubbles: true, cancelable: true, composed: true, deltaY: dy, deltaX: dx, clientX: wr.left + wr.width / 2, clientY: wr.top + wr.height / 2 });
    const wt = isRoot(cont) ? (deepFromPoint(document, Math.round(innerWidth / 2), Math.round(innerHeight / 2)) || document.body) : cont;
    const handled = !wt.dispatchEvent(wheel);
    if (!handled) {
      if (a.smooth && (dy || dx)) await glide(cont, dy, dx, Math.max(150, Math.min(900, Number(a.smooth_ms) || (Math.abs(dy) > 3000 ? 650 : 420))));
      else if (isRoot(cont)) window.scrollBy({ top: dy, left: dx, behavior: "instant" }); else cont.scrollBy({ top: dy, left: dx, behavior: "instant" });
    }
    await frame();
    const after = pos(cont);
    const out = { y: after.y, x: after.x, moved: after.y !== before.y || after.x !== before.x, height: after.h, at_top: after.y <= 0, at_bottom: after.y + after.ch >= after.h - 2, viewport_h: after.ch };
    if (!isRoot(cont)) out.container = describe(cont);
    if (handled) out.handled_by_page = true;
    if (!out.moved && (dy || dx)) out.hint = dy > 0 && out.at_bottom ? "Already at the bottom." : dy < 0 && out.at_top ? "Already at the top." : "The page did not scroll; try naming the list or panel to scroll.";
    return out;
  };

  // ---- rectangle of an element, for a screenshot taken by the service worker
  A.rect = async function rect(a) {
    const { el } = await resolve(specFrom(a), a.wait_ms != null ? Number(a.wait_ms) : (a.selector ? 4000 : 0), "screenshot");
    const why = A.hiddenReason(el);
    if (why) fail("not_visible", "the element is not visible (" + why + ")", "Scroll to it or open the part of the page that holds it.");
    el.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
    await frame();
    const r = rectOf(el);
    const w = winOf(el);
    const off = A.frameOffset(el);
    const x0 = Math.max(0, r.left + off[0] - (a.pad || 0)), y0 = Math.max(0, r.top + off[1] - (a.pad || 0));
    const topW = window.top === window ? window.innerWidth : w.innerWidth, topH = window.top === window ? window.innerHeight : w.innerHeight;
    const x1 = Math.min(topW, r.right + off[0] + (a.pad || 0)), y1 = Math.min(topH, r.bottom + off[1] + (a.pad || 0));
    return {
      rect: { x: Math.round(x0), y: Math.round(y0), width: Math.round(x1 - x0), height: Math.round(y1 - y0) },
      dpr: w.devicePixelRatio || 1, clipped: r.height > topH || r.width > topW || r.top + off[1] < 0 || r.bottom + off[1] > topH,
      full: [Math.round(r.width), Math.round(r.height)], viewport: [topW, topH], target: describe(el),
    };
  };
})();
