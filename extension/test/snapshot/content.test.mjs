import test from "node:test";
import assert from "node:assert/strict";
import { open, byName, names, sleep } from "./helper.mjs";

// layout rules of the harness: data-rect="x,y,w,h" or an automatic 30px row per rendered element, document order

test("accessible names: label for, wrapping label, aria-labelledby, aria-label, alt, svg title, placeholder, value", async () => {
  const t = await open(`<body>
    <label for="a">First name</label><input id="a" data-rect="10,10,100,20">
    <label>Wrapped label <input type="checkbox" data-rect="10,40,20,20"></label>
    <span id="lb1">Billing</span> <span id="lb2">address</span><input aria-labelledby="lb1 lb2" data-rect="10,70,100,20">
    <button aria-label="Close dialog" data-rect="10,100,40,20">x</button>
    <a href="/home" data-rect="10,130,40,20"><img alt="Nimbus home" src="x.png"></a>
    <button data-rect="10,160,40,20"><svg><title>Menu icon</title></svg></button>
    <input placeholder="Search here" data-rect="10,190,100,20">
    <input type="submit" value="Go now" data-rect="10,220,60,20">
    <input type="submit" data-rect="10,250,60,20">
    <button data-rect="10,280,100,20">  Save   <b>and</b>\n close </button>
  </body>`);
  const r = await t.state({});
  assert.deepEqual(names(r), ["First name", "Wrapped label", "Billing address", "Close dialog", "Nimbus home", "Menu icon", "Search here", "Go now", "Submit", "Save and close"]);
  t.close();
});

test("roles and states", async () => {
  const t = await open(`<body>
    <input type="checkbox" checked aria-label="Agree" data-rect="0,0,20,20">
    <button aria-expanded="false" aria-haspopup="menu" data-rect="0,30,60,20">Menu</button>
    <button disabled data-rect="0,60,60,20">Off</button>
    <input required aria-label="Email" value="a@b.test" type="email" data-rect="0,90,100,20">
    <select aria-label="Size" data-rect="0,120,100,20"><option>S</option><option selected>Medium</option></select>
    <a href="/x" aria-current="page" data-rect="0,150,60,20">Here</a>
    <div role="switch" aria-checked="true" tabindex="0" data-rect="0,180,40,20">Dark mode</div>
    <input type="password" value="hunter2" aria-label="Pass" data-rect="0,210,100,20">
    <input type="text" name="card-number" value="4111111111111111" aria-label="Card" data-rect="0,240,100,20">
  </body>`);
  const r = await t.state({});
  const g = (n) => byName(r, n);
  assert.equal(g("Agree").role, "checkbox"); assert.deepEqual(g("Agree").state, ["checked"]);
  assert.deepEqual(g("Menu").state, ["collapsed", "popup"]);
  assert.ok(g("Off").state.includes("disabled"));
  assert.equal(g("Email").value, "a@b.test"); assert.ok(g("Email").state.includes("required")); assert.equal(g("Email").type, "email");
  assert.equal(g("Size").role, "combobox"); assert.equal(g("Size").value, "Medium");
  assert.ok(g("Here").state.includes("current"));
  assert.equal(g("Dark mode").role, "switch"); assert.deepEqual(g("Dark mode").state, ["checked"]);
  assert.equal(g("Pass").value, undefined); assert.equal(g("Pass").secret, true);
  assert.equal(g("Card").value, undefined); assert.equal(g("Card").secret, true);
  assert.ok(!JSON.stringify(r).includes("hunter2") && !JSON.stringify(r).includes("4111"));
  t.close();
});

