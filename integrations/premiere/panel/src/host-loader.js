"use strict";

var path = require("path");
var identifier = /^[A-Za-z_$][A-Za-z0-9_$]*$/;

function resolveHostPaths(extensionRoot) {
    return {
        core: path.join(extensionRoot, "src", "host", "core.jsx"),
        premiere: path.join(extensionRoot, "src", "host", "premiere.jsx"),
    };
}

function requireIdentifiers(names) {
    names.forEach(function (name) {
        if (!identifier.test(name)) throw new Error("Invalid ExtendScript function name: " + name);
    });
}

function loadAndCheck(hostPath, names, onlyIfMissing) {
    requireIdentifiers(names);
    var missing = names.map(function (name) {
        return 'typeof ' + name + ' !== "function"';
    }).join(" || ");
    var filePath = JSON.stringify(hostPath.replace(/\\/g, "/"));
    var script = "";
    if (onlyIfMissing) script += "if (" + missing + ") { ";
    script += "var __premierHostFile = new File(" + filePath + "); " +
        "if (!__premierHostFile.exists) throw new Error(" +
        JSON.stringify("ExtendScript host file not found: " + hostPath) + "); " +
        "$.evalFile(__premierHostFile); " +
        "if (" + missing + ") throw new Error(" +
        JSON.stringify("ExtendScript host did not define required functions: " + names.join(", ")) + "); ";
    if (onlyIfMissing) script += "} ";
    return script;
}

function withErrors(script) {
    // Keep evaluation at top level so loaded declarations remain in the
    // extension's host context after this call has finished.
    return "try { " + script + " } catch (__premierHostError) { " +
        "JSON.stringify({success:false,error:String(__premierHostError.message || __premierHostError) + " +
        "(__premierHostError.line ? ' (line ' + __premierHostError.line + ')' : '')}); }";
}

function buildLoadScript(hostPath, requiredSymbols) {
    return withErrors(loadAndCheck(hostPath, requiredSymbols, false) +
        "JSON.stringify({success:true});");
}

function buildDispatchScript(hostPath, functionName, argsJson) {
    return withErrors(loadAndCheck(hostPath, ["mcpDispatch", functionName], true) +
        "mcpDispatch(" + JSON.stringify(functionName) + "," + JSON.stringify(argsJson || "{}") + ");");
}

var DEFAULT_BIND = "127.0.0.1";
var DEFAULT_PORT = 9811;

function parsePort(value) {
    var n = parseInt(String(value === undefined || value === null ? "" : value).replace(/^\s+|\s+$/g, ""), 10);
    return !isNaN(n) && n > 0 && n <= 65535 ? n : 0;
}

function isLoopback(host) {
    var h = String(host || "").toLowerCase().replace(/^\[|\]$/g, "");
    return h === "localhost" || h === "::1" || /^127(\.\d{1,3}){3}$/.test(h);
}

// An address, never a name: a bind that needs a DNS lookup could silently land on a different interface.
function isAddress(host) {
    var h = String(host || "").replace(/^\[|\]$/g, "");
    if (/^\d{1,3}(\.\d{1,3}){3}$/.test(h)) {
        return h.split(".").every(function (part) { return parseInt(part, 10) <= 255; });
    }
    return h.indexOf(":") >= 0 && /^[0-9A-Fa-f:.]+$/.test(h);
}

// Where the panel listens. Same file and keys as premiere.py (~/.nimbus/premiere.json: port, bind).
// Precedence per value: environment, then that file, then the extension's own config.json (port only), then the
// default. Returns {port, bind, loopback, warning, error}; error means "do not start the server".
function resolvePanelConfig(options) {
    var o = options || {};
    var env = o.env || {};
    var readJson = o.readJson || function () { return {}; };
    var file = readJson(o.configPath) || {};
    var local = o.extensionConfigPath ? (readJson(o.extensionConfigPath) || {}) : {};
    var port = parsePort(env.BRIDGE_CEP_WS_PORT) || parsePort(env.MCP_CEP_PORT) || parsePort(env.NIMBUS_PREMIERE_PORT) ||
        parsePort(file.port) || parsePort(local.port) || DEFAULT_PORT;
    var rawBind = String(env.NIMBUS_PREMIERE_BIND || file.bind || "").replace(/^\s+|\s+$/g, "");
    var bind = rawBind || DEFAULT_BIND;
    var result = { port: port, bind: bind, loopback: isLoopback(bind), warning: "", error: "" };
    if (!isAddress(bind) && !isLoopback(bind)) {
        result.error = "bind must be an IP address, got " + JSON.stringify(bind) +
            ' (use "127.0.0.1", a Tailscale IP, or "0.0.0.0")';
        return result;
    }
    if (bind.toLowerCase() === "localhost") result.bind = DEFAULT_BIND;
    if (!result.loopback) {
        result.warning = "WARNING: the panel listens on " + result.bind + ":" + port + ", not loopback. Anyone who can " +
            "reach this port and holds the token can run commands in Premiere. Restrict it with the firewall, or use " +
            "a Tailscale address instead of 0.0.0.0.";
    }
    return result;
}

module.exports = {
    resolveHostPaths: resolveHostPaths,
    buildLoadScript: buildLoadScript,
    buildDispatchScript: buildDispatchScript,
    resolvePanelConfig: resolvePanelConfig,
    isLoopback: isLoopback,
    DEFAULT_BIND: DEFAULT_BIND,
};
