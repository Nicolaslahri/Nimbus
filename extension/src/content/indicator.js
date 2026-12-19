// "Nimbus is controlling this tab" banner. Classic content script, injected on demand into the top frame only.
// The whole UI lives in a closed shadow root, so page scripts can neither read it nor click it, and Stop /
// Allow only react to real (trusted) user clicks. API on globalThis.__nimbus.indicator:
//   show({ badge, ttl })   banner with an action badge; hides itself after ttl ms (default 6000) unless refreshed
//   ask({ id, text })      same banner plus "Allow / Not now" for a pending confirmation (waits up to 60 s)
//   hide()
// Colours and type follow the Nimbus design language (navy glass, 1 px hairline, cyan + violet, soft danger).
(function () {
  'use strict';
  var ns = (globalThis.__nimbus = globalThis.__nimbus || {});
  if (ns.indicator && ns.indicator.__v === 1) return;

  var HOST_TAG = 'nimbus-hands-indicator';
  var host = null, root = null, els = null, hideTimer = null, askTimer = null, observer = null, pendingId = null;

  var CSS = [
    ':host{all:initial}',
    '*{box-sizing:border-box}',
    '.wrap{position:fixed;inset:0;pointer-events:none;font-family:"Google Sans Flex","Segoe UI",system-ui,-apple-system,sans-serif;color:#f5f5ff;-webkit-font-smoothing:antialiased}',
    '.edge{position:absolute;inset:0;box-shadow:inset 0 0 0 2px rgba(189,170,255,.35),inset 0 0 36px rgba(131,228,250,.10);opacity:0;transition:opacity .25s cubic-bezier(.22,1,.36,1)}',
    '.on .edge{opacity:1}',
    '.stack{position:absolute;top:12px;left:50%;transform:translate(-50%,-8px) scale(.95);opacity:0;display:flex;flex-direction:column;align-items:center;gap:8px;max-width:min(92vw,520px);transition:opacity .2s cubic-bezier(.22,1,.36,1),transform .25s cubic-bezier(.22,1,.36,1)}',
    '.on .stack{opacity:1;transform:translate(-50%,0) scale(1)}',
    '.pill,.card{pointer-events:auto;background:linear-gradient(180deg,#22243a,#171927);border:1px solid rgba(255,255,255,.14);box-shadow:0 10px 30px rgba(8,10,24,.55)}',
    '.pill{display:flex;align-items:center;gap:10px;padding:6px 6px 6px 14px;border-radius:999px;font-size:13px;line-height:18px;white-space:nowrap}',
    '.dot{width:8px;height:8px;border-radius:50%;background:#83e4fa;box-shadow:0 0 0 0 rgba(131,228,250,.5);animation:pulse 1.8s ease-out infinite;flex:none}',
    '.label{font-weight:500}',
    '.badge{color:#b0b4ce;max-width:200px;overflow:hidden;text-overflow:ellipsis}',
    '.badge:empty{display:none}',
    'button{all:unset;box-sizing:border-box;cursor:pointer;font:inherit;font-size:12.5px;line-height:18px;padding:5px 12px;border-radius:10px;text-align:center;transition:background .15s,transform .15s}',
    'button:focus-visible{outline:2px solid #83e4fa;outline-offset:2px}',
    'button:active{transform:scale(.96)}',
    '.stop{color:#ff899c;border:1px solid rgba(255,137,156,.5);border-radius:999px;font-weight:600}',
    '.stop:hover{background:rgba(255,137,156,.14)}',
    '.card{display:none;flex-direction:column;gap:10px;padding:14px 16px;border-radius:20px;width:min(92vw,420px);background:linear-gradient(180deg,#242238,#171928);border-color:rgba(255,202,137,.38)}',
    '.card.open{display:flex}',
    '.q{font-size:13px;line-height:19px;color:#f5f5ff;word-break:break-word}',
    '.q small{display:block;color:#b0b4ce;font-size:12px;margin-bottom:2px}',
    '.row{display:flex;gap:8px;justify-content:flex-end}',
    '.allow{background:#83e4fa;color:#121929;border-radius:999px;font-weight:600;padding:6px 16px}',
    '.allow:hover{background:#9aeafc}',
    '.deny{color:#b0b4ce}',
    '.deny:hover{background:rgba(255,255,255,.10)}',
    '@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(131,228,250,.55)}80%,100%{box-shadow:0 0 0 8px rgba(131,228,250,0)}}',
    '@media (prefers-reduced-motion:reduce){.dot{animation:none}.stack,.edge,button{transition:none}}'
  ].join('');

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function send(msg) {
    try {
      var p = chrome.runtime.sendMessage(msg);
      if (p && p.catch) p.catch(function () {});
    } catch (e) { /* extension reloaded: nothing to talk to */ }
  }

  // Inline !important beats every page stylesheet rule, even an !important one, so a page cannot hide the banner with
  // `nimbus-hands-indicator { display: none !important }`.
  function pin(node, css) {
    css.split(';').forEach(function (d) {
      var i = d.indexOf(':');
      if (i > 0) node.style.setProperty(d.slice(0, i).trim(), d.slice(i + 1).trim(), 'important');
    });
  }

  function build() {
    host = document.createElement(HOST_TAG);
    pin(host, 'all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none;display:block;visibility:visible;opacity:1;transform:none;filter:none;clip-path:none;mask:none;contain:none');
    root = host.attachShadow({ mode: 'closed' });
    var style = el('style');
    style.textContent = CSS;
    var wrap = el('div', 'wrap');
    var edge = el('div', 'edge');
    var stack = el('div', 'stack');
    stack.setAttribute('role', 'status');
    stack.setAttribute('aria-live', 'polite');
    var pill = el('div', 'pill');
    var dot = el('span', 'dot');
    var label = el('span', 'label', 'Nimbus is controlling this tab');
    var badge = el('span', 'badge');
    var stop = el('button', 'stop', 'Stop');
    stop.type = 'button';
    stop.setAttribute('aria-label', 'Stop Nimbus');
    pill.append(dot, label, badge, stop);
    var card = el('div', 'card');
    card.setAttribute('role', 'alertdialog');
    card.setAttribute('aria-label', 'Nimbus needs your OK');
    var q = el('div', 'q');
    var row = el('div', 'row');
    var deny = el('button', 'deny', 'Not now');
    var allow = el('button', 'allow', 'Allow');
    deny.type = allow.type = 'button';
    row.append(deny, allow);
    card.append(q, row);
    stack.append(pill, card);
    wrap.append(edge, stack);
    root.append(style, wrap);

    stop.addEventListener('click', function (e) {
      if (!e.isTrusted) return;
      send({ type: 'nimbus.stop' });
      hide();
    });
    function decide(approve) {
      return function (e) {
        if (!e.isTrusted || !pendingId) return;
        send({ type: 'nimbus.confirm', id: pendingId, approve: approve });
        closeCard();
        if (!approve) hide();
      };
    }
    allow.addEventListener('click', decide(true));
    deny.addEventListener('click', decide(false));

    els = { wrap: wrap, badge: badge, card: card, q: q, allow: allow };
    return host;
  }

  function attach() {
    if (!host) build();
    var parent = document.fullscreenElement && document.fullscreenElement.tagName !== 'VIDEO' ? document.fullscreenElement : document.documentElement;
    if (host.parentNode !== parent && parent) parent.appendChild(host);
    if (!observer && document.documentElement) {
      // If the page removes the banner while Nimbus is active, put it back.
      observer = new MutationObserver(function () {
        if (host && els && els.wrap.classList.contains('on') && !host.isConnected && document.documentElement) {
          document.documentElement.appendChild(host);
        }
      });
      observer.observe(document.documentElement, { childList: true });
    }
  }

  function closeCard() {
    pendingId = null;
    clearTimeout(askTimer);
    if (els) els.card.classList.remove('open');
  }

  function show(opts) {
    opts = opts || {};
    attach();
    els.badge.textContent = opts.badge ? String(opts.badge).slice(0, 60) : '';
    els.wrap.classList.add('on');
    clearTimeout(hideTimer);
    if (!pendingId) {
      hideTimer = setTimeout(hide, Math.max(1000, Math.min(60000, opts.ttl || 6000)));
    }
  }

  function ask(opts) {
    opts = opts || {};
    show({ badge: 'Waiting for your OK', ttl: 60000 });
    pendingId = String(opts.id || '');
    clearTimeout(hideTimer);
    els.q.textContent = '';
    var small = el('small', null, 'Nimbus wants to');
    els.q.append(small, document.createTextNode(String(opts.text || 'do something').slice(0, 160)));
    els.card.classList.add('open');
    clearTimeout(askTimer);
    askTimer = setTimeout(function () { closeCard(); hide(); }, 60000);
    // No focus() on Allow: a trusted Enter or Space key sent to the tab would otherwise press it. The user clicks.
  }

  function hide() {
    clearTimeout(hideTimer);
    closeCard();
    if (els) els.wrap.classList.remove('on');
    var h = host;
    // Remove after the fade so the page is left clean.
    setTimeout(function () { if (h && els && !els.wrap.classList.contains('on') && h.parentNode) h.parentNode.removeChild(h); }, 350);
  }

  ns.indicator = { __v: 1, show: show, ask: ask, hide: hide, get active() { return !!(els && els.wrap.classList.contains('on')); } };
})();
