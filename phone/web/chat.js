/* Nimbus phone: chat screen (composer, live step feed, task list, outbox).
 *
 *   const app = NimbusPhone.chat.mount(rootEl, { transport })
 *   transport.send(frame) -> bool   (true when handed to an open socket)
 *   transport.reconnect()           (optional, wired to "Try again")
 *   app.onFrame(frame)              feed every server frame here (live or replayed)
 *   app.onConnection('open'|'connecting'|'closed')
 *   app.feed.lastSeq                send this as last_seq when resuming
 *   app.slots.composerLeft          empty element for the mic button
 * All event text is inserted with textContent, never as HTML.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./feed.js'), require('./status.js'))
  else { root.NimbusPhone = root.NimbusPhone || {}; root.NimbusPhone.chat = factory(root.NimbusPhone.feed, root.NimbusPhone.status) }
})(typeof self !== 'undefined' ? self : this, function (Feed, Status) {
  'use strict'

  const ICONS = {
    send: '<path d="M12 19V5M5.5 11.5 12 5l6.5 6.5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>',
    stop: '<rect x="7" y="7" width="10" height="10" rx="2.5" fill="currentColor"/>',
    tasks: '<path d="M5 7h14M5 12h14M5 17h9" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    close: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    copy: '<rect x="9" y="9" width="10" height="11" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M6 15V6.5A2.5 2.5 0 0 1 8.5 4H15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    chevron: '<path d="M7 10l5 5 5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  }
  const GLYPH = { running: '◌', done: '✓', failed: '×', skipped: '–' }

  function fmtTime(ms) {
    const d = new Date(ms); let h = d.getHours(); const m = d.getMinutes()
    const ap = h >= 12 ? 'PM' : 'AM'; h = h % 12 || 12
    return h + ':' + (m < 10 ? '0' : '') + m + ' ' + ap
  }

  function mount(rootEl, opts) {
    opts = opts || {}
    const doc = rootEl.ownerDocument
    const now = opts.now || Date.now
    const transport = opts.transport || { send: () => false }
    const setI = opts.setInterval || setInterval, clearI = opts.clearInterval || clearInterval
    const raf = opts.raf || (typeof requestAnimationFrame === 'function' ? requestAnimationFrame : fn => setTimeout(fn, 0))
    const reduced = () => !!(doc.defaultView && doc.defaultView.matchMedia && doc.defaultView.matchMedia('(prefers-reduced-motion: reduce)').matches)

    const feed = opts.feed || Feed.createFeed({ now })
    const outbox = opts.outbox || Feed.createOutbox({ now, storage: opts.storage || null })
    const link = Feed.createLink({ now })

    const el = (cls, tag, txt) => { const e = doc.createElement(tag || 'div'); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e }
    const icon = name => { const w = el('np-ico', 'span'); w.setAttribute('aria-hidden', 'true'); w.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22">' + ICONS[name] + '</svg>'; return w }
    const btn = (cls, label, ic, txt) => {
      const b = el('np-btn ' + cls, 'button', txt); b.type = 'button'
      if (label) b.setAttribute('aria-label', label)
      if (ic) b.prepend(icon(ic))
      return b
    }

    // ---- skeleton
    rootEl.classList.add('np-app')
    rootEl.textContent = ''
    const header = el('np-header', 'header')
    const status = Status.createStatusView(header, { setTimeout: opts.setTimeout, clearTimeout: opts.clearTimeout, doneHoldMs: opts.doneHoldMs })
    const tasksBtn = btn('np-btn-quiet np-tasks-btn', 'Tasks', 'tasks')
    status.actions.appendChild(tasksBtn)
    const banner = el('np-banner', 'div'); banner.setAttribute('role', 'status'); banner.hidden = true
    const thread = el('np-thread', 'main'); thread.setAttribute('role', 'log'); thread.setAttribute('aria-live', 'polite'); thread.setAttribute('aria-label', 'Conversation')
    const empty = el('np-empty')
    empty.append(el('np-empty-title', 'div', 'No messages yet'), el('np-empty-sub', 'div', 'Type below to give Nimbus a task.'))
    const composer = el('np-composer', 'footer')
    const box = el('np-box')
    const left = el('np-composer-left')
    const input = el('np-input', 'textarea'); input.rows = 1; input.placeholder = 'Ask Nimbus anything…'
    input.setAttribute('enterkeyhint', 'send'); input.setAttribute('aria-label', 'Message'); input.setAttribute('autocomplete', 'off'); input.setAttribute('autocapitalize', 'sentences')
    const sendBtn = btn('np-send', 'Send', 'send')
    box.append(left, input, sendBtn); composer.appendChild(box)
    const sheet = el('np-sheet'); sheet.hidden = true
    const scrim = el('np-scrim'); const panel = el('np-sheet-panel'); panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', 'Tasks')
    sheet.append(scrim, panel)
    rootEl.append(header, banner, thread, composer, sheet)

    // ---- rendering
    const rendered = new Map()          // key -> {sig, el}
    const expanded = new Set()          // turn ids with the step list opened by hand
    let stick = true, dirty = false, highlight = null

    thread.addEventListener('scroll', () => { stick = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80 }, { passive: true })

    function stepsCard(turn, steps) {
      const running = turn.status === 'running'
      const open = running || expanded.has(turn.id)
      const card = el('np-steps' + (open ? ' open' : ''))
      const head = btn('np-steps-head', null, null)
      head.setAttribute('aria-expanded', String(open))
      const failed = steps.some(s => s.status === 'failed')
      const title = running ? 'Working…' : (failed ? 'Stopped' : 'Done') + '  ·  ' + steps.length + (steps.length === 1 ? ' step' : ' steps')
      head.append(el('np-steps-title' + (failed && !running ? ' bad' : ''), 'span', title))
      if (!running) { const ch = icon('chevron'); ch.classList.add('np-chev'); head.appendChild(ch) }
      if (!running) head.addEventListener('click', () => { expanded.has(turn.id) ? expanded.delete(turn.id) : expanded.add(turn.id); render() })
      else head.disabled = true
      card.appendChild(head)
      if (open) {
        const list = el('np-step-list', 'ol')
        steps.forEach(s => {
          const li = el('np-step ' + s.status, 'li')
          const g = el('np-step-glyph', 'span', GLYPH[s.status] || GLYPH.running); g.setAttribute('aria-hidden', 'true')
          li.append(g, el('np-step-title', 'span', s.title))
          li.setAttribute('aria-label', s.title + ', ' + s.status)
          list.appendChild(li)
        })
        card.appendChild(list)
      }
      return card
    }

    function answerCard(it) {
      const card = el('np-answer' + (it.tone ? ' tone-' + it.tone.replace(/[^a-z]/g, '') : ''))
      const head = el('np-answer-head')
      head.appendChild(el('np-answer-title', 'span', it.title || 'Answer'))
      if (it.text) {
        const cp = btn('np-btn-quiet np-copy', 'Copy answer', 'copy')
        cp.addEventListener('click', () => {
          const done = () => { cp.classList.add('copied'); setTimeout(() => cp.classList.remove('copied'), 1500) }
          try { (doc.defaultView.navigator.clipboard.writeText(it.text)).then(done, () => {}) } catch (e) { /* no clipboard over plain http */ }
        })
        head.appendChild(cp)
      }
      card.appendChild(head)
      if (it.text) { card.appendChild(el('np-rule')); card.appendChild(el('np-answer-body', 'div', it.text)) }
      return card
    }

    function buildTurn(t) {
      const w = el('np-turn ' + t.status); w.dataset.turn = String(t.id)
      if (t.text) w.appendChild(el('np-user', 'div', t.text))
      const steps = t.items.filter(i => i.kind === 'step')
      let placed = false
      t.items.forEach(i => {
        if (i.kind === 'step') { if (!placed) { w.appendChild(stepsCard(t, steps)); placed = true } }
        else if (i.kind === 'say') w.appendChild(el('np-say', 'p', i.text))
        else if (i.kind === 'result') w.appendChild(answerCard(i))
        else if (i.kind === 'error') { const c = el('np-error'); c.append(el('np-error-title', 'div', 'Something went wrong'), el('np-error-body', 'div', i.text)); w.appendChild(c) }
      })
      return w
    }

    function buildOutbox(i) {
      const w = el('np-turn pending ' + i.state); w.dataset.cid = i.cid
      w.appendChild(el('np-user' + (i.state === 'expired' ? ' expired' : ''), 'div', i.text))
      const meta = el('np-meta')
      if (i.state === 'expired') {
        meta.classList.add('bad')
        meta.appendChild(el('np-meta-text', 'span', 'Didn’t send  ·  PC wasn’t reachable'))
        const re = btn('np-link', null, null, 'Resend'); re.addEventListener('click', () => { outbox.resend(i.cid); flush(); render() })
        const dis = btn('np-link dim', null, null, 'Discard'); dis.addEventListener('click', () => { outbox.discard(i.cid); render() })
        meta.append(re, dis)
      } else if (i.state === 'queued') {
        meta.appendChild(el('np-meta-text', 'span', '◌  Waiting for PC'))
        const dis = btn('np-link dim', null, null, 'Cancel'); dis.addEventListener('click', () => { outbox.discard(i.cid); render() })
        meta.appendChild(dis)
      } else meta.appendChild(el('np-meta-text', 'span', 'Sending…'))
      w.appendChild(meta)
      return w
    }

    function render() {
      dirty = false
      const keep = new Set(); let prev = null
      const place = (key, sig, build) => {
        keep.add(key)
        let r = rendered.get(key)
        if (!r || r.sig !== sig) {
          const node = build()
          if (!r) node.classList.add('enter')
          if (r) r.el.replaceWith(node)
          r = { sig, el: node }; rendered.set(key, r)
        }
        const want = prev ? prev.nextSibling : thread.firstChild
        if (r.el.parentNode !== thread || want !== r.el) thread.insertBefore(r.el, want)
        prev = r.el
      }
      if (empty.parentNode !== thread) thread.appendChild(empty)
      const hasAny = feed.turns.length || outbox.items.length
      empty.hidden = !!hasAny
      prev = empty
      feed.turns.forEach(t => place('t:' + t.id, JSON.stringify([t.status, t.text, t.items, expanded.has(t.id)]), () => buildTurn(t)))
      outbox.items.forEach(i => place('o:' + i.cid, i.state + i.text, () => buildOutbox(i)))
      rendered.forEach((r, k) => { if (!keep.has(k)) { r.el.remove(); rendered.delete(k) } })
      if (stick) thread.scrollTo ? thread.scrollTo({ top: thread.scrollHeight, behavior: reduced() ? 'auto' : 'smooth' }) : (thread.scrollTop = thread.scrollHeight)
      renderChrome()
      if (!sheet.hidden) renderSheet()
    }
    const schedule = () => { if (!dirty) { dirty = true; raf(() => { if (dirty) render() }) } }

    function renderChrome() {
      const ls = link.state
      const pending = outbox.pending().length > 0
      const step = feed.currentStep()
      status.set({ state: feed.status, conn: ls, step: step ? step.title : '', pending })
      // the island already says "Waiting for PC…"; the banner is only for the dead end
      banner.hidden = ls !== 'unreachable'
      banner.dataset.state = ls
      banner.textContent = ''
      if (ls === 'unreachable') {
        const txt = el('np-banner-text')
        txt.append(el('np-banner-title', 'div', pending ? 'Your task is waiting here' : 'Nothing is being sent'), el('np-banner-sub', 'div', 'Tasks you send now wait up to 10 minutes, then you can resend.'))
        banner.appendChild(txt)
        const b = btn('np-btn-quiet np-retry', null, null, 'Try again')
        b.addEventListener('click', () => { if (transport.reconnect) transport.reconnect(); link.retry(); ensureTick(); renderChrome() })
        banner.appendChild(b)
      }
      const busy = Status.isBusy(feed.status)
      const hasText = input.value.trim().length > 0
      const stopMode = busy && !hasText && ls === 'online'
      sendBtn.classList.toggle('stop', stopMode)
      sendBtn.classList.toggle('ready', hasText)
      sendBtn.setAttribute('aria-label', stopMode ? 'Stop' : 'Send')
      sendBtn.disabled = !hasText && !stopMode
      const ic = sendBtn.querySelector('.np-ico'); const want = stopMode ? 'stop' : 'send'
      if (ic.dataset.name !== want) { ic.dataset.name = want; ic.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22">' + ICONS[want] + '</svg>' }
      box.classList.toggle('busy', busy)
      box.classList.toggle('listening', feed.status === 'listening')
    }

    function renderSheet() {
      panel.textContent = ''
      const head = el('np-sheet-head')
      head.appendChild(el('np-sheet-title', 'div', 'Tasks'))
      const x = btn('np-btn-quiet', 'Close', 'close'); x.addEventListener('click', closeSheet); head.appendChild(x)
      panel.appendChild(head)
      const rows = []
      outbox.items.slice().reverse().forEach(i => rows.push({ cid: i.cid, title: i.text, state: i.state === 'expired' ? 'failed' : 'waiting', at: i.created, note: i.state === 'expired' ? 'Didn’t send' : 'Waiting for PC' }))
      feed.turns.slice().reverse().forEach(t => {
        const say = t.items.find(i => i.kind === 'say' || i.kind === 'result')
        rows.push({ id: t.id, title: t.text || (say && (say.text || say.title)) || 'Task from your PC', state: t.status, at: t.updated,
          note: t.status === 'running' ? 'In progress' : t.status === 'done' ? 'Done' : 'Stopped' })
      })
      if (!rows.length) { panel.appendChild(el('np-sheet-empty', 'div', 'No tasks yet')); return }
      const list = el('np-task-list', 'ul')
      rows.forEach(r => {
        const li = el('', 'li'); const b = el('np-task ' + r.state, 'button'); b.type = 'button'
        const g = el('np-task-glyph', 'span', r.state === 'done' ? '✓' : r.state === 'failed' ? '×' : '◌'); g.setAttribute('aria-hidden', 'true')
        const tx = el('np-task-text'); tx.append(el('np-task-title', 'div', r.title), el('np-task-sub', 'div', r.note + '  ·  ' + fmtTime(r.at)))
        b.append(g, tx)
        b.addEventListener('click', () => { closeSheet(); jumpTo(r.id != null ? 't:' + r.id : 'o:' + r.cid) })
        li.appendChild(b); list.appendChild(li)
      })
      panel.appendChild(list)
    }
    function openSheet() { sheet.hidden = false; renderSheet(); const c = panel.querySelector('button'); c && c.focus() }
    function closeSheet() { sheet.hidden = true; tasksBtn.focus() }
    function jumpTo(key) {
      const r = rendered.get(key); if (!r) return
      stick = false
      r.el.scrollIntoView({ block: 'start', behavior: reduced() ? 'auto' : 'smooth' })
      r.el.classList.add('flash'); clearTimeout(highlight); highlight = setTimeout(() => r.el.classList.remove('flash'), 1400)
    }
    tasksBtn.addEventListener('click', openSheet)
    scrim.addEventListener('click', closeSheet)
    doc.addEventListener('keydown', onKey)
    function onKey(e) { if (e.key === 'Escape' && !sheet.hidden) closeSheet() }

    // ---- actions
    const send = frame => !!transport.send(frame)
    function flush() { return link.state === 'online' ? outbox.flush(send) : 0 }
    function submit() {
      const text = input.value.trim()
      if (!text) { if (Status.isBusy(feed.status) && link.state === 'online') send({ t: 'cancel' }); return null }
      const item = outbox.add(text)
      input.value = ''; autosize(); stick = true
      flush(); ensureTick(); render()
      return item
    }
    function autosize() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 128) + 'px' }
    sendBtn.addEventListener('click', submit)
    input.addEventListener('input', () => { autosize(); renderChrome() })
    input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit() } })

    // ---- inbound
    function onFrame(f) {
      if (f && f.cid && (f.t === 'task_ack' || f.t === 'task_start')) {
        const it = outbox.get(f.cid)
        if (it) { feed.startTurn(f.task != null ? f.task : f.cid, it.text, now()); outbox.ack(f.cid) }
      }
      if (f && f.t === 'ack' && f.cid && (f.re === 'task' || f.re === 'quick')) {
        // the PC answers every typed task: ok means it started (the turn comes from the PC's task frame), else it said why
        const it = outbox.get(f.cid)
        if (it && f.ok) outbox.ack(f.cid)
        else if (it) { it.state = 'expired'; render() }
      }
      const r = feed.apply(f)
      if (r.applied) schedule()
      return r
    }
    function onConnection(s) {
      if (s === 'open') { link.opened(); flush() }
      else if (s === 'closed') { link.closed(); outbox.markQueued() }
      ensureTick(); schedule()
    }

    // ---- 1 s tick while something time-based is on screen
    let tick = null
    function ensureTick() {
      const need = link.state !== 'online' || outbox.pending().length > 0
      if (need && !tick) tick = setI(() => {
        const before = link.state
        const expired = outbox.sweep()
        if (expired.length || before !== link.state) render()
        if (link.state === 'online' && !outbox.pending().length) { clearI(tick); tick = null }
      }, 1000)
    }
    feed.subscribe(schedule); outbox.subscribe(schedule)
    ensureTick(); render()

    return {
      feed, outbox, status, link, el: rootEl, input,
      slots: { composerLeft: left, headerActions: status.actions },
      onFrame, onConnection, send: t => { input.value = t; return submit() }, render, openSheet, closeSheet,
      destroy() { if (tick) clearI(tick); doc.removeEventListener('keydown', onKey); status.destroy(); rootEl.textContent = '' },
    }
  }

  return { mount, fmtTime }
})
