// Nimbus drawing bridge: lets drawings follow the page. Loaded into the service worker with importScripts() from
// background.js. The page functions below are self-contained (they run inside the page via chrome.scripting).
//
//   draw_anchor {n}      tag page element n with a stable data-nd id (survives the page being renumbered) -> {nd}
//   draw_rects  {ids}    current CSS boxes [x, y, w, h] of tagged elements (null: gone or outside the viewport),
//                        plus the viewport and chrome sizes, so nimbusd can convert with the web_click maths
//   draw_watch  {}       install scroll / resize / layout observers; they push {draw_ev: "scroll"|"resize"|"layout"}
//                        (rAF-throttled, at most 30 Hz) so nimbusd re-asks draw_rects only when something moved

function pageDrawAnchor(n) {
  const el = document.querySelector(`[data-ffn="${n}"]`);
  if (!el) return { nd: null };
  let nd = el.getAttribute("data-nd");
  if (!nd) {
    window.__ndCounter = (window.__ndCounter || 0) + 1;
    nd = "nd" + window.__ndCounter;
    el.setAttribute("data-nd", nd);
  }
  return { nd };
}

function pageDrawRects(ids) {
  const rects = {};
  for (const id of ids) {
    const el = document.querySelector(`[data-nd="${id}"]`);
    if (!el || !el.isConnected) { rects[id] = null; continue; }
    const r = el.getBoundingClientRect();
    const out = r.width < 1 || r.height < 1 || r.bottom < 0 || r.right < 0 || r.top > innerHeight || r.left > innerWidth;
    rects[id] = out ? null : [r.left, r.top, r.width, r.height];
  }
  return { rects, viewport: [innerWidth, innerHeight], chrome: [outerWidth - innerWidth, outerHeight - innerHeight],
           dpr: devicePixelRatio, scroll: [scrollX, scrollY], hidden: document.hidden };
}

function pageDrawWatch() {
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
}

async function handleDrawOp(req, tabId, inPage) {
  switch (req.op) {
    case "draw_anchor": { await inPage(tabId, pageDrawWatch, []); return await inPage(tabId, pageDrawAnchor, [req.n]); }
    case "draw_rects": return await inPage(tabId, pageDrawRects, [req.ids || []]);
    case "draw_watch": return await inPage(tabId, pageDrawWatch, []);
  }
  return undefined;
}
