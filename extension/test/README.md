# Nimbus Hands extension tests

Plain Node test runner (`node:test`) + jsdom. No bundler. Optional real-Chromium suite via Playwright.

```
cd extension && npm install          # jsdom (dev only); playwright is optional
npm test                             # node test/run.mjs  : all node suites
node test/run.mjs --part snapshot    # only test/snapshot/**   (comma list / repeat ok)
node test/run.mjs --filter indicator # only paths containing the string
node test/run.mjs --browser          # also *.browser.test.mjs (skips itself if no Chromium)
node test/run.mjs --cjs              # also ../tests/ext_*.cjs (repo-level plain-node tests)
node test/run.mjs --list             # show what would run
node test/run.mjs -- --test-name-pattern=click    # args after -- go to `node --test`
```

Exit code is non-zero on any failure. Missing jsdom exits 2 with an install hint.

## Layout

| Path | What |
| --- | --- |
| `harness/index.js` | The one import for tests: `loadFixture`, `loadHTML`, `attachPage`, `pageChrome`, `importExt`, `waitFor`, `sleep`, `FIXTURES`, `RESTRICTED_URLS`, `SAMPLE_SITES`, re-exports of the mocks |
| `harness/layout.js` | Layout stubs for jsdom (rects, `elementFromPoint`, scrolling, media). Rules are documented at the top of the file |
| `harness/browser.js` | Optional Chromium helpers: `browserAvailable`, `launchExtension`, `serveFixtures`, `startFakeDaemonServer` |
| `mocks/chrome.js` | Fake `chrome.*` (runtime, storage, alarms, tabs, windows, scripting, action, downloads, webNavigation, permissions, ...) and `FakeWebSocket` / `FakeDaemon` |
| `fixtures/*.html` | Pages: forms, shadow-open, shadow-closed, iframes, table, spa, overlay, editor, select, upload, results, dragdrop, hover, video, injection, banking, article, dialog, long; `restricted/*` stubs |
| `harness/selftest/` | Tests of the harness itself. Keep them green before blaming your code |
| `run.mjs` | Runner |

## Adding tests for your part

Put them in `extension/test/<part>/` (`core`, `bridge`, `snapshot`, `actions`, `readers`, `safety`, `tabs`, `ui`). Name files `*.test.mjs`
(`*.browser.test.mjs` for the Chromium suite). Do not edit the harness, mocks or fixtures: if you need a new fixture, a mock method or a helper,
add it to your own `test/<part>/` folder (e.g. `test/snapshot/fixtures/x.html`, `loadHTML(html)` takes inline markup) and ask the harness owner for a shared version.
Python bridge tests live in `tests/` at the repo root; plain-node ones named `tests/ext_*.cjs` run with `--cjs`.

```js
import test from "node:test";
import assert from "node:assert/strict";
import { loadFixture, pageChrome, waitFor } from "../harness/index.js";

test("snapshot numbers the visible controls", async () => {
  const page = await loadFixture("forms.html");            // jsdom + layout stubs
  page.inject("src/content/snapshot/snapshot.js");          // classic content script, as injected by scripting.executeScript
  const out = page.eval("globalThis.__nimbus.snapshot.take()");
  assert.ok(out.elements.length > 5);
  page.close();
});
```

### Content scripts (`src/content/**`)
Classic scripts attaching to `globalThis.__nimbus`. `page.inject(relPath)` evals the file in the page; `page.run(fn, args)` runs a serialised function
like `chrome.scripting` would (no closures). Use `page.click/type/key/mutate/settle` to drive the page; `page.window.__layout.setRect(el, x, y, w, h)` to place elements.
Frames: `page.frames()` lists same-origin iframe windows (depth-first), frameId = index + 1. jsdom ignores `srcdoc`, so the harness writes it for you.

### Background / ops (`src/**/*.js`, ES modules)
```js
import { createChrome, installChrome, FakeWebSocket, FakeDaemon, importExt } from "../harness/index.js";
const chrome = createChrome(); const undo = installChrome(chrome);        // sets globalThis.chrome and globalThis.WebSocket
const tab = chrome.__fake.seed({ url: "https://example.test/" });
const { mod } = await importExt("src/ops/tabs.js", { chrome });            // fresh module instance (cache-busted)
```
Drive a whole page through the background code: `const { chrome, tab } = await pageChrome(page)`; `chrome.scripting.executeScript` then runs `func`/`files`/`allFrames`/`frameIds`
in the jsdom page, and `chrome.tabs.sendMessage(tab.id, msg)` reaches listeners the content script registered on `chrome.runtime.onMessage`.
Restricted URLs (`RESTRICTED_URLS`) reject `executeScript` exactly like Chrome.

Mock controls (all prefixed `__`): `tabs.__navigate/__finishLoad/__setLoading/__activate`, `alarms.__fire(name)`, `downloads.__complete(id)`, `permissions.__deny`,
`scripting.__handler` (override what a page returns) and `scripting.__injections` (what was injected), `chrome.__fake.killServiceWorker()` (drops listeners and closes sockets, keeps storage and alarms, like an MV3 SW stop),
`chrome.__log` (calls to a few side-effect APIs). `alarms.create` rejects periods below 0.5 minutes like Chrome.

### Bridge / protocol v2
`FakeWebSocket` records `ws.sent` (parsed JSON); daemon side is `ws.__open()`, `ws.__receive(obj)`, `ws.__close(code)`; `FakeWebSocket.refuse = true` fails connects, `autoOpen = false` holds them in CONNECTING.
`new FakeDaemon({ token, v: 2, answerHello })` + `.attach()` answers `hello` with `welcome` (or `reject` on a bad token, `replaced` when an install id reconnects), and `await d.request("state", args)` sends a v2 (or v1 when `v: 1`) request and resolves with the reply frame. `answerHello: false` simulates a v1 daemon.
Use `node:test` mock timers (`t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"] })`) for backoff and ping tests.

### Real Chromium (optional)
`npm i -D playwright && npx playwright install chromium` (or `NIMBUS_CHROMIUM=/path/to/chromium`), then `--browser`. `launchExtension()` uses a throw-away profile in the OS temp dir and the Playwright Chromium,
never your running Chrome. `serveFixtures()` serves `fixtures/` on 127.0.0.1; `startFakeDaemonServer(cb)` is a dependency-free WebSocket server so the real extension can talk to a scripted "daemon" on a spare port (never the live Nimbus port). Tests skip with a reason when the browser is missing.
Set `NIMBUS_NO_BROWSER=1` to force-skip.

## Known jsdom gaps
No layout (use the stubs), no `srcdoc` (hydrated by the harness), no cross-origin frames, no `DataTransfer`/real file pickers, no real focus/hit-testing beyond the stubs, `contenteditable` editing commands and `execCommand` are absent, `<dialog>.showModal()` is partial, no CSP enforcement, no PDF viewer. Anything depending on these belongs in the Chromium suite.
