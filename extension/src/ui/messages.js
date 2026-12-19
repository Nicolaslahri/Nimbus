// Runtime message contract between the UI (popup/options) and the service worker.
// UI -> SW:  chrome.runtime.sendMessage({ type: 'nimbus:ui', cmd, ...args })  -> reply { ok:true, ...data } | { ok:false, error:{code,message} }
// SW -> UI:  chrome.runtime.sendMessage({ type: 'nimbus:event', name, data })   (broadcast; popup/options listen)
export const MSG_UI = 'nimbus:ui';
export const MSG_EVENT = 'nimbus:event';

export const CMD = Object.freeze({
  STATUS: 'status',               // -> {state, port, paired, daemon, v, lastError, task, tab:{id,controlled}}
  PAIR: 'pair',                   // {code}            -> {} ; state moves to connecting
  UNPAIR: 'unpair',               // {}
  CONNECT: 'connect',             // {} reconnect now
  DISCONNECT: 'disconnect',       // {} pause bridge
  STOP: 'stop',                   // {} user Stop: abort in-flight work, clear indicator
  SITE_GET: 'site_get',           // {origin} -> {origin, mode, source:'user'|'default', reason?, granted}
  SITE_SET: 'site_set',           // {origin, mode} mode in SITE_MODES
  SETTINGS_GET: 'settings_get',   // -> {port, blocklist:[], readonlyList:[], profile:{}, files:[meta]}
  SETTINGS_SET: 'settings_set',   // {port?, blocklist?, readonlyList?, profile?}
  FILES_CHANGED: 'files_changed', // {files:[{id,name,size,type}]}  metadata only; bytes live in IndexedDB 'nimbus-files'
});

export const EVT = Object.freeze({ STATUS: 'status', TASK: 'task', SITE: 'site' });

export const STATES = Object.freeze(['unpaired', 'offline', 'connecting', 'connected', 'auth_failed', 'replaced', 'paused']);
export const SITE_MODES = Object.freeze(['allow', 'ask', 'readonly', 'blocked']);
