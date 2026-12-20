.pragma library
// cards_beats: the "Cards" group of the bloom prototype (design/orb-bloom/Bloom.qml, Cards 134-153) mapped onto the real card
// kinds and ui state. Pure logic, no drawing, node-testable (tests/morph/cards_beats.test.js).
//
//   fromCard(d, ui)   a daemon `card` event (ui.card.type) -> a beat, or null when this file does not own that kind,
//                     or { skip: true } when the card is already said another way (the profile switch is a toast)
//   fromUi(ui, ctx)   state that is not a card: ui.grants, ui.diagnose, the Premiere panel, a cart warning -> a beat or null
//   profileToast(p, prev)  ui.profile change -> the notice the Toast draws, or null
//   satellites(ui)    what keeps running (ui.liveItems(), ui.bgJobs) -> [{ id, kind, label, ... }]
//
// A beat is the plain object BloomBeats.js documents; acts are { t, k, d } and every k is a kind BloomStage.runAct already
// emits or the new "cards" kind that shell/bloom/cards_intent.js answers.

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function act(t, k, d) { return { t: t, k: k, d: d || {} } }
function card(t, name, arg, extra) { return act(t, "card", Object.assign({ name: name, arg: arg === undefined ? null : arg }, extra || {})) }
function cx(t, op, d) { return act(t, "cards", Object.assign({ op: op }, d || {})) }
function mk(id, o) {
    var b = { id: id, group: "Cards", scene: "", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0, hot: false }
    for (var k in o) b[k] = o[k]
    return b
}
function base(path) { var s = str(path).replace(/\\/g, "/").split("/"); return s[s.length - 1] || "" }
function join(parts) { return parts.filter(function (x) { return str(x) !== "" }).join("  ·  ") }
function plural(n, one, many) { return n + " " + (n === 1 ? one : many) }
function cut(s, n) { s = str(s).replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : s }

