// Node test for the loop router with a fake chrome API.
const assert = require('assert');
const path = require('path');
const { createLoopRouter } = require(path.join(__dirname, '..', 'extension', 'loops', 'router.js'));

const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));
function ev() { const fns = []; return { addListener: (f) => fns.push(f), removeListener: (f) => { const i = fns.indexOf(f); if (i >= 0) fns.splice(i, 1); }, fire: (...a) => fns.slice().forEach((f) => f(...a)), fns }; }

function makeChrome(opts = {}) {
  const pages = {};   // tabId -> {loops:{}, hasEngine}
  const c = {
    calls: [], injects: [], reloads: [], stored: opts.stored || {},
    activeTab: 'active' in opts ? opts.active : 7,
    tabs: {
      onRemoved: ev(), onUpdated: ev(), onActivated: ev(),
      get: async (id) => { if (c.dead && c.dead.has(id)) throw new Error('No tab'); return { id }; },
      query: async () => (c.activeTab ? [{ id: c.activeTab }] : []),
      reload: async (id) => { c.reloads.push(id); setTimeout(() => { c.tabs.onUpdated.fire(id, { status: 'loading' }); c.tabs.onUpdated.fire(id, { status: 'complete' }); }, 1); },
    },
    runtime: { onMessage: ev() },
    webNavigation: opts.noWebNav ? undefined : { onCompleted: ev() },
    storage: opts.noStorage ? undefined : { session: { get: async (k) => ({ [k]: c.stored[k] }), set: async (o) => { Object.assign(c.stored, o); } } },
    page(id) { return pages[id] = pages[id] || { loops: {}, starts: 0 }; },
    scripting: {
      executeScript: async (o) => {
        const id = o.target.tabId;
        if (c.dead && c.dead.has(id)) throw new Error('No tab');
        if (o.files) { c.injects.push({ id, files: o.files }); c.page(id).hasEngine = true; return []; }
        if (o.func.__inject) { c.injects.push({ id, fn: o.func.__inject }); c.page(id).hasEngine = true; return []; }
        const p = c.page(id);
        c.calls.push({ id, fn: o.func.name, args: o.args });
        globalThis.window = { __nimbus: p.hasEngine ? {
          start: (i, k, pa, m) => { p.starts++; p.loops[i] = { id: i, kind: k, paused: false, params: pa, maxMs: m }; return true; },
          set: (i, patch) => { const l = p.loops[i]; if (!l) return false; if ('paused' in patch) l.paused = patch.paused; return true; },
          stop: (i) => { const had = !!p.loops[i]; delete p.loops[i]; return had; },
          list: () => Object.values(p.loops),
        } : undefined };
        globalThis.document = { body: { innerText: c.docText || 'nothing yet' }, querySelector: () => null };
        try { return [{ result: o.func(...(o.args || [])) }]; } finally { delete globalThis.window; delete globalThis.document; }
      },
    },
  };
  return c;
}
const withGlobals = () => {
  globalThis.ensureEngine = function ensureEngine() {}; globalThis.ensureEngine.__inject = 'engine';
  globalThis.installKinds = function installKinds() {}; globalThis.installKinds.__inject = 'kinds';
};
const mk = (opts, ropts) => { const c = makeChrome(opts); const sent = []; const r = createLoopRouter(c, (f) => sent.push(f), ropts); return { c, sent, r }; };
const loopFrames = (s) => s.filter((f) => f.loop).map((f) => f.loop);

