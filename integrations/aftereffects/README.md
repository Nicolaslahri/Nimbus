# Nimbus for After Effects: the panel

This folder holds the CEP panel that lets Nimbus control Adobe After Effects. How to use it, and what you can say, is in [docs/AFTER-EFFECTS.md](../../docs/AFTER-EFFECTS.md). Nothing here has run in a real After Effects yet. Every unconfirmed call is marked `VERIFY ON LAPTOP` and has a live check in `tools/smoke_checks/` (run by `tools/ae_smoke.py`, see [docs/AE-SMOKE.md](../../docs/AE-SMOKE.md)).

## Layout

```
integrations/aftereffects/
  README.md                 this file
  panel/
    CSXS/manifest.xml       extension com.nimbus.aftereffects, host AEFT 22.0 and up, CSXS 11
    LICENSE                 MIT, Ayush Ojha (the Premiere bridge this is adapted from)
    LICENSE-hetpatel-11.md  MIT, hetpatel-11 (the file that bridge builds on)
    NOTICE                  what changed and who owns what
    node_modules/ws/        the WebSocket library (MIT), its licence inside
    src/
      index.html            the small panel window
      panel.js              WebSocket server in the panel, token check, runs evalScript
      host-loader.js        helpers that load and check the ExtendScript host
      CSInterface.js        Adobe's CEP interface library (Adobe's own terms)
      host/
        core.jsx            tiny host the manifest loads at start: a JSON object and ping
        nimbus/*.jsx        one ExtendScript file per skill (see below)
```

The window shows the connection state. All real work is in `host/nimbus/`.

## How the host files are bundled

Every file in `panel/src/host/nimbus/*.jsx` is ES3 ExtendScript (no `let`, `const`, arrow functions or template strings). They are joined in name order into one file. `00_core.jsx` comes first on purpose: it defines the JSON polyfill, `aeDispatch`, `aeBatch`, the undo group helper `_aeGroup`, the project copy helper `_aeSnapshot`, and the setup probe. Each later file adds the host functions of one skill (`animate.jsx`, `comps.jsx`, `effects.jsx`, `expressions.jsx`, `handoff.jsx`, `layers.jsx`, `render.jsx`, `resolve.jsx`, `roundtrip.jsx`, `state.jsx`, `text.jsx` and so on).

`aftereffects.install()` does the joining:

1. It copies `panel/` to `%APPDATA%\Adobe\CEP\extensions\com.nimbus.aftereffects` (Mac: `~/Library/Application Support/Adobe/CEP/extensions/com.nimbus.aftereffects`).
2. It writes the joined host as `src/host/aftereffects.jsx` inside that copy. The panel evaluates this one file when it starts.
3. It writes a stamp (a hash of the panel files) to `.nimbus-stamp`, so the next run knows whether the installed copy is current.
4. It sets `PlayerDebugMode` to 1 for CEP 9 to 16 (Windows registry under `HKEY_CURRENT_USER\Software\Adobe\CSXS.<n>`, Mac `defaults write com.adobe.CSXS.<n>`). Unsigned panels do not load without it.

The swap is done by renaming folders, so a failure rolls back to the old copy. If After Effects holds a file open, install says so, and asks you to close After Effects and try again. The source files in this repository are never changed by an install.

## The wire

The panel listens on `127.0.0.1:9812` (`NIMBUS_AE_PORT`, `NIMBUS_AE_BIND`, or `~/.nimbus/aftereffects.json`). A request is JSON:

```
{ "action": "evalCommand", "params": { "function_name": "aeSetupProbe", "args_json": "{}" }, "requestId": "..." }
```

The panel checks the bearer token (`~/.nimbus/premiere-token`, shared with Premiere) and refuses browser origins. It then calls `aeDispatch(name, argsJson)` in the host and returns `{ "requestId", "success": true, "result": ... }` or `{ ..., "success": false, "error": "..." }`. Host functions return `_aeOk(data)` or `_aeErr(message)`.

## Rules for the host files

- ES3 only.
- Every change to the project goes through `_aeGroup(label, fn)`: one undo entry, dialogs suppressed.
- Match names, never display names.
- Never `setValue` on a property that has keyframes. Use `setValueAtTime`.
- After `addProperty`, fetch the property again by `propertyIndex`. The old reference can be dead.
- Read back what was written and report `verified`.
- Anything not confirmed on a real After Effects gets a `VERIFY ON LAPTOP` comment, a capability key if its form can vary, and a live check.

## Licence notes

- The panel is adapted from AdobePremiereProMCP by Ayush Ojha (MIT), by way of the Nimbus for Premiere Pro panel. The licence texts are `panel/LICENSE` and `panel/LICENSE-hetpatel-11.md`. `panel/NOTICE` lists what changed.
- `panel/src/CSInterface.js` is Adobe's CEP interface library. It keeps Adobe's own header and terms. It is not covered by the MIT licence.
- `panel/node_modules/ws` is ws 8.21.2 (MIT). Its licence is inside the folder.
- Duik (a third party rigging tool) is GPL-3. Nimbus may call it if you install it, but nothing from it is copied or shipped here.
- Nimbus does not read or link rainboxlab.org, which is unreliable.
- Adobe, After Effects, Premiere Pro and Media Encoder are Adobe's trademarks. This project is not made or endorsed by Adobe.