// ---------------------------------------------------------------- cards
function fromCard(d, ui, ctx) {
    if (!d) return null
    var t = str(d.type)
    switch (t) {
    case "timeline": {
        // rows are moments you can pick: all are picked at first (as the prototype draws them), a click puts one aside, and the
        // buttons act on the picked ones ("Delete 3", "Jump" to the first). ctx.deselected is the stage's { id: true } of those put aside.
        var items = d.items || []
        var off = (ctx && ctx.deselected) || {}
        var shown = items.slice(0, 5)
        var picked = shown.filter(function (i) { return !off[str(i.id)] })
        var tacts = []
        if (picked.length > 0) tacts.push(card("Delete " + picked.length, "timeline_ask_delete", picked.map(function (i) { return i.id })))
        if (picked.length > 0) tacts.push(card("Jump", "timeline_jump", picked[0].id))
        return mk("screen-timeline", { scene: "notebook", label: "Screen timeline" + (d.label ? "  ·  " + d.label : ""), sub: items.length ? cut(items[0].snippet, 90) : "",
            rows: shown.map(function (i) {
                return { text: str(i.title || i.app), note: str(i.when), state: off[str(i.id)] ? "todo" : "pick", toggle: true, pick: act("Pick", "tsel", { id: str(i.id) }) }
            }),
            acts: tacts, dismissable: true })
    }
    case "timeline_confirm": {
        var n = num(d.count)
        var ids = d.ids && d.ids.length ? d.ids : null
        return mk("timeline-delete", { scene: "vault", label: "Delete " + plural(n, "moment", "moments") + "?", text: str(d.text) || "They leave the timeline for good.",
            acts: [act("Keep", "dismiss", {}), card("Delete " + n, "timeline_purge", ids)], needsAnswer: true })
    }
    case "journal": {
        var its = d.items || []
        return mk("what-i-changed", { scene: "notebook", label: str(d.title) || "What I changed today", sub: its.length ? "Pick one to undo it" : "",
            text: its.length ? "" : "Nothing changed lately.",
            rows: its.slice(0, 6).map(function (i) {
                return i.undone ? { text: str(i.text), note: "undone", state: "done" }
                                : { text: str(i.text), note: str(i.when), state: "pick", pick: card("Undo", "journal_undo", i.id) }
            }),
            acts: d.can_undo_all ? [card("Undo all", "journal_undo_task", d.task)] : [], dismissable: true })
    }
    case "clip": {
        var secs = num(d.seconds), mb = num(d.bytes) / 1048576
        return mk("clipped", { scene: "screenshot", label: "Clipped" + (d.game ? "  ·  " + d.game : ""),
            text: secs > 0 ? "The last " + Math.round(secs) + " seconds are saved." : (str(d.title) || base(d.path)),
            sub: join([num(d.height) > 0 ? Math.round(num(d.height)) + "p" : "", mb > 0 ? (mb >= 10 ? Math.round(mb) : Math.round(mb * 10) / 10) + " MB" : ""]) || base(d.path),
            acts: [card("Delete", "clip_delete", { path: d.path, confirm: true }), card("Folder", "open", d.folder), card("Premiere", "clip_premiere", d.path), card("Open", "open", d.path)],
            dismissable: true })
    }
    case "scam": {
        var lvl = str(d.level), why = (d.reasons || []).slice(0, 2)
        var scene = lvl === "scam" || lvl === "suspicious" ? "fault" : lvl === "ok" ? "complete" : "ready"
        return mk("scam-check", { scene: scene, label: lvl === "scam" ? "This looks like a scam" : (str(d.title) || "Scam check"), text: cut(d.text, 140), sub: join(why.length ? why : [str(d.tip)]),
            rows: [], acts: [act("Copy", "copy", { text: str(d.text) })], dismissable: true, hot: false })
    }
    case "scamguard":
        return mk("scam-guard", { scene: "fault", label: str(d.title) || "Someone may be controlling this computer", text: cut(d.text, 150),
            acts: [card("I started it", "scam_ignore", d.key)].concat(d.contact === true ? [card("Tell my contact", "scam_notify", d.key)] : [], [card("End session", "scam_end", d.key)]),
            needsAnswer: true, hot: true })
    case "watch": {
        var ws = d.items || []
        if (ws.length === 1) {
            var w = ws[0]
            var state = str(w.state)
            return mk("price-watch", { scene: "pay", label: str(d.title || "Wishlist") + "  ·  " + str(w.label), plain: true, value: str(w.value),
                sub: state === "error" ? "can’t read the page right now" : state === "hit" ? "done: " + str(w.target)
                   : join([w.low ? "Lowest " + w.low : "", w.high ? "highest " + w.high : "",
                           w.week_pct !== undefined && num(w.week_pct) !== 0 ? (num(w.week_pct) < 0 ? "down " : "up ") + Math.abs(Math.round(num(w.week_pct))) + "% this week" : "",
                           state === "stopped" ? "stopped" : "tell me on " + str(w.target)]),
                acts: (state === "stopped" ? [] : [card("Stop watching", "watch_stop", w.id)]).concat([card("Open page", "watch_open", w.id)]), dismissable: true })
        }
        return mk("price-watch", { scene: "pay", label: str(d.title || "Wishlist"), sub: plural(ws.length, "page", "pages"),
            rows: ws.slice(0, 5).map(function (w2) { return { text: str(w2.label), note: str(w2.value), state: "pick", pick: card("Open page", "watch_open", w2.id) } }), dismissable: true })
    }
    case "home": {
        var on = d.on === true
        return mk("home-devices", { scene: "wifi", label: "Home", text: "", rows: [{ text: str(d.title), note: str(d.text), bar: d.toggle ? (on ? 1 : 0) : undefined, state: d.toggle ? "pick" : "done",
                pick: d.toggle ? card(on ? "Turn off" : "Turn on", "ha_toggle", d.entity) : undefined }],
            acts: d.toggle ? [card(on ? "Turn off" : "Turn on", "ha_toggle", d.entity)] : [], dismissable: true })
    }
    case "notes": {
        // a list of home devices (homeassistant.list_card): a row each with its level bar, and "Everything off"
        var devs = d.devices || []
        if (devs.length === 0) return null
        return mk("home-devices", { scene: "wifi", label: "Home", rows: devs.slice(0, 6).map(function (x) {
                return { text: str(x.name), note: str(x.state), bar: x.level === null || x.level === undefined ? undefined : num(x.level), state: typeof x.on === "boolean" ? "pick" : "done",
                    pick: typeof x.on === "boolean" ? card(x.on ? "Turn off" : "Turn on", "ha_toggle", x.id) : undefined }
            }), acts: (d.all_off || []).length ? [card("Everything off", "ha_all_off", d.all_off)] : [], dismissable: true })
    }
    case "camera_ledger": {
        if (d.mode === "selftest")
            return mk("camera-use", { scene: "lens", label: str(d.title) || "Camera self test", text: str(d.headline), sub: str(d.sub),
                rows: (d.checks || []).slice(0, 6).map(function (c) { return { text: str(c.label), note: str(c.note), state: c.ok ? "done" : "now" } }), dismissable: true })
        var tiles = d.tiles || [], top = 1
        tiles.forEach(function (x) { top = Math.max(top, num(x.count)) })
        return mk("camera-use", { scene: "lens", label: "Camera use  ·  today", text: str(d.headline), sub: str(d.sub),
            rows: tiles.slice(0, 5).map(function (x) { return { text: str(x.title), note: str(x.seconds) + (x.cloud ? "  ·  cloud" : ""), bar: Math.max(0.04, num(x.count) / top) } }),
            acts: tiles.length ? [act("Clear history", "submit", { text: "clear camera history" })] : [], dismissable: true })
    }
    case "maker": {
        return mk("maker-helper", { scene: "lens", label: join(["Maker helper", d.total ? "step " + d.step + " of " + d.total : ""]), text: str(d.text), sub: str(d.note) || "Hold the board up when you are done",
            acts: [card("End", "maker_end", null), card("Next", "maker_next", null), card(d.checking ? "Checking…" : "Check with camera", "maker_check", null)] })
    }
    case "reframe": {
        var st = str(d.state)
        var a = []
        if (st === "confirm_save") a = [card("Cancel", "dismiss", null), card("Save JSON", "reframe_save", d.id)]
        else if (st === "saved") a = [card("Show folder", "open", str(d.json_path).replace(/\/[^\/]*$/, ""))]
        else a = [card("Preview", "reframe_preview", d.id), card("Save JSON", "reframe_save", d.id), card("Apply to timeline", "reframe_apply", d.id)]
        return mk("reframing-a-video", { scene: "doc-scan", label: "Reframe  ·  " + str(d.aspect), text: str(d.text) || (num(d.keys) + " keyframes, " + str(d.name)),
            sub: st === "applied" ? "Applied" : st === "saved" ? "Saved" : st === "confirm_save" ? "Save the track to a file?" : "Ready to apply", acts: a })
    }
    case "sketch": {
        var ask = d.confirm || null
        var regions = (d.regions || []).slice(0, 6).join(", ")
        if (d.save_to && !ask)          // one beat, as the prototype draws it: the sub says where Save puts it, so pressing Save is the yes
            return mk("sketch-to-page", { scene: "doc-scan", label: "Sketch to page", text: "Your sketch is a web page now.", sub: "Save to " + str(d.save_to) + "?",
                acts: [act("Cancel", "dismiss", {}), card("Open preview", "sketch_preview", d.id), card("Save", "sketch_save_here", d.id)] })
        if (d.saved && !ask)
            return mk("sketch-to-page", { scene: "doc-scan", label: "Sketch to page", text: "Your sketch is a web page now.", sub: "Saved to " + str(d.saved),
                acts: [card("Open preview", "sketch_preview", d.id)], dismissable: true })
        return mk("sketch-to-page", { scene: "doc-scan", label: "Sketch to page", text: ask ? "Save this page to " + str(ask.path) + "?" : "Your sketch is a web page now.",
            sub: ask ? "" : join([str(d.style_label), regions]),
            acts: ask ? [card("Cancel", "sketch_save_cancel", d.id), card("Save", "sketch_save_ok", d.id)]
                      : [act("Copy code", "copy", { text: str(d.code) }), card("Open preview", "sketch_preview", d.id), card("Save", "sketch_save", d.id)], needsAnswer: !!ask })
    }
    case "suggest_skill": {
        var ex = (d.examples || [])[0]
        return mk("save-as-a-skill", { scene: "learn", label: str(d.title) || "Save this as a skill?", text: ex ? "“" + cut(ex, 80) + "”" : "",
            sub: "The " + plural((d.steps || []).length, "step", "steps") + " I just did, ready to run again by name",
            acts: [card("Not now", "skill_suggest_dismiss", d.id), card("Save", "skill_suggest_accept", d.id)] })
    }
    case "demo_review": {
        var steps = d.steps || []
        var saved = d.state === "saved"
        return mk("checking-what-it-learned", { scene: "learn", label: "Did I get this right?", text: d.name ? "“" + str(d.name) + "”" : "", sub: (d.warnings || [])[0] ? str(d.warnings[0]) : "",
            rows: steps.slice(0, 5).map(function (s) { return { text: str(s.summary), state: s.sensitive ? "todo" : "done" } }),
            acts: [cx("Fix a step", "settings", { section: "learned" }),
                   saved && d.item_id ? cx("Yes, keep it", "learn", { what: "confirm", id: d.item_id }) : act("Yes, keep it", "submit", { text: "save it" })] })
    }
    case "concept_ask":
        return mk("a-word-to-explain", { scene: "waiting", label: str(d.text) || "What do you mean?", sub: str(d.hint) || "Tell me once and I will remember", input: true, hint: "It means…", wantsKeys: true,
            acts: (d.buttons || []).map(function (b) { return act(str(b.label), "submit", { text: str(b.say) }) }) })
    case "info":
        // a profile switch the daemon also says as a card: the toast says it, so the pill stays out of the way
        if (/^Switched automatically/.test(str(d.text)) && /mode$/.test(str(d.title))) return { skip: true }
        return null
    }
    return null
}

