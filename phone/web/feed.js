/* Nimbus phone: event feed, offline outbox and link state.
 *
 * Pure logic, no DOM. Works in the browser (window.NimbusPhone.feed) and in
 * node (require). The gateway sends JSON frames {t, seq, ...}; this module
 * folds them into a list of turns (one per task) and makes replay idempotent:
 * a frame whose seq was already applied is ignored, so a reconnect that
 * replays from last_seq (or overlaps the live stream) never duplicates a row.
 *
 * Frames understood (extra fields are ignored, unknown types are skipped):
 *   hello      {epoch}                  new epoch (daemon restart) clears the feed
 *   state      {state, reset?}          idle|listening|thinking|acting|done|error
 *   task_start {task, text, cid?}       a task began (from any client or the PC)
 *   step       {n, title, status, task?} running|done|failed|skipped
 *   say        {text, task?}
 *   result     {text|title|kind, task?} closes the task as done
 *   error      {text, task?}            closes the task as failed
 * `task` is optional; frames without it belong to the newest open task.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory()
  else { root.NimbusPhone = root.NimbusPhone || {}; root.NimbusPhone.feed = factory() }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict'

  const OUTBOX_TTL_MS = 10 * 60 * 1000
  const UNREACHABLE_AFTER_MS = 15 * 1000
  const SEEN_WINDOW = 2000
  const STATES = ['idle', 'listening', 'thinking', 'acting', 'done', 'error']
  const STEP_STATUS = ['running', 'done', 'failed', 'skipped']

  const str = (v, max) => (typeof v === 'string' ? v : v == null ? '' : String(v)).slice(0, max || 4000)

  // ---------------------------------------------------------------- feed
  function createFeed(opts) {
    opts = opts || {}
    const now = opts.now || Date.now
    const maxTurns = opts.maxTurns || 200
    const s = { epoch: null, lastSeq: 0, status: 'idle', turns: [], seen: new Set() }
    const subs = new Set()
    const notify = () => subs.forEach(fn => { try { fn(s) } catch (e) { /* a bad listener must not stop the feed */ } })

    function clear() { s.lastSeq = 0; s.status = 'idle'; s.turns = []; s.seen = new Set() }

    function findTurn(id) { return id == null ? null : s.turns.find(t => t.id === id) || null }
    function openTurn() {
      for (let i = s.turns.length - 1; i >= 0; i--) if (s.turns[i].status === 'running') return s.turns[i]
      return null
    }
    function newTurn(id, text, at) {
      const t = { id, text: str(text, 2000), status: 'running', items: [], created: at, updated: at }
      s.turns.push(t)
      if (s.turns.length > maxTurns) s.turns.splice(0, s.turns.length - maxTurns)
      return t
    }
    // Start (or find) a turn. Idempotent by id so task_start and task_ack can both call it.
    function startTurn(id, text, at) {
      const existing = findTurn(id)
      if (existing) { if (text && !existing.text) existing.text = str(text, 2000); return existing }
      return newTurn(id, text, at == null ? now() : at)
    }
    function routeTurn(f, at) {
      return findTurn(f.task) || (f.task != null ? newTurn(f.task, '', at) : openTurn()) || newTurn('pc-' + at + '-' + s.turns.length, '', at)
    }
    function close(turn, status, at) { if (turn.status === 'running') { turn.status = status; turn.updated = at } }

    function apply(f) {
      if (!f || typeof f !== 'object' || typeof f.t !== 'string') return { applied: false, reason: 'bad' }
      const at = typeof f.ts === 'number' ? f.ts : now()
      if (f.t === 'hello') {
        if (f.epoch != null && s.epoch != null && f.epoch !== s.epoch) clear()
        if (f.epoch != null) s.epoch = f.epoch
        notify(); return { applied: true }
      }
      if (typeof f.seq === 'number') {
        if (s.seen.has(f.seq) || f.seq <= s.lastSeq - SEEN_WINDOW) return { applied: false, reason: 'dup' }
        s.seen.add(f.seq)
        if (f.seq > s.lastSeq) s.lastSeq = f.seq
        if (s.seen.size > SEEN_WINDOW * 2) {
          const floor = s.lastSeq - SEEN_WINDOW
          s.seen.forEach(x => { if (x <= floor) s.seen.delete(x) })
        }
      }
      let changed = true
      switch (f.t) {
        case 'state': {
          if (f.reset) { s.turns = [] }
          // the PC sends {phase}; older senders and the tests send {state}. "transcribing" is the PC turning speech into text.
          const st = f.state != null ? f.state : f.phase === 'transcribing' ? 'thinking' : f.phase
          if (STATES.includes(st)) {
            s.status = st
            const open = openTurn()
            if (open && st === 'error') close(open, 'failed', at)
            else if (open && st === 'done') close(open, 'done', at)
          } else changed = false
          break
        }
        case 'task':        // what the PC sends when any task begins
        case 'task_start': {
          const id = f.task != null ? f.task : f.cid != null ? f.cid : 'pc-' + at + '-' + s.turns.length
          const t = startTurn(id, f.text, at); t.updated = at
          if (f.source) t.source = str(f.source, 20)
          break
        }
        case 'step': {
          const t = routeTurn(f, at)
          const n = Number.isFinite(f.n) ? f.n : t.items.filter(i => i.kind === 'step').length + 1
          const status = STEP_STATUS.includes(f.status) ? f.status : 'running'
          let row = t.items.find(i => i.kind === 'step' && i.n === n)
          if (row) { row.status = status; if (f.title) row.title = str(f.title, 300) }
          else t.items.push({ kind: 'step', n, title: str(f.title, 300) || 'Working', status })
          // a new step starting means earlier running steps are finished
          if (status === 'running') t.items.forEach(i => { if (i.kind === 'step' && i.n < n && i.status === 'running') i.status = 'done' })
          t.updated = at; break
        }
        case 'say': {
          const text = str(f.text); if (!text) { changed = false; break }
          const t = routeTurn(f, at); t.items.push({ kind: 'say', text }); t.updated = at; break
        }
        case 'result': {
          const t = routeTurn(f, at)
          t.items.forEach(i => { if (i.kind === 'step' && i.status === 'running') i.status = 'done' })
          t.items.push({ kind: 'result', title: str(f.title, 200), text: str(f.text), tone: str(f.tone || f.kind, 20) })
          close(t, 'done', at); t.updated = at
          if (['listening', 'thinking', 'acting'].includes(s.status)) s.status = 'done'
          break
        }
        case 'error': {
          const t = routeTurn(f, at)
          t.items.forEach(i => { if (i.kind === 'step' && i.status === 'running') i.status = 'failed' })
          t.items.push({ kind: 'error', text: str(f.text) || 'Something went wrong' })
          close(t, 'failed', at); t.updated = at
          s.status = 'error'
          break
        }
        default: changed = false
      }
      if (changed) notify()
      return { applied: changed }
    }

    return {
      apply, startTurn, clear,
      subscribe(fn) { subs.add(fn); return () => subs.delete(fn) },
      get lastSeq() { return s.lastSeq }, get status() { return s.status }, get turns() { return s.turns }, get epoch() { return s.epoch },
      currentStep() {
        const t = openTurn(); if (!t) return null
        for (let i = t.items.length - 1; i >= 0; i--) if (t.items[i].kind === 'step' && t.items[i].status === 'running') return t.items[i]
        return null
      },
      openTurn,
      setStatus(v) { if (STATES.includes(v) && s.status !== v) { s.status = v; notify() } },
    }
  }

  // -------------------------------------------------------------- outbox
  // Tasks typed while the PC is unreachable. Never silently queued across
  // hours: after ttl (10 min) an item expires and the user must resend.
  function createOutbox(opts) {
    opts = opts || {}
    const now = opts.now || Date.now
    const ttl = opts.ttl || OUTBOX_TTL_MS
    const storage = opts.storage || null
    const key = opts.key || 'nimbus.phone.outbox'
    let seq = 0
    const subs = new Set()
    let list = []
    try {
      const raw = storage && storage.getItem(key)
      if (raw) list = JSON.parse(raw).filter(i => i && typeof i.cid === 'string' && typeof i.text === 'string' && typeof i.created === 'number')
        .map(i => ({ cid: i.cid, text: i.text, attachments: Array.isArray(i.attachments) ? i.attachments : [], created: i.created, state: i.state === 'expired' ? 'expired' : 'queued' }))
    } catch (e) { list = [] }
    const save = () => { try { storage && storage.setItem(key, JSON.stringify(list)) } catch (e) { /* quota or private mode */ } }
    const changed = () => { save(); subs.forEach(fn => { try { fn(list) } catch (e) { /* ignore */ } }) }
    const newId = opts.idgen || (() => 'c' + now().toString(36) + (++seq).toString(36) + Math.random().toString(36).slice(2, 6))

    const api = {
      subscribe(fn) { subs.add(fn); return () => subs.delete(fn) },
      get items() { return list.slice() },
      get(cid) { return list.find(i => i.cid === cid) || null },
      add(text, attachments) {
        const item = { cid: newId(), text: str(text, 8000), attachments: attachments || [], created: now(), state: 'queued' }
        list.push(item); changed(); return item
      },
      // states: queued (not sent yet) | sent (on the wire, no ack) | expired
      pending() { return list.filter(i => i.state !== 'expired') },
      sweep() {
        const t = now(), out = []
        list.forEach(i => { if (i.state !== 'expired' && t - i.created >= ttl) { i.state = 'expired'; out.push(i) } })
        if (out.length) changed()
        return out
      },
      // send(frame) -> true when handed to an open socket. Sent-but-unacked items are
      // re-sent after a reconnect with the same cid; the gateway dedupes by cid.
      flush(send) {
        api.sweep()
        let n = 0
        for (const i of list) {
          if (i.state === 'expired') continue
          if (send({ t: 'task', cid: i.cid, text: i.text, attachments: i.attachments })) { i.state = 'sent'; n++ } else break
        }
        if (n) changed()
        return n
      },
      markQueued() { let c = false; list.forEach(i => { if (i.state === 'sent') { i.state = 'queued'; c = true } }); if (c) changed() },
      ack(cid) { const n = list.length; list = list.filter(i => i.cid !== cid); if (list.length !== n) changed(); return list.length !== n },
      resend(cid) { const i = api.get(cid); if (!i) return false; i.created = now(); i.state = 'queued'; changed(); return true },
      discard(cid) { return api.ack(cid) },
      clear() { list = []; changed() },
    }
    return api
  }

  // ---------------------------------------------------------------- link
  // online | waiting (connecting, or down for less than 15 s) | unreachable
  function createLink(opts) {
    opts = opts || {}
    const now = opts.now || Date.now
    const after = opts.unreachableAfterMs || UNREACHABLE_AFTER_MS
    let open = false, downSince = now()
    return {
      opened() { open = true },
      closed() { if (open) downSince = now(); open = false },
      retry() { if (!open) downSince = now() },
      get state() {
        if (open) return 'online'
        return now() - downSince >= after ? 'unreachable' : 'waiting'
      },
    }
  }

  return { OUTBOX_TTL_MS, UNREACHABLE_AFTER_MS, STATES, createFeed, createOutbox, createLink }
})
