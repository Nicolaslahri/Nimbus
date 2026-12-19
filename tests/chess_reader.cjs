// extension/readers/chess.js against saved lichess and chess.com pages (tests/fixtures/chess), no browser needed.
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const { load } = require('./minidom.cjs')
const read = require('../extension/readers/chess.js')
const dir = path.join(__dirname, 'fixtures', 'chess')
const go = (name, url) => { const { doc, loc } = load(fs.readFileSync(path.join(dir, name + '.html'), 'utf8'), url); return read(doc, loc) }
const LI = 'https://lichess.org/', CC = 'https://www.chess.com/'
const RUY = 'r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4'
let n = 0
const t = (name, fn) => { fn(); n++; console.log('ok', name) }

t('lichess white orientation: pieces, fen, moves, last move, clocks', () => {
  const r = go('lichess_ai_white', LI + 'AbCd1234')
  assert.equal(r.ok, true); assert.equal(r.site, 'lichess'); assert.equal(r.orientation, 'white')
  assert.equal(r.fen, RUY); assert.equal(r.pieces.length, 32)
  assert.deepEqual(r.moves, ['e4', 'e5', 'Nf3', 'Nc6', 'Bb5', 'a6'])
  assert.deepEqual(r.last_move, { from: 'a7', to: 'a6' }); assert.equal(r.side_to_move, 'w')
  assert.equal(r.clocks.black, 252); assert.equal(r.clocks.white, 238)
  assert.deepEqual(r.uncertain, []); assert.equal(r.can_move, true)
})
t('lichess vs Stockfish is flagged as computer, casual', () => {
  const r = go('lichess_ai_white', LI + 'AbCd1234')
  assert.equal(r.hints.vs_computer, true); assert.equal(r.hints.rated, false); assert.equal(r.opponent, 'Stockfish level 3')
})
t('lichess black orientation maps squares the other way and still gives the same position', () => {
  const r = go('lichess_rated_black', LI + 'Zx9Yw8Vu/black')
  assert.equal(r.orientation, 'black'); assert.equal(r.fen, 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1')
  assert.equal(r.side_to_move, 'b'); assert.equal(r.ep, 'e3'); assert.deepEqual(r.last_move, { from: 'e2', to: 'e4' })
  assert.equal(r.clocks.running, 'black')
})
t('lichess rated game vs a person: rated true, not computer', () => {
  const r = go('lichess_rated_black', LI + 'Zx9Yw8Vu/black')
  assert.equal(r.hints.rated, true); assert.equal(r.hints.vs_computer, false)
})
t('lichess casual game vs a person is not flagged computer', () => {
  const r = go('lichess_casual_human', LI + 'Qw3Er4Ty')
  assert.equal(r.hints.rated, false); assert.equal(r.hints.vs_computer, false); assert.equal(r.opponent, 'FriendOfMine')
})
t('lichess tournament game counts as rated', () => {
  const r = go('lichess_tournament', LI + 'Tourn001')
  assert.equal(r.hints.tournament, true); assert.equal(r.hints.rated, true)
})
t('lichess spectator: cannot move, flagged', () => {
  const r = go('lichess_spectator', LI + 'Spect001')
  assert.equal(r.can_move, false); assert.equal(r.hints.spectator, true)
})
t('lichess game over: result and over', () => {
  const r = go('lichess_over', LI + 'Mate0001')
  assert.equal(r.over, true); assert.equal(r.result, '1-0'); assert.equal(r.moves.at(-1), 'Qxf7#')
  assert.equal(r.fen, 'r1bqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4')
})
t('lichess start position without moves is white to move, full castling', () => {
  const r = go('lichess_start', LI + 'Start001')
  assert.equal(r.fen, 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'); assert.deepEqual(r.uncertain, [])
})
t('lichess puzzle and analysis hints come from the url', () => {
  assert.equal(go('lichess_puzzle', LI + 'training/abcde').hints.puzzle, true)
  assert.equal(go('lichess_puzzle', LI + 'analysis/standard/8/8/8/8/8/8/8/8_w_-_-_0_1').hints.analysis, true)
  assert.equal(go('lichess_puzzle', LI + 'training/abcde').hints.spectator, false)
})
t('square centres follow board rect and orientation', () => {
  const w = go('lichess_ai_white', LI + 'AbCd1234').squares, b = go('lichess_rated_black', LI + 'x').squares
  assert.deepEqual(w.a1, { x: 60, y: 660 }); assert.deepEqual(w.h8, { x: 620, y: 100 })
  assert.deepEqual(b.a1, { x: 620, y: 100 }); assert.deepEqual(b.h8, { x: 60, y: 660 })
})
t('chess.com vs computer: url flags it, flipped class, figurine san', () => {
  const r = go('chesscom_computer_white', CC + 'play/computer')
  assert.equal(r.ok, true); assert.equal(r.site, 'chesscom'); assert.equal(r.orientation, 'white')
  assert.equal(r.fen, RUY); assert.deepEqual(r.moves, ['e4', 'e5', 'Nf3', 'Nc6', 'Bb5', 'a6'])
  assert.equal(r.hints.vs_computer, true); assert.equal(r.opponent, 'Maia 1100'); assert.deepEqual(r.last_move, { from: 'a7', to: 'a6' })
  assert.deepEqual(r.squares.a1, { x: 70, y: 680 })
})
t('chess.com live game vs a person: flipped, nothing marks it as computer, rated unknown', () => {
  const r = go('chesscom_live_flipped', CC + 'game/live/12345678')
  assert.equal(r.orientation, 'black'); assert.equal(r.fen, 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1')
  assert.equal(r.hints.vs_computer, false); assert.equal(r.hints.rated, null)
  assert.deepEqual(r.squares.a1, { x: 630, y: 120 })
})
t('chess.com bot opponent in a live-style page is recognised from the bot tag', () => {
  assert.equal(go('chesscom_bot_live', CC + 'play/online').hints.vs_computer, true)
})
t('chess.com game over modal', () => {
  const r = go('chesscom_over', CC + 'play/computer')
  assert.equal(r.over, true); assert.equal(r.result, '1-0'); assert.equal(r.moves.at(-1), 'Qxf7#')
})
t('chess.com promotion window offers piece centres', () => {
  const r = go('chesscom_promo_open', CC + 'play/computer')
  assert.equal(r.promotion.open, true); assert.deepEqual(r.promotion.choices.q, { x: 135, y: 535 }); assert.deepEqual(Object.keys(r.promotion.choices).sort(), ['b', 'n', 'q', 'r'])
  assert.equal(go('chesscom_promo', CC + 'play/computer').promotion.open, false)
})
t('lone pawn endgame without move list: side unknown rather than guessed', () => {
  const r = go('chesscom_promo', CC + 'play/computer')
  assert.equal(r.fen, null); assert.ok(r.uncertain.includes('side_to_move'))
})
t('other pages and sites do not read', () => {
  assert.equal(go('lichess_ai_white', 'https://example.com/').ok, false)
  const { doc, loc } = load('<html><body><p>hi</p></body></html>', LI)
  const r = read(doc, loc); assert.equal(r.ok, false); assert.match(r.reason, /no board/)
})
t('selector patch overrides a table entry', () => {
  const { doc, loc } = load(fs.readFileSync(path.join(dir, 'lichess_ai_white.html'), 'utf8'), LI + 'AbCd1234')
  const r = read(doc, loc, { lichess: { board: ['cg-nope'] } }); assert.equal(r.ok, false)
})
t('dragging piece is skipped and marked uncertain', () => {
  const html = fs.readFileSync(path.join(dir, 'lichess_ai_white.html'), 'utf8').replace('<piece class="white knight"', '<piece class="white knight dragging"')
  const { doc, loc } = load(html, LI + 'AbCd1234')
  const r = read(doc, loc); assert.ok(r.uncertain.includes('dragging')); assert.equal(r.pieces.length, 31)
})
console.log(n + ' tests passed')