// ---------------------------------------------------------------- state that is not a card
function checkTone(s) { return s === "ok" ? "done" : s === "fail" ? "now" : s === "warn" ? "now" : "todo" }
function fixAct(f, id) { return f && f.label ? cx(str(f.label), "diagnose_fix", { fix: f }) : null }

function fromUi(ui, ctx) {
    if (!ui) return null
    ctx = ctx || {}
    // a cart that no longer matches what was approved, or a browser that left the shop (shop_warning_card.qml's model)
    var wh = ui.walletHost, wc = wh ? wh.confirm : null
    if (wc && (wc.kind === "cart_changed" || wc.kind === "wrong_site")) {
        var fs = wc.findings || [], wrong = wc.kind === "wrong_site"
        var rows = []
        if (!wrong && wc.expected_total !== undefined && wc.total !== undefined) {
            rows.push({ text: "Expected", note: str(wc.expected_total), state: "done" }, { text: "Now", note: str(wc.total), state: "now" })
        } else {
            for (var i = 0; i < fs.length && i < 3; i++) rows.push({ text: str(fs[i].detail), state: fs[i].severity === "block" ? "now" : "todo" })
        }
        return mk("the-cart-changed", { scene: "pay", label: wrong ? "Wrong site" : "The cart changed",
            text: wrong ? "The browser is not on " + (str(wc.merchant) || "the shop") + ". Nothing was filled." : "The total is not what you approved.",
            sub: wrong ? "Nothing has been paid" : "", rows: rows, acts: [cx("Stop order", "cart_stop", {})].concat(wrong ? [] : [cx("Review cart", "cart_review", {})]), needsAnswer: true, hot: true })
    }
    // folder access (the "show folder access" panel): rows are folders you can pick, Remove takes the picked ones away, Add a folder asks for a path
    if (ui.showGrants === true && ui.grants) {
        var g = ui.grants, folders = (g.folders || []).concat(g.always || []), caps = g.capabilities || {}
        var names = { files: "Files", browser: "Browser", mail: "Messages", shell: "Shell commands", screen: "Screen control" }
        var gsel = ctx.grantSel || {}
        var off = Object.keys(names).filter(function (k) { return caps[k] === false }).map(function (k) { return names[k] + " off" })
        var chosen = folders.filter(function (f) { return gsel[f] === true })
        if (ctx.addingFolder === true)
            return mk("folder-access-add", { scene: "vault", label: "Folder access", sub: "Type the folder Nimbus may use", input: true, hint: "A folder, like ~/Projects/coast",
                addFolder: true, wantsKeys: true, acts: [act("Cancel", "gadd", { on: false })] })
        var frows = folders.slice(0, 4).map(function (f) {
            return { text: str(f), note: (g.always || []).indexOf(f) >= 0 ? "always" : "read and write", state: gsel[f] === true ? "now" : "done", toggle: true, pick: act("Pick", "gsel", { path: f }) }
        })
        return mk("folder-access", { scene: "vault", label: "Folder access", sub: g.working ? "Working folder for this task: " + str(g.working) : join(off.length ? off : ["Anything else asks you first"]),
            rows: frows, acts: [cx("Export log", "grants", { msg: { op: "export" } }),
                                cx("Remove", "grants_remove", { paths: chosen }), act("Add a folder", "gadd", { on: true })], dismissable: true })
    }
    // "Test my setup"
    if (ui.diagnose) {
        var res = ui.diagnose, checks = res.checks || [], sm = res.summary || {}
        var crow = checks.slice(0, 5).map(function (c) { return { text: str(c.title), note: str(c.status === "ok" ? c.detail : c.detail || c.status), state: checkTone(c.status) } })
        if (res.running) crow = [{ text: "Checking…", state: "now" }]
        var failed = checks.filter(function (c) { return c.status === "fail" && c.fix })[0]
        var acts = [cx("Save debug report", "diagnose_report", {}), cx("Test again", "diagnose_run", {})]
        var fx = failed ? fixAct(failed.fix) : null
        if (fx) acts.unshift(fx)
        return mk("diagnose", { scene: "reconnecting", label: str(sm.head) || "Checking Nimbus", rows: crow, acts: res.running ? [] : acts, dismissable: false })
    }
    // the Premiere companion: the typing pill knows the project, and edits Nimbus proposes wait here
    var pm = ui.premiereUi
    if (pm && pm.active === true && pm.bridge === "connected" && (ctx.typing === true || (pm.ops || []).some(function (o) { return o.status === "proposed" }))) {
        var seq = pm.sequence || {}, ops = (pm.ops || []).filter(function (o) { return o.status === "proposed" || o.status === "failed" }).slice(-4)
        var nsel = Math.max(0, Math.floor(num(pm.selected)))
        return mk("premiere", { scene: "paired", label: "Connected to Premiere" + (str(pm.project) || seq.name ? "  ·  " + join([str(pm.project), str(seq.name)]).replace("  ·  ", " · ") : ""),
            sub: nsel > 0 ? plural(nsel, "clip", "clips") + " selected" : (seq.fps ? str(seq.fps) + " fps" : ""),
            rows: ops.map(function (o) { return { text: str(o.label), note: o.status === "failed" ? "failed" : "proposed", state: o.status === "failed" ? "now" : "pick",
                pick: o.status === "proposed" ? cx("Apply", "premiere", { what: "apply", id: o.id }) : undefined } }),
            input: true, hint: "Ask Nimbus to edit", wantsKeys: true })
    }
    return null
}

