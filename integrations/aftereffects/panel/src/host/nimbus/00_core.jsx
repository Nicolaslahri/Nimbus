// Nimbus After Effects core (ES3 ExtendScript: no let/const/arrows, no trailing commas, no native JSON in older engines).
// Bundled first by aftereffects.host_source(); every other src/host/nimbus/*.jsx may use what is defined here.
//
// Contract: every function Nimbus calls returns a JSON envelope string, _aeOk(data) or _aeErr(message).
// Calls arrive as aeDispatch(name, argsJson); aeBatch runs many of them in one round trip.
// Anything marked VERIFY ON LAPTOP is written from Adobe's documentation and has not run in a real After Effects.

// ---- JSON (only when the engine has none; a native one is never replaced) ------------------------------------------

function _aeQuote(value) {
    return '"' + String(value).replace(/["\\\x00-\x1f\u2028\u2029]/g, function (character) {
        if (character === '"') return '\\"';
        if (character === "\\") return "\\\\";
        if (character === "\b") return "\\b";
        if (character === "\f") return "\\f";
        if (character === "\n") return "\\n";
        if (character === "\r") return "\\r";
        if (character === "\t") return "\\t";
        var hex = character.charCodeAt(0).toString(16);
        while (hex.length < 4) hex = "0" + hex;
        return "\\u" + hex;
    }) + '"';
}

