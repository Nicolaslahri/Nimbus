"use strict";

var path = require("path");
var identifier = /^[A-Za-z_$][A-Za-z0-9_$]*$/;

function resolveHostPaths(extensionRoot) {
    return {
        core: path.join(extensionRoot, "src", "host", "core.jsx"),
        ae: path.join(extensionRoot, "src", "host", "aftereffects.jsx"),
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
    script += "var __aeHostFile = new File(" + filePath + "); " +
        "if (!__aeHostFile.exists) throw new Error(" +
        JSON.stringify("ExtendScript host file not found: " + hostPath) + "); " +
        "$.evalFile(__aeHostFile); " +
        "if (" + missing + ") throw new Error(" +
        JSON.stringify("ExtendScript host did not define required functions: " + names.join(", ")) + "); ";
    if (onlyIfMissing) script += "} ";
    return script;
}

function withErrors(script) {
    // Keep evaluation at top level so loaded declarations remain in the
    // extension's host context after this call has finished.
    return "try { " + script + " } catch (__aeHostError) { " +
        "JSON.stringify({success:false,error:String(__aeHostError.message || __aeHostError) + " +
        "(__aeHostError.line ? ' (line ' + __aeHostError.line + ')' : '')}); }";
}

// JSON.stringify leaves U+2028/U+2029 raw, and ExtendScript (ES3) treats them as line ends inside a string literal.
function literal(text) {
    return JSON.stringify(String(text)).replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
}

function buildLoadScript(hostPath, requiredSymbols) {
    return withErrors(loadAndCheck(hostPath, requiredSymbols, false) +
        "JSON.stringify({success:true});");
}

function buildDispatchScript(hostPath, functionName, argsJson) {
    return withErrors(loadAndCheck(hostPath, ["aeDispatch", functionName], true) +
        "aeDispatch(" + JSON.stringify(functionName) + "," + literal(argsJson || "{}") + ");");
}

module.exports = {
    resolveHostPaths: resolveHostPaths,
    buildLoadScript: buildLoadScript,
    buildDispatchScript: buildDispatchScript,
};