// ---------------------------------------------------------------- the profile notice
function profileToast(p, prev) {
    if (!p || !p.id || !prev || !prev.id || p.id === prev.id) return null
    var how = p.auto === true ? "auto" : p.pinned === true ? "chosen by you" : ""
    return { text: "Profile: " + str(p.name), more: join([how, p.auto === true && p.summary ? cut(p.summary, 40) : ""]).replace("  ·  ", ", "), action: "Change" }
}

// ---------------------------------------------------------------- what keeps running (satellites)
// live: ui.liveItems() = [{ key, kind, d }] timers, reminders and music the user has seen and set aside; jobs: ui.bgJobs.
function satellites(live, jobs) {
    var out = []
    var i, it, d
    for (i = 0; i < (live || []).length; i++) {
        it = live[i]; d = it.d || {}
        if (it.kind === "timer") {
            var end = num(d.ends || d.at), total = Math.max(1, num(d.total, 60))
            out.push({ id: "live:" + it.key, kind: "timer", label: str(d.label) || "Timer", total: total, end: end })
        } else if (it.kind === "media" && d.playing !== false) {
            out.push({ id: "live:" + it.key, kind: "music", label: join([str(d.title), str(d.artist || d.player)]) })
        }
    }
    for (i = 0; i < (jobs || []).length; i++) {
        d = jobs[i]
        if (!d || !d.id || d.state === "done") continue
        if (d.state === "failed") out.push({ id: "bg:" + d.id, kind: "failed", label: str(d.label) || "A background job" })
        else if (d.kind === "job") out.push({ id: "bg:" + d.id, kind: "job", label: str(d.label) || "Working", pct: Math.max(0, Math.min(99, num(d.percent))) / 100 })
    }
    // failed first (it needs you), then the rest in the order they came
    out.sort(function (a, b) { return (b.kind === "failed") - (a.kind === "failed") })
    return out.slice(0, 4)
}
