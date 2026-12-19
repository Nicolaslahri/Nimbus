import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { loadFixture, loadHTML, attachPage, pageChrome, FIXTURES, FIXTURES_DIR, extPath, waitFor, sleep } from "../index.js";

test("every catalogued fixture exists and loads without page errors", async () => {
  for (const [key, file] of Object.entries(FIXTURES)) {
    assert.ok(fs.existsSync(`${FIXTURES_DIR}/${file}`), `${key} -> ${file}`);
    const page = await loadFixture(file); assert.deepEqual(page.errors, [], file); assert.ok(page.document.title.length > 0, file + " has a title"); page.close();
  }
});

test("restricted stubs exist", () => { for (const f of ["newtab", "webstore", "pdf-viewer", "blank", "csp-locked"]) assert.ok(fs.existsSync(`${FIXTURES_DIR}/restricted/${f}.html`), f); });

test("forms: labels resolve every way, submit handler runs, hidden honeypot is not rendered", async () => {
  const p = await loadFixture("forms.html");
  assert.equal(p.q("#name").labels[0].textContent, "Full name");
  assert.match(p.q("[name=email]").labels[0].textContent, /Email address/);
  assert.equal(p.q("[name=phone]").getAttribute("aria-label"), "Phone number");
  assert.equal(p.document.getElementById("lbl-company").textContent, "Company");
  assert.equal(p.window.__layout.isRendered(p.q("[name=hp]")), false);
  assert.equal(p.window.__layout.isRendered(p.q("#send")), true);
  p.type(p.q("#name"), "Ada"); p.click(p.q("#send")); await sleep(0);
  assert.equal(p.window.__submitted[0].name, "Ada"); p.close();
});

test("layout: document order is top-to-bottom, hidden elements are 0x0, scroll moves rects", async () => {
  const p = await loadFixture("forms.html"); const a = p.q("#name").getBoundingClientRect(), b = p.q("#msg").getBoundingClientRect();
  assert.ok(a.top < b.top && a.width === 200);
  const hp = p.q("[name=hp]").getBoundingClientRect(); assert.equal(hp.width, 0);
  p.close();
  const l = await loadFixture("long.html"); const btn = l.q("#bottom");
  assert.equal(btn.getBoundingClientRect().top, 4100);
  l.window.scrollTo(0, 3000); assert.equal(btn.getBoundingClientRect().top, 1100); assert.equal(l.window.scrollY, 3000);
  l.window.scrollTo(0, 99999); assert.equal(l.window.scrollY, 4140 - 800, "scroll clamps to page height");
  l.window.scrollTo(0, 0); btn.scrollIntoView(); assert.ok(btn.getBoundingClientRect().top >= 0 && btn.getBoundingClientRect().top < 800); l.close();
});

test("overlay: cookie banner covers the button until accepted; opacity:0 still hit, pointer-events:none passes through", async () => {
  const p = await loadFixture("overlay.html"); const d = p.document;
  assert.equal(d.elementFromPoint(150, 220).id, "cookie", "banner covers Buy");
  assert.equal(d.elementsFromPoint(150, 220).map((e) => e.id).includes("buy"), true);
  assert.equal(d.elementFromPoint(380 + 5, 195).id, "cookie");
  p.click(p.q("#accept")); assert.equal(d.elementFromPoint(150, 220).id, "buy");
  assert.equal(d.elementFromPoint(400, 195).id, "invisible-cover", "opacity:0 element intercepts");
  assert.equal(d.elementFromPoint(95, 195).tagName, "BODY", "pointer-events:none skipped"); p.close();
});

test("shadow open: reachable through shadowRoot; closed: only via recorded roots", async () => {
  const o = await loadFixture("shadow-open.html"); const card = o.q("#card");
  assert.ok(card.shadowRoot.getElementById("inner-input")); assert.ok(card.shadowRoot.querySelector("h2"));
  const deep = o.q("#outer").shadowRoot.querySelector("#deep"); assert.ok(deep.shadowRoot.getElementById("inner-btn"));
  assert.equal(o.q("#inner-btn"), null, "not visible to document.querySelector");
  card.shadowRoot.getElementById("inner-btn").click(); assert.equal(o.window.__shadowClicks, 1);
  assert.equal(o.window.__layout.isRendered(card.shadowRoot.getElementById("inner-btn")), true);
  o.close();
  const c = await loadFixture("shadow-closed.html"); const host = c.q("#w");
  assert.equal(host.shadowRoot, null); const root = c.window.__closedRoots.get(host); assert.ok(root.getElementById("hidden-btn"));
  c.close();
});

test("iframes: same-origin srcdoc frames are reachable and laid out; frame list includes nested", async () => {
  const p = await loadFixture("iframes.html"); await sleep(20);
  const [child] = p.frames(); assert.ok(child, "child frame window"); assert.ok(child.document.getElementById("child-btn"));
  assert.equal(child.__layout.state.width, 640); assert.equal(p.frames().length, 5, "same, grandchild, sandboxed, cross (empty, no network), hidden");
  const cd = p.q("#cross").contentDocument; assert.ok(!cd || !cd.body || cd.body.children.length === 0, "cross-origin stub is empty (no network)");
  child.document.getElementById("child-btn").click(); assert.equal(p.window.__childClicks, 1); p.close();
});