test("visible only: hidden, aria-hidden, offscreen counted, covered by overlay dropped", async () => {
  const t = await open(`<body style="margin:0">
    <button data-rect="10,10,100,30">Visible</button>
    <button style="display:none">Hidden css</button>
    <button hidden>Hidden attr</button>
    <div aria-hidden="true"><button data-rect="10,60,100,30">Aria hidden</button></div>
    <button data-rect="10,100,100,30">Covered</button>
    <div data-rect="0,90,400,60" data-z="5" role="dialog" aria-label="Cookie banner"><button data-rect="300,100,80,30">OK</button></div>
    <button data-rect="10,900,100,30">Far below</button>
    <button data-rect="10,1000,100,30">Further below</button>
  </body>`, { height: 600 });
  const r = await t.state({});
  assert.deepEqual(names(r), ["Visible", "OK"]);
  assert.equal(r.occluded, 1);
  assert.equal(r.more.below, 2);
  assert.match(r.more.hint, /Scroll/);
  const off = await t.state({ offscreen: true });
  assert.ok(names(off).includes("Far below"));
  assert.equal(byName(off, "Far below").offscreen, true);
  t.close();
});

test("viewport first, reading order, and the cap never drops what is on screen first", async () => {
  const t = await open(`<body>
    <button data-rect="300,200,50,20">C</button>
    <button data-rect="10,200,50,20">B</button>
    <button data-rect="10,10,50,20">A</button>
    <button data-rect="10,400,50,20">D</button>
    <button data-rect="10,5000,50,20">Z</button>
  </body>`, { height: 600 });
  assert.deepEqual(names(await t.state({})), ["A", "B", "C", "D"]);
  const capped = await t.state({ max: 2 });
  assert.deepEqual(names(capped), ["A", "B"]);
  assert.equal(capped.more.in_view_unlisted, 2);
  t.close();
});

test("the page is not changed: no data-ffn, no attributes added", async () => {
  const t = await open(`<body><button id="b" data-rect="0,0,50,20">One</button><a href="/x" data-rect="0,30,50,20">Two</a></body>`);
  const before = t.doc.documentElement.outerHTML;
  const r = await t.state({});
  await t.run("find", { query: "two" });
  await t.run("element_info", { n: 1 });
  assert.equal(t.doc.documentElement.outerHTML, before);
  assert.ok(!before.includes("data-ffn") && !JSON.stringify(r).includes("data-ffn"));
  t.close();
});

test("open shadow roots are read, with names from slotted text", async () => {
  const t = await open(`<body><div id="host" data-rect="0,0,300,100"></div><script>
    const r = document.getElementById('host').attachShadow({mode:'open'});
    r.innerHTML = '<button data-rect="10,10,100,20"><slot>Slot fallback</slot></button><input aria-label="Inner field" data-rect="10,40,100,20">';
    document.getElementById('host').textContent = 'Slotted label';
  </script></body>`);
  const r = await t.state({});
  assert.ok(names(r).includes("Inner field"), JSON.stringify(names(r)));
  assert.ok(names(r).some((n) => /Slot/.test(n)), JSON.stringify(names(r)));
  t.close();
});

test("result ordinals, headings and landmarks", async () => {
  const t = await open(`<body>
    <nav aria-label="Main"><a href="/home" data-rect="0,0,50,20">Home</a></nav>
    <main>
      <article data-rect="0,50,500,80"><h3 data-rect="0,50,300,20"><a href="/a" data-rect="0,50,300,20">Alpha result</a></h3></article>
      <article data-rect="0,140,500,80"><h3 data-rect="0,140,300,20"><a href="/b" data-rect="0,140,300,20">Beta result</a></h3></article>
      <article data-rect="0,230,500,80"><h3 data-rect="0,230,300,20"><a href="/c" data-rect="0,230,300,20">Gamma result</a></h3></article>
    </main></body>`);
  const r = await t.state({});
  assert.equal(byName(r, "Alpha result").result, 1);
  assert.equal(byName(r, "Gamma result").result, 3);
  assert.equal(byName(r, "Home").result, undefined);
  assert.equal(byName(r, "Home").in, "nav");
  assert.equal(r.results, 3);
  assert.deepEqual(r.headings.map((h) => h.level), [3, 3, 3]);
  t.close();
});

