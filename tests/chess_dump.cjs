// node tests/chess_dump.cjs <fixture.html> [url]: print what the chess reader returns for a saved page as JSON.
const fs = require('node:fs')
const { load } = require('./minidom.cjs')
const read = require('../extension/readers/chess.js')
const file = process.argv[2]
if (!file) { console.error('usage: node tests/chess_dump.cjs <fixture.html> [url]'); process.exit(0) }   // a CLI, not a test: no args is not a failure
const urls = { lichess: 'https://lichess.org/', chesscom: 'https://www.chess.com/' }
const html = fs.readFileSync(file, 'utf8')
const m = /<title>(lichess|chess\.com) fixture/.exec(html)
const url = process.argv[3] || urls[m && m[1] === 'lichess' ? 'lichess' : 'chesscom']
const { doc, loc } = load(html, url)
process.stdout.write(JSON.stringify(read(doc, loc)))