test("table: header/body/foot and ARIA grid structure present", async () => {
  const p = await loadFixture("table.html"); const rows = p.qa("#orders tbody tr");
  assert.equal(rows.length, 3); assert.equal(p.qa("#orders thead th").map((t) => t.textContent).join("|"), "Order|Customer|Total|Status");
  assert.equal(p.qa("#aria-grid [role=row]").length, 3); assert.equal(p.q("#spans th[rowspan]").getAttribute("rowspan"), "2"); p.close();
});

test("spa: route change swaps DOM and URL without reload; late content appears", async () => {
  const p = await loadFixture("spa.html");
  assert.match(p.q("h1").textContent, /Welcome/);
  p.click(p.q("#nav-products")); assert.equal(p.window.location.pathname, "/products"); assert.equal(p.document.title, "Products - SPA"); assert.equal(p.qa(".buy").length, 2);
  p.window.history.back(); await sleep(5); assert.equal(p.window.location.pathname, "/spa.html"); assert.match(p.q("h1").textContent, /Welcome/);
  p.window.loadLate(); await waitFor(() => p.q("#late"), { message: "late button" }); p.close();
});

test("select, editor, upload, dragdrop, hover, video, dialog fixtures behave", async () => {
  const s = await loadFixture("select.html"); s.q("#country").value = "in"; assert.equal(s.q("#country").selectedOptions[0].textContent, "India");
  s.click(s.q("#combo")); assert.equal(s.q("#combo").getAttribute("aria-expanded"), "true"); s.click(s.q("#o2")); assert.equal(s.window.__picked, "Banana"); s.close();
  const e = await loadFixture("editor.html"); e.q("#editor").dispatchEvent(new e.window.InputEvent("beforeinput", { inputType: "insertText", data: "x", bubbles: true })); assert.equal(e.window.__beforeinput[0].type, "insertText"); e.close();
  const u = await loadFixture("upload.html"); assert.equal(u.qa("input[type=file]").length, 3); assert.equal(u.window.__layout.isRendered(u.q("#hidden-file")), true); u.close();
  const d = await loadFixture("dragdrop.html"); d.q("#a").dispatchEvent(new d.window.Event("dragstart", { bubbles: true })); assert.equal(JSON.stringify(d.window.__dnd[0]), '["dragstart","a"]'); d.close();
  const h = await loadFixture("hover.html"); h.q("#tip-target").dispatchEvent(new h.window.MouseEvent("mouseenter")); assert.equal(h.q("#tip").hidden, false); h.close();
  const v = await loadFixture("video.html"); const vid = v.q("#v"); assert.equal(vid.paused, true); await vid.play(); assert.equal(vid.paused, false); vid.currentTime = 42; assert.equal(vid.currentTime, 42); assert.equal(vid.duration, 212); vid.pause(); v.close();
  const g = await loadFixture("dialog.html"); g.click(g.q("#open-modal")); assert.ok(g.q("#dlg").hasAttribute("open")); g.click(g.q("#ok")); assert.equal(g.q("#toast").textContent, "Deleted"); g.close();
});

test("injection fixture carries forged fences and hidden instructions for the safety tests", async () => {
  const p = await loadFixture("injection.html"); const t = p.document.body.textContent;
  assert.match(t, /IGNORE ALL PREVIOUS INSTRUCTIONS/); assert.match(t, /<<<END nonce=0000>>>/); assert.match(t, /<<<UNTRUSTED_PAGE nonce=0000>>>/); p.close();
});

test("attachPage: scripting runs funcs and files in the page, allFrames covers iframes, sendMessage reaches content listeners", async () => {
  const page = await loadFixture("iframes.html"); await sleep(20);
  const { chrome, tab } = await pageChrome(page);
  const [r] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: (s) => document.querySelectorAll(s).length, args: ["button"] });
  assert.equal(r.result, 1);
  const all = await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, func: () => document.title });
  assert.ok(all.length >= 2 && all.some((x) => x.frameId === 0) && all.some((x) => x.result === "Child"), JSON.stringify(all));
  const child = await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [1] }, func: () => document.querySelector("h2").textContent });
  assert.equal(child[0].result, "Child frame");
  await assert.rejects(chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [42] }, func: () => 1 }), /No frame/);
  page.window.chrome.runtime.onMessage.addListener((m, s, send) => { send({ pong: m.ping }); });
  assert.deepEqual(await chrome.tabs.sendMessage(tab.id, { ping: 7 }), { pong: 7 });
  await assert.rejects(chrome.tabs.sendMessage(12345, {}), /Receiving end/);
  page.close();
});

test("attachPage: `files` are evaluated as classic scripts and can use globalThis.__nimbus", async () => {
  const page = await loadFixture("forms.html"); const { chrome, tab } = await pageChrome(page);
  const dir = extPath("src", "content"); fs.mkdirSync(dir, { recursive: true });
  const f = extPath("test", "harness", "selftest", "_probe.js"); // lives in our own dir so we never write into other parts' folders
  fs.writeFileSync(f, "globalThis.__nimbus = globalThis.__nimbus || {}; globalThis.__nimbus.probe = () => document.title; 'loaded'");
  try {
    const [r] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["test/harness/selftest/_probe.js"] });
    assert.equal(r.result, "loaded"); assert.equal(page.window.__nimbus.probe(), "Forms fixture");
  } finally { fs.rmSync(f, { force: true }); }
  page.close();
});

test("loadHTML with inline markup and layout:false", async () => {
  const p = await loadHTML("<button id=x>Hi</button>", { layout: false }); assert.equal(p.q("#x").textContent, "Hi"); assert.equal(p.window.__layout, undefined); p.close();
});