test("forms: fields grouped with their submit button", async () => {
  const t = await open(`<body><form action="/signup?x=1" method="post" aria-label="Sign up">
    <label>Name <input name="n" data-rect="0,0,100,20"></label>
    <label>Email <input name="e" type="email" data-rect="0,30,100,20"></label>
    <button type="submit" data-rect="0,60,60,20">Join</button>
  </form><button data-rect="0,100,60,20">Outside</button></body>`);
  const r = await t.state({});
  assert.equal(r.forms.length, 1);
  assert.deepEqual(r.forms[0], { name: "Sign up", action: "/signup", method: "post", fields: [1, 2], submit: 3 });
  t.close();
});

test("tables: read_table headers, rows, colspan/rowspan, objects, layout tables skipped", async () => {
  const t = await open(`<body>
    <table data-rect="0,0,400,200"><caption>Prices</caption>
      <thead><tr><th>Item</th><th>Qty</th><th>Price</th></tr></thead>
      <tbody>
        <tr><td>Apple</td><td>2</td><td>$1.00</td></tr>
        <tr><td rowspan="2">Pear</td><td>1</td><td>$2.00</td></tr>
        <tr><td>3</td><td>$3.00</td></tr>
        <tr><td colspan="2">Total</td><td>$6.00</td></tr>
      </tbody></table>
    <table role="presentation" data-rect="0,300,400,40"><tr><td>layout only</td></tr></table>
    <div role="grid" aria-label="Grid" data-rect="0,400,400,100">
      <div role="row"><span role="columnheader">K</span><span role="columnheader">V</span></div>
      <div role="row"><span role="gridcell">a</span><span role="gridcell">1</span></div></div>
  </body>`);
  const r = await t.run("read_table", {});
  assert.equal(r.tables.length, 2);
  const [p, g] = r.tables;
  assert.equal(p.caption, "Prices");
  assert.deepEqual(p.headers, ["Item", "Qty", "Price"]);
  assert.deepEqual(p.rows, [["Apple", "2", "$1.00"], ["Pear", "1", "$2.00"], ["Pear", "3", "$3.00"], ["Total", "Total", "$6.00"]]);
  assert.equal(p.row_count, 4);
  assert.deepEqual(g.headers, ["K", "V"]); assert.deepEqual(g.rows, [["a", "1"]]);
  const o = await t.run("read_table", { as: "objects", max_rows: 1 });
  assert.deepEqual(o.tables[0].rows, [{ Item: "Apple", Qty: "2", Price: "$1.00" }]);
  assert.equal(o.tables[0].truncated, true);
  const st = await t.state({});
  assert.equal(st.tables.length, 2);
  assert.deepEqual(st.tables[0].headers, ["Item", "Qty", "Price"]);
  t.close();
});

