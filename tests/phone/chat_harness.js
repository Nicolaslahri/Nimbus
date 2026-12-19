/* Drives the chat screen against a fake transport. ?scenario=<name> paints a state
 * for screenshots; ?selftest=1 runs DOM assertions and writes JSON to #result. */
(function () {
  const q = new URLSearchParams(location.search)
  if (q.get('still')) document.head.appendChild(Object.assign(document.createElement('style'), { textContent: '*{animation-duration:0s!important;animation-delay:0s!important}' }))
  let clock = 1766250000000          // fixed wall clock for deterministic times
  const sent = []
  let open = false
  const transport = { send(f) { if (!open) return false; sent.push(f); return true }, reconnect() { sent.push({ t: 'reconnect' }) } }
  const mem = {}
  const storage = { getItem: k => (k in mem ? mem[k] : null), setItem: (k, v) => { mem[k] = v } }
  const app = NimbusPhone.chat.mount(document.getElementById('app'), { transport, now: () => clock, storage, doneHoldMs: 600000 })
  window.app = app; window.sent = sent
  const setOpen = v => { open = v; app.onConnection(v ? 'open' : 'closed') }
  const f = (t, o) => Object.assign({ t }, o)
  let seq = 0
  const fr = (t, o) => f(t, Object.assign({ seq: ++seq }, o))
  const tick = ms => { clock += ms }
  const settle = () => app.render()

  function conversation(finish) {
    setOpen(true)
    app.onFrame(f('hello', { epoch: 'e1' }))
    app.onFrame(fr('task_start', { task: 'a', text: 'Find the invoice from Acme and move it to Taxes' }))
    app.onFrame(fr('step', { task: 'a', n: 1, title: 'Search Downloads for “Acme invoice”', status: 'done' }))
    app.onFrame(fr('step', { task: 'a', n: 2, title: 'Open Invoice-4412.pdf', status: 'done' }))
    app.onFrame(fr('say', { task: 'a', text: 'Found it. Moving it to Documents/Taxes now.' }))
    if (finish) {
      app.onFrame(fr('step', { task: 'a', n: 3, title: 'Move to Documents/Taxes', status: 'done' }))
      app.onFrame(fr('result', { task: 'a', title: 'Moved', text: 'Invoice-4412.pdf is now in Documents/Taxes.' }))
      app.onFrame(fr('state', { state: 'done' }))
    } else {
      app.onFrame(fr('step', { task: 'a', n: 3, title: 'Move to Documents/Taxes', status: 'running' }))
      app.onFrame(fr('state', { state: 'acting' }))
    }
  }

  const S = {
    live() { conversation(false) },
    done() { conversation(true) },
    listening() { setOpen(true); app.onFrame(fr('state', { state: 'listening' })) },
    thinking() { setOpen(true); app.onFrame(fr('task_start', { task: 'b', text: 'What is on my calendar tomorrow?' })); app.onFrame(fr('state', { state: 'thinking' })) },
    error() { conversation(true); app.onFrame(fr('task_start', { task: 'e', text: 'Print the report' })); app.onFrame(fr('error', { task: 'e', text: 'The printer is offline. Turn it on and try again.' })) },
    waiting() { app.send('Open my notes from yesterday'); },
    unreachable() {
      app.send('Open my notes from yesterday'); tick(16000)
      app.link.closed(); app.render()
    },
    expired() { app.send('Open my notes from yesterday'); tick(16000); app.outbox.sweep(); tick(11 * 60 * 1000); app.outbox.sweep(); app.render() },
    sheet() { conversation(true); app.onFrame(fr('task_start', { task: 'b', text: 'What is on my calendar tomorrow?' })); app.onFrame(fr('result', { task: 'b', text: 'Two meetings. 10:00 AM standup, 3:30 PM dentist.' })); settle(); app.openSheet() },
    empty() { setOpen(true) },
  }
  if (q.get('scenario') && S[q.get('scenario')]) { S[q.get('scenario')](); settle() }
  window.scenarios = S

  if (q.get('selftest')) {
    const out = []
    const ok = (name, cond, info) => out.push({ name, pass: !!cond, info: cond ? undefined : info })
    const $ = s => document.querySelector(s), $$ = s => Array.from(document.querySelectorAll(s))
    const island = () => $('.np-island').dataset.state

    // 1 empty, offline at boot
    ok('boots in waiting', island() === 'waiting', island())
    ok('empty state shown', !$('.np-empty').hidden)
    // 2 type while PC unreachable -> outbox
    app.input.value = 'hello <b>there</b>'; app.input.dispatchEvent(new Event('input')); $('.np-send').click()
    ok('queued item rendered as text, not html', $('.np-user').textContent === 'hello <b>there</b>' && !$('.np-user b'))
    ok('shows waiting for PC', /Waiting for PC/.test($('.np-meta').textContent))
    ok('nothing sent while closed', sent.length === 0)
    ok('input cleared', app.input.value === '')
    // 3 connect -> flushed once
    setOpen(true)
    const tasks = sent.filter(x => x.t === 'task')
    ok('flushed one task on open', tasks.length === 1 && tasks[0].text === 'hello <b>there</b>' && !!tasks[0].cid, JSON.stringify(sent))
    settle()
    ok('banner hidden online', $('.np-banner').hidden)
    // 4 ack makes a real turn, outbox emptied
    app.onFrame(fr('task_ack', { cid: tasks[0].cid, task: 'T1' })); settle()
    ok('outbox cleared on ack', app.outbox.items.length === 0)
    ok('turn present with user text', $$('.np-turn').length === 1 && $('.np-user').textContent === 'hello <b>there</b>')
    // 5 step feed live + idempotent replay
    app.onFrame(fr('step', { task: 'T1', n: 1, title: 'Look it up', status: 'running' })); app.onFrame(fr('state', { state: 'acting' })); settle()
    ok('island Working…', $('.np-island-label').textContent === 'Working…' && $('.np-island-sub').textContent === 'Look it up', $('.np-island-label').textContent)
    ok('stop button while busy', $('.np-send').classList.contains('stop'))
    const last = seq
    const before = $$('.np-step').length
    const r = app.onFrame({ t: 'step', seq: last - 1, task: 'T1', n: 1, title: 'Look it up', status: 'running' }); settle()
    ok('replayed frame ignored', r.applied === false && $$('.np-step').length === before)
    $('.np-send').click()
    ok('stop sends cancel', sent.some(x => x.t === 'cancel'))
    // 6 result closes, steps collapse
    app.onFrame(fr('result', { task: 'T1', text: 'It is 4 PM.' })); settle()
    ok('answer card', $('.np-answer-body').textContent === 'It is 4 PM.')
    ok('status done', island() === 'done')
    ok('steps collapsed after finish', $$('.np-step').length === 0 && /Done/.test($('.np-steps-title').textContent))
    $('.np-steps-head').click()
    ok('steps expand on tap', $$('.np-step').length === 1)
    // 7 disconnect, send, waiting; unreachable after 15 s; expire after 10 min
    setOpen(false)
    app.send('later'); settle()
    ok('queued again', $$('.np-turn.pending').length === 1)
    ok('island waiting, no banner', island() === 'waiting' && $('.np-banner').hidden && /Waiting for PC/.test($('.np-island-label').textContent))
    tick(16000); app.outbox.sweep(); settle()
    ok('banner unreachable', !$('.np-banner').hidden && /Try again/.test($('.np-banner').textContent) && /PC not reachable/.test($('.np-island-label').textContent), $('.np-banner').textContent)
    ok('island unreachable', island() === 'unreachable')
    $('.np-retry').click()
    ok('retry reconnects', sent.some(x => x.t === 'reconnect') && island() === 'waiting' && $('.np-banner').hidden)
    tick(10 * 60 * 1000 + 1000); app.outbox.sweep(); settle()
    ok('expired after 10 min', /Didn’t send/.test($('.np-meta').textContent) && !!$('.np-link'))
    setOpen(true)
    ok('expired not auto-sent', sent.filter(x => x.t === 'task').length === 1)
    $$('.np-link').find(b => b.textContent === 'Resend').click()
    ok('resend sends it', sent.filter(x => x.t === 'task').length === 2)
    // 8 sheet
    app.openSheet()
    ok('task list rows', $$('.np-task').length >= 2)
    ok('sheet closes on Escape', (document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })), $('.np-sheet').hidden))
    // 9 hostile text stays inert
    app.onFrame(fr('say', { text: '<img src=x onerror=window.__pwn=1>' })); settle()
    ok('no html injection', !window.__pwn && !$('.np-say img'))
    // 10 epoch change clears feed
    app.onFrame(f('hello', { epoch: 'e1' })); app.onFrame(f('hello', { epoch: 'e2' })); settle()
    ok('new epoch resets feed', app.feed.lastSeq === 0 && app.feed.turns.length === 0)
    document.getElementById('result').textContent = JSON.stringify(out)
    document.title = 'done'
  }
})()
