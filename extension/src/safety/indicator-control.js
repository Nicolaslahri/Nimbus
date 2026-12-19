// Background side of the "Nimbus is controlling this tab" banner: injects src/content/indicator.js on demand
// (top frame only) and drives it. All calls are best effort; pages that refuse scripts simply get no banner.

const FILE = 'src/content/indicator.js';
const call = (m, a) => {
  const ind = globalThis.__nimbus && globalThis.__nimbus.indicator;
  return ind ? (ind[m](a), 'ok') : 'missing';
};

export function createIndicator({ scripting, tabs } = {}) {
  const sc = () => scripting || globalThis.chrome?.scripting;
  const shown = new Set();

  async function run(tabId, m, a) {
    const s = sc();
    if (!s || tabId == null) return false;
    const target = { tabId, frameIds: [0] };
    try {
      let [r] = await s.executeScript({ target, func: call, args: [m, a ?? null] });
      if (r?.result === 'missing') {
        if (m === 'hide') return true; // nothing to hide
        await s.executeScript({ target, files: [FILE] });
        [r] = await s.executeScript({ target, func: call, args: [m, a ?? null] });
      }
      return r?.result === 'ok';
    } catch {
      return false; // restricted page, tab gone, or no host permission
    }
  }

  return {
    async show(tabId, opts) { const ok = await run(tabId, 'show', opts); if (ok) shown.add(tabId); return ok; },
    async hide(tabId) { shown.delete(tabId); return run(tabId, 'hide'); },
    async ask(tabId, opts) { const ok = await run(tabId, 'ask', opts); if (ok) shown.add(tabId); return ok; },
    async hideAll() {
      const ids = [...shown];
      shown.clear();
      await Promise.all(ids.map((id) => run(id, 'hide')));
    },
    forget(tabId) { shown.delete(tabId); },
    get tabs() { return [...shown]; },
  };
}