test("extract_text: main content, markdown, lists, paging", async () => {
  const t = await open(`<body>
    <header><nav><a href="/">Home</a><a href="/about">About</a></nav></header>
    <main><h1>Big story</h1><p>${"First paragraph with enough words to count as content. ".repeat(4)}</p>
      <ul><li>one</li><li>two</li></ul><p><a href="/more">Read more</a></p></main>
    <aside>Related junk</aside><footer>Copyright junk</footer></body>`);
  const r = await t.run("extract_text", {});
  assert.match(r.text, /^# Big story/);
  assert.match(r.text, /- one\n- two/);
  assert.ok(!/Related junk|Copyright junk|Home/.test(r.text));
  assert.equal(r.root.tag, "main");
  const l = await t.run("extract_text", { links: true });
  assert.match(l.text, /Read more \(https:\/\/fixture\.test\/more\)/);
  const p1 = await t.run("extract_text", { max_chars: 200 });
  assert.ok(p1.truncated && p1.next_offset === 200 && p1.text.length === 200);
  const p2 = await t.run("extract_text", { max_chars: 200, offset: p1.next_offset });
  assert.notEqual(p2.text, p1.text);
  const all = await t.run("extract_text", { mode: "all" });
  assert.match(all.text, /Related junk/);
  t.close();
});

test("extract_text without semantic markup falls back to the densest block", async () => {
  const para = (s) => `<p>${s} `.padEnd(120, "word ") + "</p>";
  const t = await open(`<body><div id="menu"><a href="/a">A</a><a href="/b">B</a><a href="/c">C</a></div>
    <div id="story">${para("Alpha")}${para("Beta")}${para("Gamma")}</div><div class="cookie-banner">We use cookies</div></body>`);
  const r = await t.run("extract_text", {});
  assert.equal(r.root.id, "story");
  assert.ok(!/cookies/.test(r.text));
  t.close();
});

test("selection, typed, video and visible_text fields", async () => {
  const t = await open(`<body><main data-rect="0,0,600,300"><p id="p" data-rect="0,0,500,20">Some visible sentence here.</p>
    <p data-rect="0,2000,500,20">Way below the fold.</p></main>
    <textarea aria-label="Notes" data-rect="0,100,200,40"></textarea>
    <video data-rect="0,200,400,300"></video></body>`);
  const sel = t.win.getSelection(); const rg = t.doc.createRange(); rg.selectNodeContents(t.doc.getElementById("p")); sel.removeAllRanges(); sel.addRange(rg);
  let r = await t.state({});
  assert.equal(r.selection, "Some visible sentence here.");
  assert.match(r.visible_text, /Some visible sentence/); assert.ok(!/below the fold/.test(r.visible_text));
  assert.equal(r.typed, false);
  assert.equal(r.video.paused, true);
  t.doc.querySelector("textarea").value = "half written text";
  r = await t.state({});
  assert.equal(r.typed, true);
  r = await t.state({ text: false });
  assert.equal(r.visible_text, undefined);
  t.close();
});

test("page text is cleaned of invisible and bidi control characters", async () => {
  const t = await open(`<body><button data-rect="0,0,200,20">Pay​ now‮!</button></body>`);
  const r = await t.state({});
  assert.equal(r.elements[0].name, "Pay now!");
  t.close();
});

test("since: unchanged until the DOM, scroll or input changes", async () => {
  const t = await open(`<body><button id="b" data-rect="0,0,80,20">One</button><input aria-label="Q" data-rect="0,40,80,20"></body>`, { pageHeight: 3000 });
  const a = await t.state({});
  const same = await t.state({ since: a.key, since_keys: [a.key] });
  assert.deepEqual(same, { unchanged: true, key: a.key, snap: a.snap });
  // DOM change
  t.doc.getElementById("b").textContent = "Two";
  await sleep(5);
  const b = await t.state({ since_keys: [a.key] });
  assert.ok(!b.unchanged); assert.equal(b.elements[0].name, "Two");
  assert.notEqual(b.snap, a.snap);
  // scroll
  assert.ok((await t.state({ since_keys: [b.key] })).unchanged);
  t.win.scrollTo(0, 100);
  assert.ok(!(await t.state({ since_keys: [b.key] })).unchanged);
  t.win.scrollTo(0, 0);
  // typing
  const c = await t.state({});
  t.doc.querySelector("input").value = "typed";
  t.doc.querySelector("input").dispatchEvent(new t.win.Event("input", { bubbles: true }));
  const d = await t.state({ since_keys: [c.key] });
  assert.ok(!d.unchanged); assert.equal(d.elements.find((e) => e.name === "Q").value, "typed");
  // different options are not "unchanged"
  assert.ok(!(await t.state({ since_keys: [d.key], max: 5 })).unchanged);
  t.close();
});

test("settle waits for a quiet DOM", async () => {
  const t = await open(`<body><div id="box"><button data-rect="0,0,80,20">Early</button></div></body>`);
  await t.state({});
  const box = t.doc.getElementById("box");
  let n = 0;
  const iv = setInterval(() => { n++; if (n > 4) { clearInterval(iv); box.innerHTML = '<button data-rect="0,0,80,20">Late</button>'; } else box.setAttribute("class", "c" + n); }, 15);
  const r = await t.state({ settle: 60 });
  clearInterval(iv);
  assert.equal(r.elements[0].name, "Late");
  t.close();
});

test("find: ranking, offscreen, role filter, selector, text fallback", async () => {
  const t = await open(`<body>
    <button data-rect="0,0,80,20">Save</button>
    <button data-rect="0,30,120,20">Save as draft</button>
    <a href="/s" data-rect="0,60,80,20">Please save me</a>
    <button data-rect="0,5000,80,20">Save everywhere</button>
    <h2 data-rect="0,100,300,20">Pricing details</h2>
    <p data-rect="0,130,300,20">Contact sales for volume discounts</p></body>`, { height: 600 });
  let r = await t.run("find", { query: "save" });
  assert.deepEqual(r.matches.map((m) => m.name), ["Save", "Save as draft", "Save everywhere", "Please save me"]);
  assert.equal(r.matches[2].in_view, false);
  r = await t.run("find", { query: "save", role: "link" });
  assert.deepEqual(r.matches.map((m) => m.name), ["Please save me"]);
  r = await t.run("find", { selector: "h2" });
  assert.equal(r.matches[0].name, "Pricing details");
  r = await t.run("find", { query: "volume discounts" });
  assert.equal(r.matches[0].text, true); assert.match(r.matches[0].name, /volume discounts/);
  await assert.rejects(async () => { const x = await t.run("find", {}); if (x.__err) throw new Error(x.__err.code); }, /bad_args/);
  t.close();
});

test("element refs: resolve, stale_ref after removal, stale_snapshot after a new read", async () => {
  const t = await open(`<body><button id="b" data-rect="0,0,80,20">Go</button><a href="/x" data-rect="0,30,80,20">Link</a></body>`);
  const r = await t.state({});
  const el = t.win.__nimbus.snapshot.resolve(1, r.snap);
  assert.equal(el.id, "b");
  t.doc.getElementById("b").remove();
  assert.throws(() => t.win.__nimbus.snapshot.resolve(1, r.snap), (e) => e.code === "stale_ref");
  const r2 = await t.state({});
  assert.throws(() => t.win.__nimbus.snapshot.resolve(1, r.snap), (e) => e.code === "stale_snapshot");
  assert.ok(t.win.__nimbus.snapshot.resolve(1, r2.snap));
  const bad = await t.run("element_info", { n: 99 });
  assert.equal(bad.__err.code, "stale_ref");
  t.close();
});

test("element_info: details, selector, options, secrets", async () => {
  const t = await open(`<body><form action="/go" aria-label="Order">
    <select id="size" name="size" aria-label="Size" data-rect="0,0,100,20"><option value="s">Small</option><option value="m" selected>Medium</option></select>
    <input id="pw" type="password" value="topsecret" aria-label="Password" data-rect="0,30,100,20">
    <button class="btn primary" onclick="steal()" data-testid="go-btn" data-rect="0,60,60,20">Go</button></form></body>`);
  await t.state({});
  const s = await t.run("element_info", { n: 1 });
  assert.equal(s.tag, "select"); assert.equal(s.value, "Medium");
  assert.deepEqual(s.options.map((o) => o.text), ["Small", "Medium"]);
  assert.equal(s.selector, "#size");
  assert.equal(s.form.action, "/go");
  const p = await t.run("element_info", { n: 2 });
  assert.equal(p.secret, true); assert.ok(!JSON.stringify(p).includes("topsecret"));
  const b = await t.run("element_info", { n: 3 });
  assert.equal(b.selector, 'button[data-testid="go-btn"]');
  assert.ok(!/onclick/.test(b.html));
  assert.equal(b.clickable, true);
  const sel = await t.run("element_info", { selector: "#size" });
  assert.equal(sel.name, "Size");
  t.close();
});

test("a covering element is reported by element_info", async () => {
  const t = await open(`<body><button data-rect="0,0,100,40">Under</button><div data-rect="0,0,200,100" data-z="3" role="dialog" aria-label="Modal layer"></div></body>`);
  await t.state({});
  const r = await t.run("element_info", { selector: "button" });
  assert.equal(r.clickable, false);
  assert.equal(r.covered_by.tag, "div");
  t.close();
});

test("modal dialog is reported and background controls are not listed", async () => {
  const t = await open(`<body><button data-rect="0,0,100,30">Behind</button>
    <div role="dialog" aria-modal="true" aria-label="Subscribe" data-rect="0,0,600,400" data-z="9"><button data-rect="10,10,80,30">Close</button></div></body>`);
  const r = await t.state({});
  assert.deepEqual(names(r), ["Close"]);
  assert.equal(r.modal.name, "Subscribe");
  t.close();
});

test("click-by-cursor heuristic finds div buttons on sparse pages", async () => {
  const t = await open(`<body><div style="cursor:pointer" data-rect="0,0,120,40"><span>Clickable card</span></div></body>`);
  const r = await t.state({});
  assert.equal(r.elements[0].role, "clickable");
  assert.equal(r.elements[0].name, "Clickable card");
  t.close();
});

test("unlabeled icon buttons get a hint", async () => {
  const t = await open(`<body><button class="icon-close" data-rect="0,0,30,30"><svg></svg></button><button data-rect="0,40,30,30"></button></body>`);
  const r = await t.state({});
  assert.equal(r.elements.length, 1);
  assert.equal(r.elements[0].name, ""); assert.equal(r.elements[0].hint, "icon-close");
  t.close();
});

test("an element wrapping its twin is listed once", async () => {
  const t = await open(`<body><a href="/x" data-rect="0,0,100,30"><button data-rect="0,0,100,30">Buy</button></a></body>`);
  const r = await t.state({});
  assert.equal(r.elements.length, 1);
  t.close();
});

test("same-origin iframe boxes are placed in the top viewport", async () => {
  const t = await open(`<body><iframe id="f" data-rect="100,200,400,300"></iframe></body>`);
  const cw = t.doc.getElementById("f").contentWindow;
  cw.document.body.innerHTML = `<button data-rect="10,10,80,20">Inside</button>`;
  const { installLayout } = await import("../harness/layout.js");
  if (!cw.__layout) installLayout(cw, { width: 400, height: 300 });
  for (const s of (await import("./helper.mjs")).SCRIPTS) t.page.inject(s, cw);
  const r = JSON.parse(JSON.stringify(await cw.__nimbus.snapshot.run("state", {})));
  assert.deepEqual(r.elements[0].box.slice(0, 2), [110, 210]);
  assert.deepEqual(r.frame.vis, [100, 200, 500, 500]);
  t.close();
});

test("fixture pages: results, overlay, injection", async () => {
  let t = await open("", { fixture: "results.html" });
  let r = await t.state({});
  assert.equal(r.results, 4);
  assert.equal(r.elements.filter((e) => e.result).length, 4);
  t.close();
  t = await open("", { fixture: "overlay.html" });
  r = await t.state({});
  assert.ok(r.occluded >= 1);
  t.close();
});

test("a change made in the same tick is seen (pending mutation records are flushed)", async () => {
  const t = await open(`<body><div id="box"><button data-rect="0,0,80,20">Old</button></div></body>`);
  await t.state({});
  t.doc.getElementById("box").innerHTML = '<button data-rect="0,0,80,20">New</button><button data-rect="0,30,80,20">Extra</button>';
  const r = await t.state({});
  assert.deepEqual(names(r), ["New", "Extra"]);
  t.close();
});
