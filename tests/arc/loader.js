// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// Loads the QML-flavoured JS libraries (.pragma library / .import "x.js" as Y) under node.
const fs = require("fs"), path = require("path"), vm = require("vm")
const cache = new Map()

function load(file) {
    file = path.resolve(file)
    if (cache.has(file)) return cache.get(file)
    const sandbox = { Math, Float32Array, Float64Array, Int16Array, Int8Array, Int32Array, Uint8Array, Map, console, isNaN, Object, Array, Number, String }
    cache.set(file, sandbox)
    let src = fs.readFileSync(file, "utf8")
    src = src.replace(/^\s*\.pragma\s+library\s*$/m, "")
    src = src.replace(/^\s*\.import\s+"([^"]+)"\s+as\s+(\w+)\s*$/gm, (_, rel, name) => {
        sandbox[name] = load(path.join(path.dirname(file), rel))
        return ""
    })
    vm.createContext(sandbox)
    vm.runInContext(src, sandbox, { filename: file })
    return sandbox
}
module.exports = { load }
