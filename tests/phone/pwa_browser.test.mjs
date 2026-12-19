// Real Chrome (headless, loopback only) against the fake gateway: boot, QR
// link pairing, signed websocket, status language, back-button sheets,
// touch targets, reduced motion, revoke. Skipped when no Chrome is installed.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { launch, findChrome } from "./_cdp.mjs";
import { startGateway } from "./_fakegw.mjs";

const WEB = resolve(new URL("../../phone/web", import.meta.url).pathname);
const SHOTS = process.env.NIMBUS_SHOT_DIR;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const noise = (l) => !/404|Failed to load resource|modules\.json|favicon/i.test(l.text) && l.type !== "debug" && l.type !== "log" && l.type !== "info";

test("PWA shell in a real browser", { skip: !findChrome() && "no Chrome installed", timeout: 120000 }, async (t) => {
  const gw = await startGateway({ webRoot: WEB });
  const b = await launch({ width: 390, height: 844 });
  const shot = async (n) => { if (SHOTS) await b.shot(`${SHOTS}/${n}.png`); };
  const line = () => b.eval(`document.querySelector('.island .line').textContent`);
  const sub = () => b.eval(`document.querySelector('.island .sub').textContent`);
  const click = (text) => b.eval(`(()=>{const el=[...document.querySelectorAll('button')].find(b=>b.textContent.trim().includes(${JSON.stringify(text)})); if(!el) throw new Error('no button '+${JSON.stringify(text)}); el.click(); return true})()`);
  try {
    await t.test("unpaired: shows the pairing screen, no tab bar, clean console", async () => {
      await b.goto(gw.origin + "/");
      await b.waitFor("document.documentElement.dataset.ready === '1'");
      assert.equal(await line(), "Nimbus");
      assert.equal(await sub(), "Not paired yet");
      assert.equal(await b.eval(`!!document.querySelector('.pair h2')?.textContent.includes('Pair this phone')`), true);
      assert.equal(await b.eval(`document.getElementById('tabbar').hidden`), true);
      assert.equal(await b.eval(`document.querySelector('.island .conn').hidden`), true);
      await shot("1-pair");
      assert.deepEqual(b.logs.filter(noise), []);
    });

    await t.test("layout: no horizontal scroll and 44px touch targets on small and large phones", async () => {
      for (const w of [320, 360, 390, 430]) {
        await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: 800, deviceScaleFactor: 2, mobile: true });
        await sleep(60);
        const r = await b.eval(`({sw: document.documentElement.scrollWidth, iw: innerWidth})`);
        assert.ok(r.sw <= r.iw, `overflow at ${w}: ${r.sw} > ${r.iw}`);
        const small = await b.eval(`[...document.querySelectorAll('button, input, textarea, a, [role=tab]')].filter(e=>e.offsetParent!==null).map(e=>{return [e.className+':'+(e.textContent||e.placeholder||e.getAttribute('aria-label')||'').trim().slice(0,20), e.offsetWidth, e.offsetHeight]}).filter(([n,w,h])=>h<44||w<44)`);
        assert.deepEqual(small, [], `targets under 44px at ${w}`);
      }
      await b.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    });

    await t.test("pairing link opens the confirm step with the PC fingerprint, nothing is sent until the user taps", async () => {
      await b.goto(gw.pairLink());
      await b.waitFor("document.documentElement.dataset.ready === '1'");
      await b.waitFor(`document.querySelector('.pair .fp')`);
      const fpText = await b.eval(`document.querySelector('.pair .fp').textContent`);
      assert.equal(fpText.replace(/-/g, ""), gw.fp.slice(0, 12).toUpperCase());
      assert.equal(await b.eval(`location.pathname + location.hash.slice(0, 8)`), "/#/pair?s", "the QR path /pair is moved onto the app route, fragment only");
      assert.equal(gw.state.log.filter((l) => l.startsWith("POST /pair")).length, 0);
      await shot("2-confirm");
    });

    let deviceId;
    await t.test("pair: approve on the PC side, identity saved with a non-extractable key, socket connects", async () => {
      await b.eval(`(()=>{const i=document.querySelector('input[aria-label="Phone name"]'); i.value='Test phone'; })()`);
      await click("Pair this phone");
      await b.waitFor(`document.querySelector('.pair .card .fp')`);
      const shownFp = (await b.eval(`document.querySelector('.pair .card .fp').textContent`));
      assert.match(shownFp, /^[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$/, "same dashed form the PC shows");
      await shot("3-approve");
      for (let i = 0; i < 100 && !gw.state.pending.size; i++) await sleep(20);
      const pend = [...gw.state.pending.values()][0];
      assert.equal(pend.name, "Test phone");
      gw.approve(gw.pendingIds()[0]);
      await b.waitFor(`window.Nimbus && window.Nimbus.conn === 'open'`, 10000);
      deviceId = pend.id;
      assert.ok(gw.state.devices.has(deviceId));
      assert.equal(await b.eval(`location.hash`), "#/home");
      const key = await b.eval(`(async()=>{const C=await import('./crypto.js'); const i=await C.loadIdentity(); let ex=true; try{await crypto.subtle.exportKey('pkcs8', i.privateKey)}catch{ex=false}; return {extractable:i.privateKey.extractable, exportable:ex, id:i.id, hasPrivJwk: 'd' in i}})()`);
      assert.deepEqual(key, { extractable: false, exportable: false, id: deviceId, hasPrivJwk: false });
      assert.equal(await b.eval(`JSON.stringify(Object.keys(localStorage).filter(k=>/key|secret|priv|token/i.test(k)))`), "[]", "no secrets in localStorage");
      assert.equal(await b.eval(`document.getElementById('island-host').hidden`), true, "Home has its own status header");
      await shot("4-connected");
    });

    await t.test("PC frames drive the Home header and feed", async () => {
      const head = () => b.eval(`document.querySelector('.np-island-label')?.textContent`);
      gw.broadcast({ t: "state", state: "listening" });
      await b.waitFor(`document.querySelector('.np-island-label')?.textContent==='Listening…'`);
      gw.broadcast({ t: "state", state: "thinking" });
      await b.waitFor(`document.querySelector('.np-island-label')?.textContent==='Thinking…'`);
      gw.broadcast({ t: "state", state: "acting" });
      gw.broadcast({ t: "task_start", task: 1, text: "check my mail" });
      gw.broadcast({ t: "step", n: 1, title: "Opening the mail app", status: "done" });
      gw.broadcast({ t: "step", n: 2, title: "Reading new messages", status: "running" });
      await b.waitFor(`document.querySelector('.np-thread')?.textContent.includes('Reading new messages')`);
      assert.equal(await head(), "Working…");
      await shot("5-working");
      gw.broadcast({ t: "say", text: "<img src=x onerror=window.__xss=1> You have 3 new messages." });
      await b.waitFor(`document.querySelector('.np-thread').textContent.includes('3 new messages')`);
      assert.equal(await b.eval(`window.__xss`), undefined, "reply text is never parsed as HTML");
      gw.broadcast({ t: "state", state: "done" });
      await b.waitFor(`document.querySelector('.np-island-label')?.textContent==='Done'`);
      await shot("6-done");
      gw.broadcast({ t: "state", state: "idle" });
    });

    await t.test("other tabs show the shell island, driven by the same frames", async () => {
      await b.eval(`Nimbus.navigate('more')`);
      await b.waitFor(`document.getElementById('island-host').hidden === false`);
      gw.broadcast({ t: "state", state: "listening" });
      await b.waitFor(`document.querySelector('.island .line').textContent==='Listening…'`);
      assert.equal(await b.eval(`document.querySelector('.orb').dataset.state`), "listening");
      gw.broadcast({ t: "state", phase: "acting" }); // the PC's own spelling (phase) is understood too
      gw.broadcast({ t: "step", n: 3, title: "Searching flights", status: "running" });
      await b.waitFor(`document.querySelector('.island .sub').textContent==='Searching flights'`);
      assert.equal(await b.eval(`document.querySelector('.island').dataset.state`), "acting");
      await shot("6b-more");
      gw.broadcast({ t: "state", state: "error" });
      await b.waitFor(`document.querySelector('.island .line').textContent==='Something went wrong'`);
      gw.broadcast({ t: "state", state: "idle" });
      await b.eval(`Nimbus.navigate('home')`);
    });

    await t.test("typing sends a task frame over the socket", async () => {
      await b.eval(`(()=>{const c=document.querySelector('.np-input'); c.value='open my calendar'; c.dispatchEvent(new Event('input'))})()`);
      await b.eval(`document.querySelector('.np-send').click()`);
      const client = () => [...gw.state.sockets].at(-1);
      for (let i = 0; i < 100 && !client().got.some((m) => m.t === "task"); i++) await sleep(20);
      assert.equal(client().got.find((m) => m.t === "task").text, "open my calendar");
    });

    await t.test("extension points: a module registers a tab and a sheet; back closes the sheet first", async () => {
      await b.eval(`(()=>{const N=window.Nimbus;
        N.registerTab({id:'demo',label:'Demo',icon:'bolt',order:50,mount(el){el.textContent='demo tab'}});
        N.registerSheet({id:'demo',title:'Demo sheet',mount(el,props){el.textContent='hello '+props.who}});
      })()`);
      await b.waitFor(`document.querySelector('#tabbar .tab[aria-label=Demo]')`);
      assert.equal(await b.eval(`document.getElementById('tabbar').hidden`), false);
      const labels = await b.eval(`[...document.querySelectorAll('#tabbar .tab')].map(t=>t.getAttribute('aria-label'))`);
      for (const want of ["Home", "Talk", "Screen", "More", "Demo"]) assert.ok(labels.includes(want), want + " in " + labels);
      await b.eval(`document.querySelector('#tabbar .tab[aria-label=Demo]').click()`);
      await b.waitFor(`location.hash==='#/demo' && document.querySelector('.tab-panel:not([hidden])').textContent==='demo tab'`);
      assert.equal(await b.eval(`document.querySelector('#tabbar .tab[aria-selected=true]').getAttribute('aria-label')`), "Demo");
      await b.eval(`Nimbus.openSheet('demo',{who:'there'})`);
      await b.waitFor(`document.getElementById('sheets').classList.contains('open')`);
      assert.match(await b.eval(`document.querySelector('.sheet').textContent`), /hello there/);
      await shot("7-sheet");
      await b.eval(`history.back()`);
      await b.waitFor(`!document.getElementById('sheets').classList.contains('open')`);
      assert.equal(await b.eval(`location.hash`), "#/demo", "back closed the sheet, not the tab");
      await b.eval(`Nimbus.setBadge('demo', 3)`);
      assert.equal(await b.eval(`document.querySelector('#tabbar .badge').textContent`), "3");
    });

    await t.test("reduced motion removes animation loops", async () => {
      await b.setMedia([{ name: "prefers-reduced-motion", value: "reduce" }]);
      await sleep(50);
      const d = await b.eval(`parseFloat(getComputedStyle(document.querySelector('.orb .face')).animationDuration)`);
      assert.ok(d < 0.01, "animation duration " + d);
      await b.setMedia([{ name: "prefers-reduced-motion", value: "no-preference" }]);
    });

    await t.test("reload keeps the pairing and resumes with last_seq", async () => {
      await sleep(400); // last_seq debounce
      await b.goto(gw.origin + "/");
      await b.waitFor(`document.documentElement.dataset.ready==='1' && window.Nimbus.conn==='open'`, 10000);
      const client = [...gw.state.sockets].at(-1);
      for (let i = 0; i < 100 && !client.got.length; i++) await sleep(20);
      assert.ok(client.got[0].last_seq > 0, "auth frame carries the saved last_seq");
    });

    await t.test("PC goes away: island says so, then recovers on its own", async () => {
      gw.state.down = true;          // the PC refuses new connections until we say otherwise
      gw.dropSockets();
      await b.waitFor(`window.Nimbus.conn==='offline'`, 5000);
      await b.eval(`Nimbus.navigate('more')`);
      await b.waitFor(`document.querySelector('.island .line').textContent==='PC not reachable'`, 5000);
      assert.match(await sub(), /Trying again/);
      await shot("8-offline");
      gw.state.down = false;
      await b.waitFor(`window.Nimbus.conn==='open'`, 20000);
    });

    await t.test("revoke from the PC returns the phone to pairing and wipes the key", async () => {
      gw.revoke(deviceId);
      await b.waitFor(`document.querySelector('.pair')&&!document.querySelector('.pair').hidden && document.querySelector('.pair').textContent.includes('Removed from your PC')`, 8000);
      assert.equal(await b.eval(`(async()=>{const C=await import('./crypto.js'); return await C.loadIdentity()})()`), null);
      await shot("9-revoked");
    });

    assert.deepEqual(b.logs.filter(noise), [], "no console errors or exceptions during the whole run");
  } finally { await b.close(); gw.close(); }
});