(async () => {
  withGlobals();

  // pinning: default tab is the active tab at start, later calls never re-query
  { const { c, r } = mk({ active: 7 });
    const a = await r.handleOp('loop_start', { id: 's1', kind: 'scroll', params: { speed: 0.5 }, maxMs: 1000 });
    assert.strictEqual(a.tab, 7); assert.strictEqual(a.state, 'running');
    c.activeTab = 99;   // the user switches tabs
    await r.handleOp('loop_set', { id: 's1', patch: { speed: 2 } });
    await r.handleOp('loop_stop', { id: 's1' });
    assert.ok(c.calls.every((x) => x.id === 7), 'every page call hits the pinned tab');
    const b = await r.handleOp('loop_start', { id: 's2', kind: 'scroll', tab: 12 });
    assert.strictEqual(b.tab, 12);
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops.map((l) => [l.id, l.tab]), [['s2', 12]]);
  }
  // no active tab
  { const { r } = mk({ active: 0 }); await assert.rejects(r.handleOp('loop_start', { id: 'x', kind: 'scroll' }), /no active tab/); }

  // injection happens once per tab, again after a navigation
  { const { c, r } = mk();
    await r.handleOp('loop_start', { id: 'a', kind: 'scroll', tab: 3 });
    await r.handleOp('loop_start', { id: 'b', kind: 'skip_ads', tab: 3 });
    assert.deepStrictEqual(c.injects.map((i) => i.fn), ['engine', 'kinds'], 'engine+kinds injected once');
    await r.handleOp('loop_start', { id: 'c', kind: 'scroll', tab: 4 });
    assert.strictEqual(c.injects.length, 4);
    c.tabs.onUpdated.fire(3, { status: 'loading' });   // page navigated: the scroll/skip_ads loops are gone
    await r.handleOp('loop_start', { id: 'd', kind: 'scroll', tab: 3 });
    assert.strictEqual(c.injects.length, 6, 're-injected after navigation');
  }
  // fallback to files when the globals are missing
  { delete globalThis.ensureEngine; const { c, r } = mk();
    await r.handleOp('loop_start', { id: 'a', kind: 'scroll', tab: 3 });
    assert.deepStrictEqual(c.injects[0].files, ['loops/engine.js', 'loops/kinds.js']);
    withGlobals(); }

  // set latency path: one executeScript, fast
  { const { c, r } = mk();
    await r.handleOp('loop_start', { id: 's', kind: 'scroll', tab: 3 });
    const n = c.calls.length; const t0 = process.hrtime.bigint();
    const res = await r.handleOp('loop_set', { id: 's', patch: { paused: true } });
    const ms = Number(process.hrtime.bigint() - t0) / 1e6;
    assert.strictEqual(c.calls.length - n, 1); assert.strictEqual(c.calls[n].fn, 'pageSet');
    assert.ok(ms < 20, 'set took ' + ms); assert.strictEqual(res.state, 'paused');
    assert.strictEqual(c.page(3).loops.s.paused, true);
    await assert.rejects(r.handleOp('loop_set', { id: 'nope', patch: {} }), /no such loop/);
  }
  // start failure leaves no ghost
  { const { c, r } = mk(); c.page(3);   // engine missing and inject does nothing -> start returns false
    c.scripting.executeScript = async (o) => o.files || (o.func && o.func.__inject) ? [] : [{ result: false }];
    await assert.rejects(r.handleOp('loop_start', { id: 'z', kind: 'scroll', tab: 3 }), /could not start/);
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops, []); }

  // event forwarding
  { const { c, r, sent } = mk();
    await r.handleOp('loop_start', { id: 's', kind: 'scroll', tab: 3 });
    c.runtime.onMessage.fire({ nimbusLoop: { id: 's', type: 'tick', stats: { px: 5 } } }, { tab: { id: 3 } });
    c.runtime.onMessage.fire({ nimbusLoop: { id: 's', type: 'tick', stats: { px: 9 } } }, { tab: { id: 55 } });   // stale tab: dropped
    c.runtime.onMessage.fire({ other: 1 }, {});
    assert.deepStrictEqual(loopFrames(sent), [{ id: 's', type: 'tick', why: undefined, stats: { px: 5 } }]);
    c.runtime.onMessage.fire({ nimbusLoop: { id: 's', type: 'takeover', why: 'wheel' } }, { tab: { id: 3 } });
    assert.strictEqual(loopFrames(sent).pop().type, 'takeover');
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops, [], 'takeover forgets the loop');
  }
  // tab removal + switch-away (only with stopOnSwitch)
  { const { c, r, sent } = mk();
    await r.handleOp('loop_start', { id: 'a', kind: 'scroll', tab: 3, params: { stopOnSwitch: true } });
    await r.handleOp('loop_start', { id: 'b', kind: 'skip_ads', tab: 3 });
    c.tabs.onActivated.fire({ tabId: 9 }); c.tabs.onActivated.fire({ tabId: 8 });
    assert.deepStrictEqual(loopFrames(sent), [{ id: 'a', type: 'hidden', why: 'switched away' }], 'once, and only for a');
    c.tabs.onActivated.fire({ tabId: 3 }); c.tabs.onActivated.fire({ tabId: 9 });
    assert.strictEqual(loopFrames(sent).length, 2);
    c.tabs.onRemoved.fire(3);
    const fr = loopFrames(sent).slice(2);
    assert.deepStrictEqual(fr.map((f) => [f.id, f.type, f.why]).sort(), [['a', 'ended', 'tab closed'], ['b', 'ended', 'tab closed']]);
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops, []);
  }
  // non-rearmable loop ends on navigation; rearmable is re-injected and restarted with the remaining time
  { let t = 1000; const { c, r, sent } = mk({}, { now: () => t });
    await r.handleOp('loop_start', { id: 'sc', kind: 'scroll', tab: 3 });
    await r.handleOp('loop_start', { id: 'cl', kind: 'click_every', tab: 3, params: { every_s: 10 }, maxMs: 60000 });
    t = 21000;
    c.page(3).loops = {}; c.page(3).hasEngine = false;   // the page was replaced
    c.tabs.onUpdated.fire(3, { status: 'loading' });
    assert.deepStrictEqual(loopFrames(sent).map((f) => [f.id, f.type, f.why]), [['sc', 'ended', 'the page changed']]);
    c.tabs.onUpdated.fire(3, { status: 'complete' });
    c.webNavigation.onCompleted.fire({ tabId: 3, frameId: 0 });   // both signals: re-armed once
    c.webNavigation.onCompleted.fire({ tabId: 3, frameId: 4 });
    await tick(5);
    const starts = c.calls.filter((x) => x.fn === 'pageStart' && x.args[0] === 'cl');
    assert.strictEqual(starts.length, 2); assert.strictEqual(starts[1].args[3], 40000, 'remaining time carried over');
    assert.ok(c.page(3).loops.cl && c.page(3).hasEngine);
    assert.strictEqual(loopFrames(sent).filter((f) => f.type === 'rearmed').length, 1);
  }
  // refresh runs in the worker, survives its own reloads, and stops on match
  { const { c, r, sent } = mk({}, {});
    await r.handleOp('loop_start', { id: 'rf', kind: 'refresh', tab: 3, params: { every_ms: 60, until: { text: 'x' } } });
    await tick(250);
    assert.ok(c.reloads.length >= 2, 'reloads ' + c.reloads.length);
    assert.ok(loopFrames(sent).some((f) => f.type === 'tick' && f.stats.reloads >= 1));
    assert.strictEqual(c.injects.length, 0, 'no injection for worker kinds');
    c.page(3).hasEngine = true;
    await r.handleOp('loop_set', { id: 'rf', patch: { paused: true } }); const n = c.reloads.length; await tick(200);
    assert.strictEqual(c.reloads.length, n, 'paused refresh does not reload');
    await r.handleOp('loop_stop', { id: 'rf', why: 'x' });
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops, []);
  }
  // live adjust of a worker refresh: a long wait is replaced at once, and stop does not wait for a frozen tab
  { const { c, r } = mk({}, {});
    await r.handleOp('loop_start', { id: 'lv', kind: 'refresh', tab: 3, params: { every_ms: 60000 } });
    await tick(120); assert.strictEqual(c.reloads.length, 0, 'long wait, nothing yet');
    await r.handleOp('loop_set', { id: 'lv', patch: { every_ms: 60 } });
    await tick(250); assert.ok(c.reloads.length >= 1, 'new period applied immediately, reloads ' + c.reloads.length);
    await r.handleOp('loop_stop', { id: 'lv' });
  }
  { const { c, r } = mk({}, {});
    await r.handleOp('loop_start', { id: 'f1', kind: 'scroll', tab: 3 });
    await r.handleOp('loop_start', { id: 'f2', kind: 'scroll', tab: 4 });
    const real = c.scripting.executeScript;
    const stopped = [];
    c.scripting.executeScript = async (o) => {
      if (o.func && o.func.name === 'pageStop') { if (o.target.tabId === 3) return new Promise(() => {}); stopped.push(o.target.tabId); }
      return real(o);
    };
    const t0 = Date.now(); let done = false;
    r.handleOp('loop_stop', { id: 'all' }).then(() => { done = true; });
    await tick(50);
    assert.deepStrictEqual(stopped, [4], 'the healthy tab is stopped while the frozen one hangs');
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops, [], 'forgotten at once');
    await tick(1700); assert.ok(done && Date.now() - t0 < 3000, 'a frozen tab only costs its own deadline');
  }
  // refresh until: stops itself when the text shows up
  { const { c, r, sent } = mk();
    c.docText = 'Build finished';
    await r.handleOp('loop_start', { id: 'u', kind: 'refresh', tab: 3, params: { every_ms: 50, until: { text: 'finished' } } });
    await tick(200);
    assert.ok(loopFrames(sent).some((f) => f.type === 'match'));
    assert.ok(loopFrames(sent).some((f) => f.type === 'ended' && f.why === 'found it'));
    assert.deepStrictEqual((await r.handleOp('loop_list')).loops, []);
  }
  // persistence + restore after a worker restart; no storage falls back to memory
  { const a = mk(); await a.r.handleOp('loop_start', { id: 's', kind: 'scroll', tab: 3, params: { speed: 1 }, maxMs: 5000 });
    assert.strictEqual(a.c.stored.nimbusLoops.s.tab, 3);
    const b = mk({ stored: a.c.stored }); await b.r.ready;
    assert.deepStrictEqual((await b.r.handleOp('loop_list')).loops.map((l) => l.id), ['s'], 'restored');
    const c2 = mk({ stored: a.c.stored }); c2.c.dead = new Set([3]); await c2.r.ready;
    assert.deepStrictEqual(loopFrames(c2.sent), [{ id: 's', type: 'ended', why: 'tab closed', stats: undefined }].map((f) => ({ id: f.id, type: f.type, why: f.why })), 'dead tab dropped on restore');
    const m = mk({ noStorage: true }); await m.r.handleOp('loop_start', { id: 'q', kind: 'scroll', tab: 3 });
    assert.strictEqual((await m.r.handleOp('loop_list')).loops.length, 1); }

  // hello reconcile: lost loops are reported ended, live ones listed; heartbeat does the same
  { const { c, r, sent } = mk();
    await r.handleOp('loop_start', { id: 'a', kind: 'scroll', tab: 3 });
    await r.handleOp('loop_start', { id: 'b', kind: 'scroll', tab: 4 });
    await r.handleOp('loop_start', { id: 'g', kind: 'scroll', tab: 5 });
    await r.handleOp('loop_start', { id: 'w', kind: 'watch_page', tab: 6, params: { text: 'done' } });
    delete c.page(4).loops.b;                          // the page lost b
    c.dead = new Set([5]);                             // tab 5 is gone
    delete c.page(6).loops.w; c.page(6).hasEngine = false;   // watch lost its page: re-armable
    await r.sendHello();
    const hello = sent.filter((f) => f.loops).pop();
    assert.deepStrictEqual(hello.loops.map((l) => l.id).sort(), ['a', 'w']);
    assert.deepStrictEqual(loopFrames(sent).map((f) => [f.id, f.why]).sort(), [['b', 'the page lost it'], ['g', 'tab closed']]);
    assert.ok(c.page(6).loops.w, 'watch re-armed');
    delete c.page(3).loops.a;
    assert.strictEqual(await r.heartbeat(), 1);   // a lost and not re-armable, w alive
  }
  console.log('loops_router ok');
})().catch((e) => { console.error(e); process.exit(1); });
