// The ExtendScript Premiere runs: premiere.jsx plus integrations/premiere/panel/src/host/nimbus/*.jsx (name order),
// exactly as premiere.py's host_source() bundles it at install. Use: vm.runInNewContext(require('./jsx_host.cjs')(), ctx)
const fs = require('node:fs')
const path = require('node:path')
module.exports = function hostSource() {
    const root = path.join(__dirname, '..', 'integrations', 'premiere', 'panel', 'src', 'host')
    const parts = [fs.readFileSync(path.join(root, 'premiere.jsx'), 'utf8')]
    const extra = path.join(root, 'nimbus')
    if (fs.existsSync(extra)) for (const f of fs.readdirSync(extra).filter(f => f.endsWith('.jsx')).sort())
        parts.push('\n// ---- nimbus/' + f + '\n' + fs.readFileSync(path.join(extra, f), 'utf8'))
    return parts.join('\n')
}
