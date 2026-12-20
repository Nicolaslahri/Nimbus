// Nimbus for After Effects: minimal host script the manifest loads at panel start (ES3, no let/const/arrows).
// Only what the panel needs before the bundled aftereffects.jsx is evaluated: a JSON object and ping().
// The full library (src/host/nimbus/*.jsx bundled by aftereffects.install) defines aeDispatch and everything else.

if (typeof JSON === "undefined") {
    JSON = {
        stringify: function (v) {
            if (v === null) return "null";
            var t = typeof v;
            if (t === "undefined" || t === "function") return undefined;
            if (t === "number") return isFinite(v) ? String(v) : "null";
            if (t === "boolean") return String(v);
            if (t === "string") {
                return '"' + v.replace(/["\\\x00-\x1f]/g, function (c) {
                    if (c === '"') return '\\"';
                    if (c === "\\") return "\\\\";
                    if (c === "\n") return "\\n";
                    if (c === "\r") return "\\r";
                    if (c === "\t") return "\\t";
                    var h = c.charCodeAt(0).toString(16);
                    while (h.length < 4) h = "0" + h;
                    return "\\u" + h;
                }) + '"';
            }
            var out = [], i;
            if (v instanceof Array) {
                for (i = 0; i < v.length; i++) { var e = JSON.stringify(v[i]); out.push(e === undefined ? "null" : e); }
                return "[" + out.join(",") + "]";
            }
            for (var k in v) {
                if (Object.prototype.hasOwnProperty.call(v, k)) {
                    var p = JSON.stringify(v[k]);
                    if (p !== undefined) out.push(JSON.stringify(String(k)) + ":" + p);
                }
            }
            return "{" + out.join(",") + "}";
        },
        parse: function (s) { return eval("(" + s + ")"); }
    };
}

function ping() {
    var info = { ae_running: true, version: "", project_open: false, project_name: "" };
    try { info.version = String(app.version); } catch (e1) {}
    try { info.project_open = !!(app.project && app.project.file); } catch (e2) {}
    try { info.project_name = (app.project && app.project.file) ? String(app.project.file.name) : ""; } catch (e3) {}
    return JSON.stringify({ success: true, data: info });
}
