/* Nimbus phone: status language and island-style header.
 *
 * Same words and motion rules as the bar: Listening… (cyan), Thinking… and
 * Working… (violet, spinning arc), done (cyan tick), errors (danger).
 * describe() is pure and unit-tested; createStatusView() paints it.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory()
  else { root.NimbusPhone = root.NimbusPhone || {}; root.NimbusPhone.status = factory() }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict'

  const DONE_HOLD_MS = 3500

  // tone -> css custom property suffix; anim -> class on the orb
  function describe(state, opts) {
    opts = opts || {}
    const conn = opts.conn || 'online'
    if (conn === 'waiting') return { key: 'waiting', label: 'Waiting for PC…', sub: opts.pending ? 'Your task will send when it connects' : 'Connecting to your PC', tone: 'dim', anim: 'none' }
    if (conn === 'unreachable') return { key: 'unreachable', label: 'PC not reachable', sub: 'Is it on, and is Tailscale connected?', tone: 'danger', anim: 'none' }
    const step = opts.step ? String(opts.step) : ''
    switch (state) {
      case 'listening': return { key: 'listening', label: 'Listening…', sub: '', tone: 'cyan', anim: 'swell' }
      case 'thinking': return { key: 'thinking', label: 'Thinking…', sub: step, tone: 'violet', anim: 'spin' }
      case 'acting': return { key: 'acting', label: 'Working…', sub: step, tone: 'violet', anim: 'spin' }
      case 'done': return { key: 'done', label: 'Done', sub: '', tone: 'cyan', anim: 'pop' }
      case 'error': return { key: 'error', label: 'Something went wrong', sub: 'Try again', tone: 'danger', anim: 'none' }
      default: return { key: 'idle', label: 'Ready', sub: 'Ask Nimbus anything', tone: 'dim', anim: 'breathe' }
    }
  }

  const isBusy = state => state === 'thinking' || state === 'acting'

  const SVG = 'http://www.w3.org/2000/svg'
  function svg(tag, attrs) {
    const el = document.createElementNS(SVG, tag)
    for (const k in attrs) el.setAttribute(k, attrs[k])
    return el
  }

  // Builds the header into `host`. Returns {set, destroy, el}.
  function createStatusView(host, opts) {
    opts = opts || {}
    const setT = opts.setTimeout || setTimeout, clearT = opts.clearTimeout || clearTimeout
    const doc = host.ownerDocument || document
    const mk = (cls, tag) => { const e = doc.createElement(tag || 'div'); e.className = cls; return e }

    const island = mk('np-island')
    island.setAttribute('role', 'status')
    island.setAttribute('aria-live', 'polite')
    const orb = mk('np-orb')
    const art = svg('svg', { viewBox: '0 0 44 44', 'aria-hidden': 'true' })
    art.appendChild(svg('circle', { class: 'np-orb-face', cx: 22, cy: 22, r: 21 }))
    art.appendChild(svg('circle', { class: 'np-orb-ring', cx: 22, cy: 22, r: 21 }))
    art.appendChild(svg('circle', { class: 'np-orb-arc', cx: 22, cy: 22, r: 20, pathLength: 100 }))
    art.appendChild(svg('circle', { class: 'np-orb-swell', cx: 22, cy: 22, r: 20 }))
    // sparkle (idle/busy) and tick (done) glyphs, both drawn, shown by css
    art.appendChild(svg('path', { class: 'np-orb-spark', d: 'M22 12 L24.6 19.4 L32 22 L24.6 24.6 L22 32 L19.4 24.6 L12 22 L19.4 19.4 Z' }))
    art.appendChild(svg('path', { class: 'np-orb-tick', d: 'M14.5 22.5 L19.5 27.5 L29.5 16.5' }))
    art.appendChild(svg('path', { class: 'np-orb-bang', d: 'M22 13.5 L22 24 M22 29.5 L22 29.6' }))
    orb.appendChild(art)
    const text = mk('np-island-text')
    const label = mk('np-island-label'), sub = mk('np-island-sub')
    text.append(label, sub)
    const slot = mk('np-island-actions')
    island.append(orb, text, slot)
    host.appendChild(island)

    let state = 'idle', conn = 'online', step = '', pending = false, timer = null, shown = null
    function paint() {
      const eff = shown || state
      const d = describe(eff, { conn, step, pending })
      island.dataset.state = d.key
      island.dataset.tone = d.tone
      island.dataset.anim = d.anim
      if (label.textContent !== d.label) label.textContent = d.label
      if (sub.textContent !== d.sub) sub.textContent = d.sub
      sub.hidden = !d.sub
    }
    function set(next) {
      if (next.conn !== undefined) conn = next.conn
      if (next.step !== undefined) step = next.step || ''
      if (next.pending !== undefined) pending = !!next.pending
      if (next.state !== undefined && next.state !== state) {
        state = next.state
        if (timer) { clearT(timer); timer = null }
        shown = null
        // done is a moment, not a place: fall back to idle like the bar's orb does
        if (state === 'done') timer = setT(() => { timer = null; state = 'idle'; shown = null; paint() }, opts.doneHoldMs || DONE_HOLD_MS)
      }
      paint()
    }
    paint()
    return { el: island, actions: slot, set, get state() { return state }, destroy() { if (timer) clearT(timer); island.remove() } }
  }

  return { DONE_HOLD_MS, describe, isBusy, createStatusView }
})
