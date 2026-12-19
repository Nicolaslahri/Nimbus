// Nimbus page actions: pointer actions (click, hover, drag and drop). Needs util.js.
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const { fail, resolve, ready, specFrom, winOf, docOf, describe, sleep, frame, deepFromPoint, rectOf, guard } = A;

  const PE = () => (typeof PointerEvent === "function" ? PointerEvent : MouseEvent);
  function mods(a) {
    const m = String(a.modifiers || a.mods || "").toLowerCase();
    return { ctrlKey: /ctrl|control/.test(m), shiftKey: /shift/.test(m), altKey: /alt|option/.test(m), metaKey: /meta|cmd|command|win/.test(m) };
  }
  function mouseInit(el, p, extra) {
    const w = winOf(el);
    return Object.assign({ bubbles: true, cancelable: true, composed: true, view: w, clientX: p[0], clientY: p[1], screenX: p[0], screenY: p[1], button: 0, buttons: 0, detail: 1 }, extra || {});
  }
  const ptr = (extra) => Object.assign({ pointerId: 1, pointerType: "mouse", isPrimary: true, width: 1, height: 1, pressure: 0 }, extra || {});
  function fire(el, type, init, kind) {
    const C = kind === "pointer" ? PE() : kind === "drag" && typeof DragEvent === "function" ? DragEvent : MouseEvent;
    const ev = new C(type, init);
    if (kind === "drag" && init.dataTransfer && !ev.dataTransfer) { try { Object.defineProperty(ev, "dataTransfer", { value: init.dataTransfer }); } catch (e) { /* none */ } }
    return el.dispatchEvent(ev);
  }
  const pair = (el, type, init) => { fire(el, "pointer" + type, Object.assign({}, init, ptr({ pressure: init.buttons ? 0.5 : 0 })), "pointer"); return fire(el, "mouse" + type, init, "mouse"); };

  function focusTarget(el) {
    const f = el.closest ? el.closest('input,textarea,select,button,a[href],[tabindex],[contenteditable=""],[contenteditable=true],summary') : null;
    const t = f || el;
    try { if (t.focus) t.focus({ preventScroll: true }); } catch (e) { /* none */ }
  }

  function hoverSeq(el, p) {
    const base = mouseInit(el, p);
    fire(el, "pointerover", Object.assign({}, base, ptr()), "pointer");
    fire(el, "mouseover", base, "mouse");
    fire(el, "pointerenter", Object.assign({}, base, ptr(), { bubbles: false }), "pointer");
    fire(el, "mouseenter", Object.assign({}, base, { bubbles: false }), "mouse");
    fire(el, "pointermove", Object.assign({}, base, ptr()), "pointer");
    fire(el, "mousemove", base, "mouse");
  }

  async function prepare(a, what) {
    if (a.__el) return { el: a.__el, count: 1 };   // another action already holds the element
    const spec = specFrom(a);
    const wait = a.wait_ms != null ? Number(a.wait_ms) : (spec.selector || spec.text || spec.role || spec.name) ? 4000 : 0;
    const { el, count } = await resolve(spec, wait, what);
    return { el, count };
  }

  A.click = async function click(a) {
    let { el, count } = await prepare(a, "click");
    let via = null;
    if (el.tagName === "INPUT" && /^(checkbox|radio)$/i.test(el.type) && A.hiddenReason(el) && el.labels && el.labels.length) {
      const lab = Array.from(el.labels).find(A.isVisible);   // custom-styled checkbox: the real input is invisible, its label is what people click
      if (lab) { el = lab; via = "label"; }
    }
    const tag = el.tagName;
    if (tag === "INPUT" && /^file$/i.test(el.type)) fail("unsupported", "a file picker cannot be opened from a page script", "Use upload_set with a file the user chose in the Nimbus options.");
    if (el.disabled || el.getAttribute("aria-disabled") === "true") fail("not_visible", "the target is disabled", "It cannot be clicked until the page enables it; check the form is complete.", { reason: "disabled" });
    const { point } = await ready(el, a, "click");
    if (a.prepare) return { point, frame_offset: frameOffset(el), target: describe(el) };
    const name = describe(el);
    const href = location.href;
    const right = a.button === "right" || a.button === 2, middle = a.button === "middle" || a.button === 1;
    const button = right ? 2 : middle ? 1 : 0;
    const m = mods(a);
    const clicks = a.double ? 2 : Math.max(1, Math.min(3, Number(a.count) || 1));
    hoverSeq(el, point);
    let focusOk = true;
    for (let i = 1; i <= clicks; i++) {
      const down = mouseInit(el, point, Object.assign({ button, buttons: 1 << button, detail: i }, m));
      fire(el, "pointerdown", Object.assign({}, down, ptr({ pressure: 0.5 })), "pointer");
      if (!fire(el, "mousedown", down, "mouse")) focusOk = false;
      if (focusOk && i === 1) focusTarget(el);
      const up = Object.assign({}, down, { buttons: 0 });
      fire(el, "pointerup", Object.assign({}, up, ptr()), "pointer");
      fire(el, "mouseup", up, "mouse");
      if (right) fire(el, "contextmenu", Object.assign({}, up, { buttons: 2 }), "mouse");
      else if (middle) fire(el, "auxclick", up, "mouse");
      else {
        fire(el, "click", up, "mouse");
        if (i === 2) fire(el, "dblclick", up, "mouse");
      }
      if (i < clicks) await sleep(30);
    }
    await frame();
    const out = { clicked: (name.name || name.tag).slice(0, 80), tag: name.tag, role: name.role, point, via: via || spec_via(a) };
    if (count > 1 && (a.selector || a.text)) out.matches = count;
    const link = el.closest && el.closest("a[href]");
    if (link && /^_blank$/i.test(link.target || "")) { out.opens_new_tab = true; out.href = link.href; }
    if (location.href !== href) out.url = location.href;
    if (tag === "SELECT") out.note = "Use select to choose an option.";
    return out;
  };
  const spec_via = (a) => (a.selector ? "selector" : a.n != null ? "ref" : "role/name");

  function frameOffset(el) {   // offset of this document inside the top viewport, for same-origin iframes
    let x = 0, y = 0;
    let w = winOf(el);
    try {
      while (w && w.frameElement) { const r = w.frameElement.getBoundingClientRect(); x += r.left; y += r.top; w = w.parent; }
    } catch (e) { /* cross-origin parent: caller adds its own offset */ }
    return [Math.round(x), Math.round(y)];
  }
  A.frameOffset = frameOffset;

  A.hover = async function hover(a) {
    const { el } = await prepare(a, "hover");
    const { point } = await ready(el, Object.assign({}, a, { force: a.force !== false && !a.strict }), "hover");
    if (a.prepare) return { point, frame_offset: frameOffset(el), target: describe(el) };
    hoverSeq(el, point);
    // a few sites wake up on a second move
    await sleep(40);
    fire(el, "mousemove", mouseInit(el, [point[0] + 1, point[1]]), "mouse");
    await sleep(Math.max(0, Math.min(Number(a.hold_ms != null ? a.hold_ms : 250), 5000)));
    const out = { hovered: describe(el).name || describe(el).tag, point };
    const tipId = el.getAttribute("aria-describedby");
    if (tipId) { const t = docOf(el).getElementById(tipId); if (t) out.tooltip = A.clean(t.textContent).slice(0, 200); }
    if (el.title) out.title = el.title.slice(0, 200);
    return out;
  };

  function makeDT() {
    if (typeof DataTransfer === "function") { try { return new DataTransfer(); } catch (e) { /* fall through */ } }
    const store = {};
    return { effectAllowed: "all", dropEffect: "move", files: [], items: [], types: [],
      setData(t, v) { store[t] = String(v); if (!this.types.includes(t)) this.types.push(t); }, getData(t) { return store[t] || ""; },
      clearData() { for (const k of Object.keys(store)) delete store[k]; this.types.length = 0; }, setDragImage() {} };
  }

  A.drag = async function drag(a) {
    const { el: src } = await prepare(a, "drag");
    const s = await ready(src, a, "drag");
    let dst = null, dp;
    const toSpec = specFrom(a, "to_");
    if (toSpec.n != null || toSpec.selector || toSpec.text || toSpec.role || toSpec.name) {
      dst = (await resolve(toSpec, a.wait_ms != null ? Number(a.wait_ms) : 0, "drop target")).el;
      dp = (await ready(dst, Object.assign({}, a, { force: true }), "drag")).point;
      // scrolling to the target may have moved the source too
    } else if (a.to_x != null && a.to_y != null) dp = [Number(a.to_x), Number(a.to_y)];
    else if (a.dx != null || a.dy != null) { const r = rectOf(src); dp = [Math.round(r.left + r.width / 2 + Number(a.dx || 0)), Math.round(r.top + r.height / 2 + Number(a.dy || 0))]; }
    else fail("bad_args", "drag needs a destination", "Pass to_n, to_selector, to_x/to_y or dx/dy.");
    const sp = s.point;
    if (a.prepare) return { from: sp, to: dp, frame_offset: frameOffset(src), target: describe(src) };
    const doc = docOf(src);
    const mode = a.mode || "auto";
    const html5 = mode === "html5" || (mode === "auto" && (src.draggable === true || src.getAttribute("draggable") === "true"));
    const at = (p) => (deepFromPoint(doc, p[0], p[1]) || dst || doc.body);
    const steps = Math.max(2, Math.min(40, Number(a.steps) || 8));
    const m = mods(a);

    hoverSeq(src, sp);
    const down = mouseInit(src, sp, Object.assign({ buttons: 1 }, m));
    fire(src, "pointerdown", Object.assign({}, down, ptr({ pressure: 0.5 })), "pointer");
    const allowed = fire(src, "mousedown", down, "mouse");
    if (allowed) focusTarget(src);
    let mode_used = html5 ? "html5" : "mouse";
    if (html5) {
      const dt = makeDT();
      const di = (p) => Object.assign(mouseInit(src, p, Object.assign({ buttons: 1 }, m)), { dataTransfer: dt });
      const started = fire(src, "dragstart", di(sp), "drag");
      if (!started) mode_used = "html5-cancelled";
      else {
        let last = src, accepted = false;   // a drop only happens on a target that cancelled dragenter or dragover
        for (let i = 1; i <= steps; i++) {
          const p = [Math.round(sp[0] + (dp[0] - sp[0]) * i / steps), Math.round(sp[1] + (dp[1] - sp[1]) * i / steps)];
          const t = at(p);
          fire(src, "drag", di(p), "drag");
          if (t !== last) { accepted = !fire(t, "dragenter", di(p), "drag"); if (last !== src) fire(last, "dragleave", di(p), "drag"); last = t; }
          if (!fire(t, "dragover", di(p), "drag")) accepted = true;
          if (i % 3 === 0) await sleep(8);
        }
        const target = at(dp);
        if (!fire(target, "dragover", di(dp), "drag")) accepted = true;
        if (accepted) fire(target, "drop", di(dp), "drag"); else mode_used = "html5-not-accepted";
        fire(src, "dragend", di(dp), "drag");
      }
    } else {
      let last = src;
      for (let i = 1; i <= steps; i++) {
        const p = [Math.round(sp[0] + (dp[0] - sp[0]) * i / steps), Math.round(sp[1] + (dp[1] - sp[1]) * i / steps)];
        const t = at(p);
        const mv = mouseInit(t, p, Object.assign({ buttons: 1 }, m));
        if (t !== last) { fire(last, "pointerout", Object.assign({}, mv, ptr()), "pointer"); fire(t, "pointerover", Object.assign({}, mv, ptr()), "pointer"); fire(t, "mouseover", mv, "mouse"); last = t; }
        fire(t, "pointermove", Object.assign({}, mv, ptr({ pressure: 0.5 })), "pointer");
        fire(t, "mousemove", mv, "mouse");
        if (i % 2 === 0) await sleep(10);
      }
      const t = at(dp);
      const up = mouseInit(t, dp, Object.assign({ buttons: 0 }, m));
      fire(t, "pointerup", Object.assign({}, up, ptr()), "pointer");
      fire(t, "mouseup", up, "mouse");
    }
    await frame();
    return { dragged: describe(src).name || describe(src).tag, from: sp, to: dp, mode: mode_used, over: describe(at(dp)) };
  };
})();
