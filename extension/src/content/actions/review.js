// Nimbus page actions: review pause (highlight, unhighlight, probe_el) and drawing follow (draw_anchor, draw_rects,
// draw_watch). Looking only: none of these dispatches an event to the page. Needs util.js; index.js adds them to its table.
//
//   highlight   {n|selector, nth, label, seconds}  one fixed ring around the control Nimbus is about to click
//   unhighlight {}                                  remove it
//   probe_el    {n|selector, nth}                   is the control still there, with the same name? (no scrolling, no marks)
//   draw_anchor {n}      tag element n with a stable data-nd id (survives the page being renumbered) -> {nd}
//   draw_rects  {ids}    current CSS boxes [x, y, w, h] of tagged elements (null: gone or outside the viewport)
//   draw_watch  {}       scroll / resize / layout observers push {draw_ev: "scroll"|"resize"|"layout"} (<= 30 Hz)
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const RING = "__nimbus_review";

  const nameOf = (e) => String(e.getAttribute("aria-label") || e.getAttribute("title") || A.clean(e.innerText != null ? e.innerText : e.textContent) || e.value || "").slice(0, 70);
  const box = (r) => [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];

  function target(a) {
    if (a.n == null && !a.selector) return null;
    let els = null;
    try { els = A.findAll(A.specFrom(a)); } catch (e) { return null; }
    if (!els || !els.length) return null;
    const i = a.nth == null ? 1 : Number(a.nth);
    return (i < 0 ? els[els.length + i] : els[(i || 1) - 1]) || null;
  }

  A.highlight = async function highlight(a) {
    const el = target(a);
    if (!el) return { exists: false };
    const old = document.getElementById(RING);
    if (old) old.remove();
    el.scrollIntoView({ block: "center", inline: "center" });
    const ring = document.createElement("div");
    ring.id = RING;
    ring.style.cssText = "position:fixed;z-index:2147483647;pointer-events:none;box-sizing:border-box;border:2px solid #83e4fa;" +
      "border-radius:10px;box-shadow:0 0 0 6px rgba(131,228,250,.18);margin:0;padding:0;background:transparent;";
    const cap = document.createElement("div");
    cap.textContent = a.label || "Nimbus is about to click this";
    cap.style.cssText = "position:absolute;left:50%;transform:translateX(-50%);top:calc(100% + 12px);white-space:nowrap;pointer-events:none;" +
      "font:500 13px/1 system-ui,sans-serif;color:#e8f9fd;background:rgba(14,18,22,.92);border:1px solid rgba(131,228,250,.45);" +
      "border-radius:999px;padding:6px 12px;";
    ring.appendChild(cap);
    document.documentElement.appendChild(ring);
    const place = () => {
      const r = el.getBoundingClientRect(), pad = 4;
      ring.style.left = (r.left - pad) + "px"; ring.style.top = (r.top - pad) + "px";
      ring.style.width = (r.width + pad * 2) + "px"; ring.style.height = (r.height + pad * 2) + "px";
      if (r.top + r.height + 60 > innerHeight) { cap.style.top = "auto"; cap.style.bottom = "calc(100% + 12px)"; }   // no room below: caption above
      else { cap.style.bottom = "auto"; cap.style.top = "calc(100% + 12px)"; }
      return r;
    };
    const r0 = place();
    const loop = () => { if (document.getElementById(RING) !== ring || !el.isConnected) return; place(); requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
    // a crash on Nimbus's side must never leave the ring stuck on the page
    setTimeout(() => { if (ring.isConnected) ring.remove(); }, (Math.max(0.5, Number(a.seconds) || 5) + 2) * 1000);
    return { exists: true, rect: box(r0), name: nameOf(el), viewport: [innerWidth, innerHeight] };
  };

  A.unhighlight = async function unhighlight() {
    const old = document.getElementById(RING);
    if (old) old.remove();
    return { removed: !!old };
  };

  A.probe_el = async function probe_el(a) {
    const el = target(a);
    if (!el || !el.isConnected) return { exists: false, url: location.href };
    return { exists: true, name: nameOf(el), rect: box(el.getBoundingClientRect()),
             disabled: !!(el.disabled || el.getAttribute("aria-disabled") === "true"), url: location.href };
  };

  A.draw_anchor = async function draw_anchor(a) {
    const el = target({ n: a.n, snap: a.snap });
    if (!el) return { nd: null };
    let nd = el.getAttribute("data-nd");
    if (!nd) {
      window.__ndCounter = (window.__ndCounter || 0) + 1;
      nd = "nd" + window.__ndCounter;
      el.setAttribute("data-nd", nd);
    }
    A.draw_watch({});
    return { nd };
  };

  A.draw_rects = async function draw_rects(a) {
    const rects = {};
    for (const id of (a.ids || [])) {
      const el = A.deepQueryAll('[data-nd="' + String(id).replace(/"/g, "") + '"]', { limit: 1 })[0];
      if (!el || !el.isConnected) { rects[id] = null; continue; }
      const r = el.getBoundingClientRect();
      const out = r.width < 1 || r.height < 1 || r.bottom < 0 || r.right < 0 || r.top > innerHeight || r.left > innerWidth;
      rects[id] = out ? null : [r.left, r.top, r.width, r.height];
    }
    return { rects, viewport: [innerWidth, innerHeight], chrome: [outerWidth - innerWidth, outerHeight - innerHeight],
             dpr: devicePixelRatio, scroll: [scrollX, scrollY], hidden: document.hidden };
  };

  A.draw_watch = function draw_watch() {
    if (window.__ndWatching) return { ok: true, already: true };
    window.__ndWatching = true;
    let pending = null, last = 0;
    const push = (kind) => {
      pending = kind;
      if (window.__ndFrame) return;
      window.__ndFrame = requestAnimationFrame((t) => {
        window.__ndFrame = 0;
        if (t - last < 33) { push(pending); return; }   // <= 30 Hz
        last = t;
        try { chrome.runtime.sendMessage({ draw_ev: pending }); } catch (e) { /* extension reloaded */ }
      });
    };
    addEventListener("scroll", () => push("scroll"), { capture: true, passive: true });
    addEventListener("resize", () => push("resize"), { passive: true });
    addEventListener("transitionend", () => push("layout"), { capture: true, passive: true });
    document.addEventListener("visibilitychange", () => push("layout"), { passive: true });
    try { new MutationObserver(() => push("layout")).observe(document.documentElement, { attributes: true, childList: true, subtree: true, attributeFilter: ["style", "class", "hidden"] }); } catch (e) { /* none */ }
    return { ok: true };
  };
})();