if (typeof JSON === "undefined") {
    JSON = {
        stringify: function (obj) {
            if (obj === null) return "null";
            if (typeof obj === "undefined" || typeof obj === "function") return undefined;
            if (typeof obj === "string") return _aeQuote(obj);
            if (typeof obj === "number") return isFinite(obj) ? String(obj) : "null";
            if (typeof obj === "boolean") return String(obj);
            var i;
            if (obj instanceof Array) {
                var a = [];
                for (i = 0; i < obj.length; i++) {
                    var element = JSON.stringify(obj[i]);
                    a.push(element === undefined ? "null" : element);
                }
                return "[" + a.join(",") + "]";
            }
            if (typeof obj === "object") {
                var p = [];
                for (var k in obj) {
                    if (Object.prototype.hasOwnProperty.call(obj, k)) {
                        var property = JSON.stringify(obj[k]);
                        if (property !== undefined) p.push(_aeQuote(k) + ":" + property);
                    }
                }
                return "{" + p.join(",") + "}";
            }
            return '""';
        },
        parse: function (s) {
            s = String(s);
            // json2's guard: only JSON text may reach eval
            var shape = s.replace(/\\(?:["\\\/bfnrt]|u[0-9a-fA-F]{4})/g, "@")
                .replace(/"[^"\\\n\r]*"|true|false|null|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?/g, "]")
                .replace(/(?:^|:|,)(?:\s*\[)+/g, "");
            if (!/^[\],:{}\s]*$/.test(shape)) throw new SyntaxError("Invalid JSON");
            return eval("(" + s + ")");
        }
    };
}

// ---- envelopes and small helpers -----------------------------------------------------------------------------------

function _aeOk(data) { return JSON.stringify({ success: true, data: (data === undefined ? null : data) }); }
function _aeErr(message) { return JSON.stringify({ success: false, error: String(message) }); }

// Run f; its value, or fallback when it throws or returns undefined/null.
function _aeTry(f, fallback) {
    try { var v = f(); return (v === undefined || v === null) ? fallback : v; } catch (e) { return fallback; }
}

function _aeErrText(e) {
    var text = (e && e.message) ? String(e.message) : String(e);
    if (e && e.line) text += " (line " + e.line + ")";
    return text;
}

// ---- version and capability gates ----------------------------------------------------------------------------------

// 26.0 for "26.0x31". NaN becomes 0 so comparisons stay safe.
function _aeVersion() {
    var v = parseFloat(_aeTry(function () { return app.version; }, "0"));
    return isNaN(v) ? 0 : v;
}

// Throws a plain sentence when this After Effects is older than minVersion.
function _aeGate(minVersion, what) {
    var have = _aeVersion();
    if (have < minVersion) {
        throw new Error(String(what || "This") + " needs After Effects " + minVersion + " or newer (this is " + have + ")");
    }
    return true;
}

// ---- undo group, dialogs --------------------------------------------------------------------------------------------

var _aeGroupDepth = 0;

// One undo step for everything fn does. Nested calls join the outer group (VERIFY ON LAPTOP: AE's own handling of
// nested beginUndoGroup is documented loosely, so Nimbus keeps one level itself). Dialogs are suppressed meanwhile so a
// script error never leaves a modal box open; endUndoGroup always runs, also when fn throws.
function _aeGroup(label, fn) {
    var outer = (_aeGroupDepth === 0);
    if (outer) {
        if (typeof app.beginSuppressDialogs === "function") app.beginSuppressDialogs();
        try { app.beginUndoGroup(String(label || "Nimbus")); }
        catch (beginError) {
            if (typeof app.endSuppressDialogs === "function") { try { app.endSuppressDialogs(false); } catch (e0) {} }
            throw beginError;
        }
    }
    _aeGroupDepth++;
    try {
        return fn();
    } finally {
        _aeGroupDepth--;
        if (outer) {
            try { app.endUndoGroup(); } catch (e1) {}
            if (typeof app.endSuppressDialogs === "function") { try { app.endSuppressDialogs(false); } catch (e2) {} }
        }
    }
}

// The comp in the active viewer, or a plain sentence when there is none.
function _aeComp() {
    var item = null;
    try { item = app.project ? app.project.activeItem : null; } catch (e) { item = null; }
    if (!item || !(item instanceof CompItem)) throw new Error("open a composition");
    return item;
}

// ---- scripting file/network preference ------------------------------------------------------------------------------

// true / false / null (cannot tell). The preference lives in the "Main Pref Section"; the section name moved between
// versions, so both forms are tried. VERIFY ON LAPTOP: section name and value (1 = allowed) on AE 2026.
var _AE_PREF_SECTIONS = ["Main Pref Section", "Main Pref Section v2"];
var _AE_PREF_KEY = "Pref_SCRIPTING_FILE_NETWORK_SECURITY";

function _aeScriptingWriteInfo() {
    var tries = [];
    var s, value;
    for (s = 0; s < _AE_PREF_SECTIONS.length; s++) {
        var section = _AE_PREF_SECTIONS[s];
        try {
            value = app.preferences.getPrefAsLong(section, _AE_PREF_KEY);
            return { on: Number(value) === 1, known: true, section: section, value: Number(value) };
        } catch (e1) { tries.push(section); }
        try {
            value = app.preferences.getPrefAsLong(section, _AE_PREF_KEY, PREFType.PREF_Type_MACHINE_INDEPENDENT);
            return { on: Number(value) === 1, known: true, section: section + " (machine independent)", value: Number(value) };
        } catch (e2) { tries.push(section + " (machine independent)"); }
    }
    return { on: null, known: false, section: "", value: null, tried: tries };
}

function _aeScriptingWriteOn() { return _aeScriptingWriteInfo().on; }

var _AE_PREF_HELP = "turn on Edit > Settings > Scripting & Expressions > Allow Scripts to Write Files and Access Network " +
    "(older versions: Edit > Preferences; on a Mac: After Effects > Settings), then try again";

// ---- project copy before bulk jobs -----------------------------------------------------------------------------------

function _aePad(n, width) { var s = String(n); while (s.length < width) s = "0" + s; return s; }

function _aeStamp(d) {
    d = d || new Date();
    return d.getFullYear() + _aePad(d.getMonth() + 1, 2) + _aePad(d.getDate(), 2) + "-" +
        _aePad(d.getHours(), 2) + _aePad(d.getMinutes(), 2) + _aePad(d.getSeconds(), 2);
}

// Save the project, then keep a timestamped copy at '<project folder>/Nimbus Backups/<name>_<stamp>.aep' (.aepx stays .aepx).
// Needs the project saved once (a path) and the scripting file/network preference. Returns {path, label, bytes}.
function _aeSnapshot(label) {
    if (!app.project || !app.project.file) {
        throw new Error("save the project once first, so Nimbus has a place to keep a copy");
    }
    if (_aeScriptingWriteOn() === false) throw new Error("scripts may not write files yet: " + _AE_PREF_HELP);
    app.project.save();
    var source = app.project.file;
    var folder = new Folder(source.parent.fsName + "/Nimbus Backups");
    if (!folder.exists && !folder.create()) throw new Error("could not create " + folder.fsName + ": " + _AE_PREF_HELP);
    var extension = /\.aepx$/i.test(String(source.name)) ? ".aepx" : ".aep";
    var base = String(source.name).replace(/\.aepx?$/i, "");
    var stamp = _aeStamp(new Date());
    var dest = new File(folder.fsName + "/" + base + "_" + stamp + extension);
    var n = 2;
    while (dest.exists && n < 100) { dest = new File(folder.fsName + "/" + base + "_" + stamp + "_" + n + extension); n++; }
    // VERIFY ON LAPTOP: File.copy of the open project's file while AE holds it.
    if (!source.copy(dest.fsName)) {  // File.copy takes the target as a path string
        throw new Error("could not copy the project to " + dest.fsName + (_aeScriptingWriteOn() === null ? ": " + _AE_PREF_HELP : ""));
    }
    return { path: dest.fsName, label: String(label || ""), bytes: _aeTry(function () { return dest.length; }, 0) };
}

// ---- capability probes -----------------------------------------------------------------------------------------------

// Build a 64x64 scratch comp with one shape layer, run fn(comp, layer), delete the comp. One undo group, no footage items.
function _aeProbeComp(fn) {
    return _aeGroup("Nimbus probe", function () {
        var comp = app.project.items.addComp("Nimbus probe", 64, 64, 1, 1, 24);
        try {
            var layer = comp.layers.addShape();
            return fn(comp, layer);
        } finally {
            try { comp.remove(); } catch (e) {}
        }
    });
}

// Output-module template names AE offers, hidden ones left out. Creates and removes a render queue item.
var _AE_NIMBUS_TEMPLATES = ["Nimbus ProRes 422", "Nimbus ProRes 4444 Alpha", "Nimbus PNG Sequence", "Nimbus H264"];

// Never cached: the user installs the Nimbus templates after the first setup check and asks again.
function _aeTemplateNames() {
    return _aeProbeComp(function (comp) {
        var rq = app.project.renderQueue;
        var item = rq.items.add(comp);
        var names = [];
        try {
            var all = item.outputModule(1).templates; // VERIFY ON LAPTOP: array of strings
            for (var i = 0; i < all.length; i++) {
                if (String(all[i]).indexOf("_HIDDEN") !== 0) names.push(String(all[i]));
            }
        } finally {
            try { item.remove(); } catch (e) {}
        }
        return names;
    });
}

// Do property references survive adding a sibling effect? (addProperty can invalidate earlier refs in some versions.)
function _aeRefsSurvive() {
    return _aeProbeComp(function (comp, layer) {
        var parade = layer.property("ADBE Effect Parade");
        var first = parade.addProperty("ADBE Gaussian Blur 2");
        parade.addProperty("ADBE Tint");
        return first.matchName === "ADBE Gaussian Blur 2" && String(first.name).length > 0;
    });
}

var _aeCapCache = {};

// Each capability is computed once and remembered. Keys: undoGroup, suppressDialogs, executeCommand, findMenuCommandId,
// trackMatte (layer.setTrackMatte, AE 23+), fonts (app.fonts or project.usedFonts), refsSurvive, outputTemplates,
// nimbusTemplates (all four Nimbus templates present), scriptingWrite.
var _aeCapProbes = {
    undoGroup: function () { return typeof app.beginUndoGroup === "function"; },
    suppressDialogs: function () { return typeof app.beginSuppressDialogs === "function"; },
    executeCommand: function () { return typeof app.executeCommand === "function"; },
    findMenuCommandId: function () { return typeof app.findMenuCommandId === "function"; },
    trackMatte: function () {
        if (typeof AVLayer !== "undefined" && AVLayer.prototype && typeof AVLayer.prototype.setTrackMatte === "function") return true;
        return _aeProbeComp(function (comp, layer) { return typeof layer.setTrackMatte === "function"; });
    },
    fonts: function () {
        return (typeof app.fonts !== "undefined") || _aeTry(function () { return typeof app.project.usedFonts !== "undefined"; }, false);
    },
    refsSurvive: function () { return _aeRefsSurvive(); },
    outputTemplates: function () { return _aeTemplateNames().length > 0; },
    nimbusTemplates: function () {
        var have = _aeTemplateNames();
        for (var i = 0; i < _AE_NIMBUS_TEMPLATES.length; i++) {
            var found = false;
            for (var j = 0; j < have.length; j++) if (have[j] === _AE_NIMBUS_TEMPLATES[i]) found = true;
            if (!found) return false;
        }
        return true;
    },
    scriptingWrite: function () { return _aeScriptingWriteOn() === true; }
};

// true only when the capability was probed and is present. An unknown key is false.
function _aeCap(key) {
    key = String(key);
    if (_aeCapCache.hasOwnProperty(key)) return _aeCapCache[key];
    var probe = _aeCapProbes.hasOwnProperty(key) ? _aeCapProbes[key] : null;
    var value = false;
    if (probe) { try { value = (probe() === true); } catch (e) { value = false; } }
    // The preference and the output templates can change while AE runs (the user fixes them after a setup check); the rest cannot.
    if (key !== "scriptingWrite" && key !== "outputTemplates" && key !== "nimbusTemplates") _aeCapCache[key] = value;
    return value;
}

// ---- dispatch ---------------------------------------------------------------------------------------------------------

var _AE_ALLOWED_NAME = /^(?:ae|nimbus)[A-Za-z0-9_$]*$/;

function _aeSnake(name) { return String(name).replace(/([A-Z])/g, "_$1").toLowerCase(); }

function _aeHas(obj, key) { return obj !== null && obj !== undefined && Object.prototype.hasOwnProperty.call(obj, key); }

function _aeIsEnvelope(text) { return typeof text === "string" && /^\{"success":(?:true|false)[,}]/.test(text); }

// aeDispatch("aeSomething", '{"layer": 2}'): look the function up, map named arguments onto its positional parameters
// (exact name, snake_case, and a *Json parameter takes any object as JSON text), call it, wrap the result.
// A function with one parameter called args/params/argsJson/paramsJson gets the raw JSON text. Only ae* / nimbus* names run.
function aeDispatch(functionName, argsJson) {
    try {
        functionName = String(functionName || "");
        if (!/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(functionName)) return _aeErr("Invalid command name: " + functionName);
        if (!_AE_ALLOWED_NAME.test(functionName)) return _aeErr("Unsupported After Effects command: " + functionName);

        var target;
        try { target = eval(functionName); } catch (lookupError) { target = null; }
        if (typeof target !== "function") return _aeErr("Unsupported After Effects command: " + functionName);

        var rawArgs = (argsJson === undefined || argsJson === null || argsJson === "") ? "{}" : String(argsJson);
        var parsed;
        try { parsed = JSON.parse(rawArgs); } catch (parseError) { return _aeErr("Invalid command arguments: " + _aeErrText(parseError)); }

        var signature = String(target).match(/function[^\(]*\(([^\)]*)\)/);
        if (!signature) return _aeErr("Could not inspect command signature: " + functionName);
        var parameterText = signature[1].replace(/^\s+|\s+$/g, "");
        var parameters = parameterText === "" ? [] : parameterText.split(",");
        var i;
        for (i = 0; i < parameters.length; i++) parameters[i] = parameters[i].replace(/^\s+|\s+$/g, "");

        var result;
        if (parameters.length === 0) {
            result = target();
        } else if (parsed instanceof Array) {
            result = target.apply(null, parsed);
        } else if (parsed === null || typeof parsed !== "object") {
            result = target(parsed);
        } else if (parameters.length === 1 && /^(?:args|params|argsJson|paramsJson)$/i.test(parameters[0])) {
            result = target(rawArgs);
        } else {
            var positional = [];
            for (i = 0; i < parameters.length; i++) {
                var name = parameters[i];
                var value;
                if (_aeHas(parsed, name)) value = parsed[name];
                else if (_aeHas(parsed, _aeSnake(name))) value = parsed[_aeSnake(name)];
                else if (/json$/i.test(name) && _aeHas(parsed, name.substring(0, name.length - 4))) value = parsed[name.substring(0, name.length - 4)];
                else value = undefined;
                if (/json$/i.test(name) && value !== undefined && typeof value !== "string") value = JSON.stringify(value);
                positional.push(value);
            }
            if (parameters.length === 1 && positional[0] === undefined && /json$/i.test(parameters[0])) positional[0] = rawArgs;
            result = target.apply(null, positional);
        }
        return _aeIsEnvelope(result) ? result : _aeOk(result);
    } catch (dispatchError) {
        return _aeErr(functionName + " failed: " + _aeErrText(dispatchError));
    }
}

// aeBatch(steps, stopOnError, groupLabel): steps = [{fn, args}] (JSON text or an array); each runs through aeDispatch.
// Returns {results:[{ok:true,data}|{ok:false,error}], done, total}. Stops at the first error unless stopOnError is false.
// With groupLabel the whole batch is one undo step (steps' own groups join it).
function aeBatch(stepsJson, stopOnError, groupLabel) {
    var steps;
    try { steps = (typeof stepsJson === "string") ? JSON.parse(stepsJson || "[]") : stepsJson; }
    catch (e) { return _aeErr("Invalid batch: " + _aeErrText(e)); }
    if (!(steps instanceof Array)) return _aeErr("Invalid batch: steps must be a list");
    var stop = !(stopOnError === false || String(stopOnError) === "false");
    var results = [];
    function run() {
        for (var i = 0; i < steps.length; i++) {
            var step = steps[i] || {};
            var raw, parsedResult;
            if (/^(?:aeBatch|aeDispatch)$/.test(String(step.fn))) { results.push({ ok: false, error: "no nested batches" }); if (stop) break; continue; }
            raw = aeDispatch(String(step.fn), JSON.stringify(step.args === undefined ? {} : step.args));
            try { parsedResult = JSON.parse(raw); } catch (e2) { parsedResult = { success: false, error: "unreadable result from " + step.fn }; }
            results.push(parsedResult.success ? { ok: true, data: parsedResult.data } : { ok: false, error: parsedResult.error });
            if (!parsedResult.success && stop) break;
        }
    }
    try {
        if (groupLabel) _aeGroup(String(groupLabel), run); else run();
    } catch (groupError) {
        results.push({ ok: false, error: _aeErrText(groupError) });
    }
    return _aeOk({ results: results, done: results.length, total: steps.length });
}

// A copy of the open project kept next to it (see _aeSnapshot). Public so callers and the live smoke check can ask for one.
function aeProjectCopy(label) {
    try { return _aeOk(_aeSnapshot(label || "Nimbus copy")); } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- ping and setup probe -----------------------------------------------------------------------------------------------

function aePing() {
    try {
        var projectOpen = !!_aeTry(function () { return app.project.file; }, null);
        return _aeOk({
            ae: true,
            version: _aeVersion(),
            projectOpen: projectOpen,
            project: projectOpen ? String(app.project.file.name) : "",
            comp: _aeTry(function () { return app.project.activeItem instanceof CompItem ? String(app.project.activeItem.name) : ""; }, "")
        });
    } catch (e) { return _aeErr("ping failed: " + _aeErrText(e)); }
}

// aerender sits beside AfterFX (Windows: ...\Support Files\aerender.exe; Mac: next to the .app).
function _aeAerenderPath() {
    var names = ($.os.indexOf("Windows") >= 0) ? ["aerender.exe"] : ["aerender"];
    var roots = [];
    try { roots.push(Folder.appPackage); } catch (e1) {}
    try { roots.push(Folder.appPackage.parent); } catch (e2) {}
    for (var r = 0; r < roots.length; r++) {
        for (var n = 0; n < names.length; n++) {
            var f = new File(roots[r].fsName + "/" + names[n]);
            if (f.exists) return f.fsName;
        }
    }
    return "";
}

// Everything the setup checklist and the capability gates need, in one call.
// VERIFY ON LAPTOP: scriptingFileNetwork (preference section/key), expressionEngine, isoLanguage, aerender path, templates.
function aeSetupProbe() {
    try {
        var pref = _aeScriptingWriteInfo();
        var caps = {};
        var keys = ["undoGroup", "suppressDialogs", "executeCommand", "findMenuCommandId", "trackMatte", "fonts",
                    "refsSurvive"];
        for (var i = 0; i < keys.length; i++) caps[keys[i]] = _aeCap(keys[i]);
        var templates = _aeTry(function () { return _aeTemplateNames(); }, []);
        var missing = [];
        for (var t = 0; t < _AE_NIMBUS_TEMPLATES.length; t++) {
            var present = false;
            for (var u = 0; u < templates.length; u++) if (templates[u] === _AE_NIMBUS_TEMPLATES[t]) present = true;
            if (!present) missing.push(_AE_NIMBUS_TEMPLATES[t]);
        }
        caps.outputTemplates = templates.length > 0;
        caps.nimbusTemplates = missing.length === 0;
        caps.scriptingWrite = pref.on === true;
        return _aeOk({
            version: _aeVersion(),
            build: String(_aeTry(function () { return app.buildName; }, "")) + " " + String(_aeTry(function () { return app.buildNumber; }, "")),
            scriptingFileNetwork: pref.on === true,
            scriptingFileNetworkKnown: pref.known,
            scriptingFileNetworkSection: pref.section,
            expressionEngine: String(_aeTry(function () { return app.project.expressionEngine; }, "")),
            aerender: _aeTry(function () { return _aeAerenderPath(); }, ""),
            language: String(_aeTry(function () { return app.isoLanguage; }, "")),
            os: String(_aeTry(function () { return $.os; }, "")),
            projectOpen: !!_aeTry(function () { return app.project.file; }, null),
            caps: caps,
            templates: { count: templates.length, missing: missing, wanted: _AE_NIMBUS_TEMPLATES }
        });
    } catch (e) { return _aeErr("setup probe failed: " + _aeErrText(e)); }
}
