// Tiny HTML parser plus the slice of the DOM that extension/readers/chess.js uses, so the reader runs under plain
// node without jsdom. Supports tags, attributes, text, and selectors: tag, #id, .class, [a], [a=v], [a*=v], [a~=v],
// [a^=v], descendant and child combinators, comma lists. getBoundingClientRect reads data-rect="left,top,w,h".
const VOID = new Set(['img', 'br', 'hr', 'input', 'meta', 'link', 'source', 'path', 'circle'])
const SKIP = new Set(['script', 'style'])

class El {
  constructor(tag, attrs, parent) { this.tag = tag; this.attrs = attrs; this.parent = parent; this.kids = [] }
  getAttribute(n) { return Object.prototype.hasOwnProperty.call(this.attrs, n) ? this.attrs[n] : null }
  get className() { return this.attrs.class || '' }
  get children() { return this.kids.filter(k => k instanceof El) }
  get parentElement() { return this.parent && this.parent.tag ? this.parent : null }
  get textContent() { return this.kids.map(k => (k instanceof El ? k.textContent : k)).join('') }
  getBoundingClientRect() {
    const r = (this.attrs['data-rect'] || '0,0,0,0').split(',').map(Number)
    return { left: r[0], top: r[1], width: r[2], height: r[3], right: r[0] + r[2], bottom: r[1] + r[3] }
  }
  querySelectorAll(sel) { return queryAll(this, sel) }
  querySelector(sel) { return queryAll(this, sel)[0] || null }
  matches(sel) { return parseSelector(sel).some(chain => matchChain(this, chain, null)) }
}

function parse(html) {
  const root = new El(null, {}, null)
  let cur = root
  const re = /<!--[\s\S]*?-->|<!doctype[^>]*>|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[^\s=>\/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>|([^<]+)/gi
  let m
  let skipUntil = null
  while ((m = re.exec(html))) {
    if (skipUntil) { if (m[1] && m[1].toLowerCase() === skipUntil) skipUntil = null; continue }
    if (m[5] !== undefined) { cur.kids.push(m[5]); continue }
    if (m[1]) {
      const t = m[1].toLowerCase()
      let e = cur
      while (e && e.tag !== t) e = e.parent
      if (e) cur = e.parent
      continue
    }
    if (m[2]) {
      const tag = m[2].toLowerCase(), attrs = {}
      const ar = /([^\s=>\/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g
      let a
      while ((a = ar.exec(m[3]))) attrs[a[1].toLowerCase()] = a[2] ?? a[3] ?? a[4] ?? ''
      const el = new El(tag, attrs, cur)
      cur.kids.push(el)
      if (SKIP.has(tag)) { skipUntil = tag; continue }
      if (!VOID.has(tag) && !m[4]) cur = el
    }
  }
  return root
}

function parseSelector(sel) {
  return sel.split(',').map(part => {
    const toks = part.trim().replace(/\s*>\s*/g, ' > ').split(/\s+(?![^\[]*\])/)
    const chain = []
    let comb = ' '
    for (const t of toks) {
      if (t === '>') { comb = '>'; continue }
      chain.push({ comb, c: parseCompound(t) })
      comb = ' '
    }
    return chain
  })
}
function parseCompound(s) {
  const c = { tag: null, id: null, cls: [], attrs: [] }
  const re = /^([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:([*~^$]?=)(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/
  while (s) {
    const m = re.exec(s)
    if (!m) throw new Error('minidom: unsupported selector ' + s)
    if (m[1]) c.tag = m[1].toLowerCase()
    else if (m[2]) c.id = m[2]
    else if (m[3]) c.cls.push(m[3])
    else c.attrs.push({ n: m[4], op: m[5] || null, v: m[6] ?? m[7] ?? m[8] ?? '' })
    s = s.slice(m[0].length)
  }
  return c
}
function matchCompound(el, c) {
  if (c.tag && el.tag !== c.tag) return false
  if (c.id && el.attrs.id !== c.id) return false
  const cl = (el.attrs.class || '').split(/\s+/)
  if (!c.cls.every(x => cl.includes(x))) return false
  return c.attrs.every(a => {
    const v = el.getAttribute(a.n)
    if (v === null) return false
    if (!a.op) return true
    if (a.op === '=') return v === a.v
    if (a.op === '*=') return v.includes(a.v)
    if (a.op === '^=') return v.startsWith(a.v)
    if (a.op === '$=') return v.endsWith(a.v)
    if (a.op === '~=') return v.split(/\s+/).includes(a.v)
    return false
  })
}
function matchChain(el, chain, scope) {
  let i = chain.length - 1
  if (!matchCompound(el, chain[i].c)) return false
  const go = (node, idx) => {
    if (idx < 0) return true
    const { comb, c } = chain[idx + 1]
    let p = node.parent
    while (p && p.tag && p !== scope) {
      if (matchCompound(p, chain[idx].c) && go(p, idx - 1)) return true
      if (comb === '>') return false
      p = p.parent
    }
    return false
  }
  return go(el, i - 1)
}
function queryAll(root, sel) {
  const chains = parseSelector(sel), out = []
  const walk = (n) => {
    for (const k of n.children) {
      if (chains.some(ch => matchChain(k, ch, null))) out.push(k)
      walk(k)
    }
  }
  walk(root)
  return out
}

function load(html, href) {
  const root = parse(html)
  const u = new URL(href)
  return { doc: root, loc: { href, hostname: u.hostname, pathname: u.pathname } }
}
module.exports = { parse, load, El }
