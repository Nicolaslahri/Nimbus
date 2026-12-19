// Nimbus Hands service worker entry. Static imports only (dynamic import() is not allowed in service workers), and
// every module is registered synchronously so its chrome.* listeners exist in the first turn after a wake-up.
import { createCore } from "./core/index.js";
import * as safety from "./safety/index.js";
import * as tabs from "./ops/tabs.js";
import * as state from "./ops/state.js";
import * as act from "./ops/act.js";
import * as read from "./ops/read.js";
import * as downloads from "./ops/downloads.js";
import * as forms from "./ops/forms.js";
import * as fetchOp from "./ops/fetch.js";
import * as wallet from "./wallet/index.js";
import * as checkout from "./checkout/index.js";
import * as bridge from "./bridge/index.js";
import * as extras from "./ops/extras.js";
import * as uiCommands from "./ui/commands.js";

// Order matters: safety first so its beforeOp hook runs before any op hook; bridge last so every op is registered
// (and listed in the hello caps) before the first connection.
export const MODULES = [
  ["safety", safety], ["tabs", tabs], ["state", state], ["act", act], ["read", read],
  ["downloads", downloads], ["fetch", fetchOp], ["forms", forms], ["wallet", wallet], ["checkout", checkout], ["extras", extras], ["bridge", bridge], ["ui", uiCommands],
];

export const core = createCore();
core.registerModules(MODULES);
core.ready.catch((e) => core.log.error("startup failed", e));
