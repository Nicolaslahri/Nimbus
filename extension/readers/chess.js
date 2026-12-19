// Nimbus chess board reader for lichess.org and chess.com.
//
// nimbusReadChess(doc, loc, over) is injected into the page (chrome.scripting.executeScript, func form), so it must
// stay self-contained: every helper lives inside it and it touches only `doc`, `loc` and the DOM API. Called with
// no arguments in a page it reads document and location. `over` is an optional selector-table patch
// ({lichess:{...}, chesscom:{...}}) so a site markup change can be fixed from the daemon config without a release.
//
// The class names come from the sites' current markup as researched (lichess: chessground; chess.com:
// wc-chess-board). They are not documented APIs. Entries marked (verify) were not confirmed on a live page and
// fail soft: the reader reports less (null / uncertain), never a wrong guess about fair play. Anything not proven
// to be a computer, puzzle or analysis game is left unflagged, and the Python fair-play gate then refuses it.
//
// Result: { ok, site, url, reason?, orientation, pieces[{sq,color,type}], fen, side_to_move, castling, ep,
//   uncertain[], moves[san], last_move{from,to}|null, clocks{white,black,running}, result, over, can_move,
//   variant, hints{vs_computer,puzzle,analysis,rated,tournament,spectator}, opponent, board_rect, squares{sq:{x,y}},
//   promotion{open,choices{q,r,b,n:{x,y}}} }
function nimbusReadChess(doc, loc, over) {
  doc = doc || document;
  loc = loc || location;
  const SEL = {
    lichess: {
      board: ['cg-board'], wrap: ['.cg-wrap'], container: ['cg-container'],
      pieces: ['piece'], lastMove: ['square.last-move'],
      moves: ['.rmoves kwdb', 'l4x kwdb', '.moves kwdb', '.tview2 move san', '.analyse__moves move san', 'move san'],
      clockTop: ['.rclock-top .time', '.rclock-top'], clockBottom: ['.rclock-bottom .time', '.rclock-bottom'],
      clockRunning: ['.rclock.running'],
      meta: ['.game__meta', '.game__meta__infos', '.setup'],
      opponent: ['.ruser-top', '.ruser-top .user-link', '.game__meta__players .black', '.game__meta__players .white'],
      resultWrap: ['.result-wrap .result', '.result-wrap'], status: ['.result-wrap .status', '.status'],
      follow: ['.rcontrols .follow-up', '.rcontrols .rematch'], puzzleDone: ['.puzzle__feedback.after'],
      promotion: ['#promotion-choice', '.promotion-choice'], tournament: ['.game__tournament', 'a[href*="/tournament/"]', 'a[href*="/swiss/"]'],
    },
    chesscom: {
      board: ['wc-chess-board', 'chess-board', '.board'], pieces: ['.piece'], lastMove: ['.highlight'],
      moves: ['.node-highlight-content', '.node[data-node]'],   // one list in document order: white and black nodes interleave
      clocks: ['.clock-component'], opponent: ['.board-layout-top .user-tagline-username', '.player-top .user-tagline-username'],
      botTags: ['.board-layout-top .bot-badge', '.board-layout-top [data-bot]', '.board-layout-top .bot-info', '.player-top.player-bot'],  // (verify)
      gameOver: ['.game-over-modal-container', '[data-cy="game-over-modal"]', '.game-over-modal-shell-content'],
      gameOverTitle: ['.game-over-header-component .header-title-component', '.header-title-component', '.game-over-header-component'],
      promotion: ['.promotion-window'], promoPiece: ['.promotion-piece'],
    },
  };
  if (over) for (const k of Object.keys(over)) SEL[k] = Object.assign({}, SEL[k] || {}, over[k]);

  const host = String(loc.hostname || '').toLowerCase();
  const path = String(loc.pathname || '');
  const url = String(loc.href || '');
  let site = null;
  if (/(^|\.)lichess\.org$/.test(host)) site = 'lichess';
  else if (/(^|\.)chess\.com$/.test(host)) site = 'chesscom';
  const out = { ok: false, site, url, orientation: null, pieces: [], fen: null, side_to_move: null, castling: '-', ep: '-',
    uncertain: [], moves: [], last_move: null, clocks: null, result: null, over: false, can_move: null, variant: 'standard',
    hints: { vs_computer: false, puzzle: false, analysis: false, rated: null, tournament: false, spectator: false },
    opponent: '', board_rect: null, squares: {}, promotion: { open: false, choices: {} } };
  if (!site) { out.reason = 'not a chess site'; return out; }

  // ---- DOM helpers (only the small API the tests' mini DOM also offers)
  const qa = (root, sels) => { for (const s of sels || []) { const r = Array.from(root.querySelectorAll(s)); if (r.length) return r; } return []; };
  const q = (root, sels) => qa(root, sels)[0] || null;
  const toks = (el) => String(el.getAttribute('class') || '').split(/\s+/).filter(Boolean);
  const text = (el) => (el && el.textContent ? String(el.textContent) : '').replace(/\s+/g, ' ').trim();
  const rectOf = (el) => { const r = el.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; };
  const FILES = 'abcdefgh';
  const sqName = (f, r) => FILES[f] + (r + 1);
  const ROLE = { pawn: 'p', knight: 'n', bishop: 'b', rook: 'r', queen: 'q', king: 'k' };
  const secs = (t) => {
    const m = /(?:(\d+):)?(\d+):(\d+)(?:[.,](\d))?/.exec(t || '');
    return m ? (+(m[1] || 0)) * 3600 + (+m[2]) * 60 + (+m[3]) + (m[4] ? +m[4] / 10 : 0) : null;
  };
  const SAN = /^(?:O-O(?:-O)?|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=?[QRBN])?)[+#]?$/;
  const cleanSan = (t) => String(t || '').replace(/[?!✓]|\s+/g, '').replace(/0-0-0/g, 'O-O-O').replace(/0-0/g, 'O-O');
  const normResult = (t) => {
    t = String(t || '').toLowerCase();
    if (/(^|[^\d])1\s*-\s*0|white (?:won|is victorious|wins)/.test(t)) return '1-0';
    if (/0\s*-\s*1|black (?:won|is victorious|wins)/.test(t)) return '0-1';
    if (/½|1\/2|draw|stalemate|drawn/.test(t)) return '1/2-1/2';
    return null;
  };

  // ---- generic: board geometry, FEN, squares
  let orientation = null, boardEl = null, bd = null;
  const pieces = [];          // {sq,color,type}
  let lastSquares = [];       // two or more square names from the last-move highlight
  const occupied = {};

  const addPiece = (sq, color, type) => {
    if (occupied[sq]) { out.uncertain.push('overlap:' + sq); return; }
    occupied[sq] = { color, type };
    pieces.push({ sq, color, type });
  };

  function squaresMap() {
    const m = {};
    if (!bd || !bd.w) return m;
    const s = bd.w / 8;
    for (let f = 0; f < 8; f++) for (let r = 0; r < 8; r++) {
      const col = orientation === 'black' ? 7 - f : f, row = orientation === 'black' ? r : 7 - r;
      m[sqName(f, r)] = { x: Math.round((bd.x + (col + 0.5) * s) * 10) / 10, y: Math.round((bd.y + (row + 0.5) * s) * 10) / 10 };
    }
    return m;
  }

  function readLichess() {
    const S = SEL.lichess;
    boardEl = q(doc, S.board);
    if (!boardEl) { out.reason = 'no board on this page'; return false; }
    const wrap = q(doc, S.wrap);
    const wt = wrap ? toks(wrap) : [];
    orientation = wt.indexOf('orientation-black') >= 0 ? 'black' : wt.indexOf('orientation-white') >= 0 ? 'white' : null;
    out.can_move = wt.indexOf('manipulable') >= 0;
    bd = rectOf(boardEl);
    if (!bd.w) {                                   // detached or hidden: fall back to the container's inline size
      const c = q(doc, S.container), m = c && /width:\s*([\d.]+)px/.exec(c.getAttribute('style') || '');
      if (m) bd = { x: bd.x, y: bd.y, w: +m[1], h: +m[1] };
    }
    if (!orientation) { orientation = 'white'; out.uncertain.push('orientation'); }
    const size = bd.w / 8;
    const pos = (el) => {
      const m = /translate\(\s*(-?[\d.]+)(?:px)?\s*,\s*(-?[\d.]+)(?:px)?/.exec(el.getAttribute('style') || '');
      if (!m || !size) return null;
      const col = Math.round(+m[1] / size), row = Math.round(+m[2] / size);
      if (col < 0 || col > 7 || row < 0 || row > 7) return null;
      return orientation === 'black' ? sqName(7 - col, row) : sqName(col, 7 - row);
    };
    for (const p of qa(boardEl, S.pieces)) {
      const t = toks(p);
      if (t.indexOf('ghost') >= 0 || t.indexOf('fading') >= 0) continue;
      if (t.indexOf('dragging') >= 0) { out.uncertain.push('dragging'); continue; }
      const color = t.indexOf('white') >= 0 ? 'white' : t.indexOf('black') >= 0 ? 'black' : null;
      const role = t.find(x => ROLE[x]);
      const sq = pos(p);
      if (!color || !role || !sq) { out.uncertain.push('piece'); continue; }
      addPiece(sq, color, ROLE[role]);
    }
    for (const s of qa(boardEl, S.lastMove)) { const sq = pos(s); if (sq) lastSquares.push(sq); }

    // moves
    for (const el of qa(doc, S.moves)) {
      const t = cleanSan(text(el));
      if (SAN.test(t)) out.moves.push(t);
    }
    // clocks
    const ct = q(doc, S.clockTop), cb = q(doc, S.clockBottom);
    if (ct || cb) {
      const top = orientation === 'white' ? 'black' : 'white', bot = orientation;
      out.clocks = { [top]: ct ? secs(text(ct)) : null, [bot]: cb ? secs(text(cb)) : null, running: null };
      const run = q(doc, S.clockRunning);
      if (run) {
        const rt = toks(run);
        out.clocks.running = rt.indexOf('rclock-top') >= 0 ? top : rt.indexOf('rclock-bottom') >= 0 ? bot : null;
      }
    }
    // game type
    const isPuzzle = /^\/training/.test(path), isAnalysis = /^\/(analysis|study|editor)/.test(path) || /^\/[A-Za-z0-9]{8}\/(?:white|black)\/analysis/.test(path);
    out.hints.puzzle = isPuzzle;
    out.hints.analysis = isAnalysis;
    const meta = text(q(doc, S.meta));
    const oppEl = q(doc, S.opponent);
    out.opponent = text(oppEl).slice(0, 60);
    const oppSrc = out.opponent + ' ' + meta;
    if (/stockfish|lichess ai|\bai level\b|level \d/i.test(oppSrc) || (oppEl && /\bBOT\b/.test(text(oppEl)))) out.hints.vs_computer = true;
    if (/\bcasual\b/i.test(meta)) out.hints.rated = false;
    else if (/\brated\b/i.test(meta)) out.hints.rated = true;
    if (q(doc, S.tournament)) { out.hints.tournament = true; out.hints.rated = true; }   // tournament games are rated
    if (!isPuzzle && !isAnalysis && out.can_move === false) out.hints.spectator = true;
    const v = /chess960|crazyhouse|antichess|atomic|horde|king of the hill|three-check|racing kings/i.exec(meta);
    if (v) out.variant = v[0].toLowerCase();
    // end of game, promotion
    const rw = q(doc, S.resultWrap);
    if (rw) { out.result = normResult(text(rw) + ' ' + text(q(doc, S.status))); out.over = true; }
    if (q(doc, S.follow)) out.over = true;
    if (q(doc, S.puzzleDone)) out.over = true;
    const pr = q(doc, S.promotion);
    if (pr) {
      out.promotion.open = true;
      for (const sqEl of qa(pr, ['square', 'piece'])) {
        const pe = sqEl.querySelector ? (sqEl.querySelector('piece') || sqEl) : sqEl;
        const role = toks(pe).find(x => ROLE[x]);
        if (role) { const r = rectOf(sqEl); out.promotion.choices[ROLE[role]] = { x: r.x + r.w / 2, y: r.y + r.h / 2 }; }
      }
    }
    return true;
  }

  function readChesscom() {
    const S = SEL.chesscom;
    boardEl = q(doc, S.board);
    if (!boardEl) { out.reason = 'no board on this page'; return false; }
    const bt = toks(boardEl);
    orientation = bt.indexOf('flipped') >= 0 ? 'black' : 'white';
    bd = rectOf(boardEl);
    const pos = (el) => {
      const sq = toks(el).map(x => /^square-([1-8])([1-8])$/.exec(x)).find(Boolean);
      return sq ? sqName(+sq[1] - 1, +sq[2] - 1) : null;
    };
    for (const p of qa(boardEl, S.pieces)) {
      const t = toks(p);
      if (t.indexOf('dragging') >= 0) { out.uncertain.push('dragging'); continue; }
      const pc = t.map(x => /^([wb])([pnbrqk])$/.exec(x)).find(Boolean);
      const sq = pos(p);
      if (!pc || !sq) { out.uncertain.push('piece'); continue; }
      addPiece(sq, pc[1] === 'w' ? 'white' : 'black', pc[2]);
    }
    for (const h of qa(boardEl, S.lastMove)) { const sq = pos(h); if (sq) lastSquares.push(sq); }

    // moves: figurine pieces are icon spans, so the piece letter comes from the span class
    const LET = { knight: 'N', bishop: 'B', rook: 'R', queen: 'Q', king: 'K' };
    for (const el of qa(doc, S.moves)) {
      let t = text(el);
      const fig = el.querySelector('[class*="figurine"], span[class*="icon-font-chess"]');
      if (fig) { const k = toks(fig).map(x => x.split('-')[0]).find(x => LET[x]); if (k) t = LET[k] + t; }
      t = cleanSan(t);
      if (SAN.test(t)) out.moves.push(t);
    }
    // clocks
    const clocks = { white: null, black: null, running: null };
    let any = false;
    for (const c of qa(doc, S.clocks)) {
      const t = toks(c), color = t.indexOf('clock-white') >= 0 ? 'white' : t.indexOf('clock-black') >= 0 ? 'black' : null;
      if (!color) continue;
      any = true;
      clocks[color] = secs(text(c));
      if (t.indexOf('clock-player-turn') >= 0) clocks.running = color;       // (verify)
    }
    if (any) out.clocks = clocks;
    // game type, from the URL first
    const isComp = /^\/(play\/computer|game\/computer|play\/bots)/.test(path) || /^\/practice/.test(path);
    out.hints.vs_computer = isComp;
    out.hints.puzzle = /^\/puzzles/.test(path);
    out.hints.analysis = /^\/(analysis|a\/)/.test(path) || /^\/library|^\/explorer/.test(path);
    out.opponent = text(q(doc, S.opponent)).slice(0, 60);
    if (!isComp && q(doc, S.botTags)) out.hints.vs_computer = true;
    if (/^\/(game\/(live|daily)|play\/online|live|daily)/.test(path)) out.hints.rated = null;   // rated flag not exposed: unknown
    // end of game, promotion
    const go = q(doc, S.gameOver);
    if (go) { out.over = true; out.result = normResult(text(q(doc, S.gameOverTitle) || go)); }
    const pr = q(doc, S.promotion);
    if (pr) {
      out.promotion.open = true;
      for (const pe of qa(pr, S.promoPiece)) {
        const pc = toks(pe).map(x => /^([wb])([qrbn])$/.exec(x)).find(Boolean);
        if (pc) { const r = rectOf(pe); out.promotion.choices[pc[2]] = { x: r.x + r.w / 2, y: r.y + r.h / 2 }; }
      }
    }
    return true;
  }

  if (!(site === 'lichess' ? readLichess() : readChesscom())) return out;
  out.orientation = orientation;
  out.pieces = pieces;
  out.board_rect = bd;
  out.squares = squaresMap();
  if (!bd || !bd.w) out.uncertain.push('geometry');

  // ---- last move, side to move
  if (lastSquares.length >= 2) {
    // the mover's piece stands on the destination; with two highlights decide which one holds it
    let from = lastSquares[0], to = lastSquares[1];
    if (!occupied[to] && occupied[from]) { const t = from; from = to; to = t; }
    out.last_move = { from, to };
  }
  const sideFromLast = out.last_move && occupied[out.last_move.to] ? (occupied[out.last_move.to].color === 'white' ? 'b' : 'w') : null;
  const sideFromMoves = out.moves.length ? (out.moves.length % 2 ? 'b' : 'w') : null;
  const sideFromClock = out.clocks && out.clocks.running ? (out.clocks.running === 'white' ? 'w' : 'b') : null;
  const placement = (() => {
    const rows = [];
    for (let r = 7; r >= 0; r--) {
      let row = '', empty = 0;
      for (let f = 0; f < 8; f++) {
        const p = occupied[sqName(f, r)];
        if (!p) { empty++; continue; }
        if (empty) { row += empty; empty = 0; }
        row += p.color === 'white' ? p.type.toUpperCase() : p.type;
      }
      if (empty) row += empty;
      rows.push(row);
    }
    return rows.join('/');
  })();
  const START = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR';
  let side = sideFromLast || sideFromMoves || sideFromClock;
  if (!side && placement === START) side = 'w';
  if (!side) out.uncertain.push('side_to_move');
  for (const alt of [sideFromMoves, sideFromClock]) if (alt && side && alt !== side) { out.uncertain.push('side_conflict'); break; }
  out.side_to_move = side;

  // castling: rights by king and rook on home squares, minus anything the move list shows was spent
  const at = (sq, c, t) => occupied[sq] && occupied[sq].color === c && occupied[sq].type === t;
  let cast = '';
  const spent = (white) => out.moves.some((m, i) => (i % 2 === 0) === white && (/^K/.test(m) || /^O-O/.test(m)));
  if (at('e1', 'white', 'k') && !spent(true)) { if (at('h1', 'white', 'r')) cast += 'K'; if (at('a1', 'white', 'r')) cast += 'Q'; }
  if (at('e8', 'black', 'k') && !spent(false)) { if (at('h8', 'black', 'r')) cast += 'k'; if (at('a8', 'black', 'r')) cast += 'q'; }
  out.castling = cast || '-';
  if (cast && !out.moves.length && placement !== START) out.uncertain.push('castling');

  // en passant square: only when the last move was a pawn double step
  let ep = '-';
  if (out.last_move) {
    const a = out.last_move.from, b = out.last_move.to, p = occupied[b];
    if (p && p.type === 'p' && a[0] === b[0] && Math.abs(+a[1] - +b[1]) === 2) ep = a[0] + ((+a[1] + +b[1]) / 2);
  }
  out.ep = ep;
  const full = out.moves.length ? Math.floor(out.moves.length / 2) + 1 : 1;
  out.fen = side ? [placement, side, out.castling, ep, 0, full].join(' ') : null;

  out.ok = pieces.length > 0;
  if (!out.ok) out.reason = 'board has no pieces';
  return out;
}
if (typeof globalThis !== 'undefined') globalThis.nimbusReadChess = nimbusReadChess;   // loaded as a module by the service worker, where the function is not global by itself
if (typeof module !== 'undefined' && module.exports) module.exports = nimbusReadChess;
