// Nimbus navigation extras: label-colour scan, play / pause / stop with read-back, timeline zoom.
// ES3 ExtendScript (no let/const/arrows). Every function returns _ok(data) / _err(message).
// Transport ideas adapted from ayushozha/AdobePremiereProMCP (MIT): QE player.play / stop / startPlayback.

var NIMBUS_NP_EPS = 0.0005;

function _nimbusNpSeq() {
    return app.project ? app.project.activeSequence : null;
}

// Playhead in seconds (ticks are exact, so use them when the Time object has them).
function _nimbusNpHead(seq) {
    return _nimbusSecs(_nimbusTry(function () { return seq.getPlayerPosition(); }, 0));
}

function _nimbusNpId(seq) {
    var id = String(_nimbusTry(function () { return seq.sequenceID; }, ""));
    return id !== "" ? id : String(_nimbusTry(function () { return seq.name; }, "sequence"));
}

function _nimbusNpFps(seq) {
    var timebase = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return timebase > 0 ? Math.round(254016000000 / timebase * 1000) / 1000 : 30;
}

// Playhead, frame rate and sequence id only: the cheap read for back / forward / spots / pause.
function nimbusNavplusHead() {
    var seq = _nimbusNpSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    return _ok({ playhead: _nimbusNpHead(seq), fps: _nimbusNpFps(seq), sequenceId: _nimbusNpId(seq) });
}

function _nimbusNpQE() {
    try {
        app.enableQE();
        var q = qe.project.getActiveSequence();
        return q ? q : null;
    } catch (e) { return null; }
}

// Wait a little so the host can move the playhead (ExtendScript has $.sleep, not setTimeout).
function _nimbusNpSleep(ms) {
    try { $.sleep(ms); } catch (e) { /* not available in the test host */ }
}

// ---- label colours -----------------------------------------------------------------------------
// label: 0-15 (Premiere's label colour index) or -1 for "tell me what is in use".
// Returns every clip carrying that label (start, end, track) plus how many clips carry each label.
function nimbusNavplusLabels(label) {
    var seq = _nimbusNpSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var want = Number(label);
    if (isNaN(want)) want = -1;
    var clips = [], inUse = {};
    var kinds = ["video", "audio"];
    for (var k = 0; k < kinds.length; k++) {
        var tracks = (kinds[k] === "video") ? seq.videoTracks : seq.audioTracks;
        for (var t = 0; t < tracks.numTracks; t++) {
            var tr = tracks[t];
            for (var i = 0; i < tr.clips.numItems; i++) {
                var c = tr.clips[i];
                var lab = Number(_nimbusTry(function () { return c.projectItem.getColorLabel(); }, -1));
                if (lab < 0 || isNaN(lab)) continue;
                inUse[String(lab)] = (inUse[String(lab)] || 0) + 1;
                if (lab === want) {
                    clips.push({
                        kind: kinds[k], track: t, index: i,
                        name: String(_nimbusTry(function () { return c.name; }, "")),
                        start: _nimbusSecs(c.start), end: _nimbusSecs(c.end), label: lab
                    });
                }
            }
        }
    }
    return _ok({
        playhead: _nimbusNpHead(seq), fps: _nimbusNpFps(seq), sequenceId: _nimbusNpId(seq),
        clips: clips, inUse: inUse
    });
}

// ---- transport ---------------------------------------------------------------------------------
// specJson: {fromSeconds: n|null, speed: n, inToOut: bool}. Starts playback and checks the playhead really moves.
function nimbusNavplusPlay(specJson) {
    var spec;
    try { spec = (typeof specJson === "string") ? JSON.parse(specJson) : specJson; } catch (e) { return _err("Invalid spec: " + e.message); }
    var seq = _nimbusNpSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var speed = Number(spec.speed);
    if (isNaN(speed) || speed === 0) speed = 1;
    var q = _nimbusNpQE();
    if (!q || !q.player) return _err("Premiere's playback control (QE) is not available in this version");
    var startedAt = _nimbusNpHead(seq);
    var from = null;
    if (spec.inToOut) {
        from = _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, 0));
    } else if (spec.fromSeconds !== null && spec.fromSeconds !== undefined) {
        from = Number(spec.fromSeconds);
    }
    if (from !== null && !isNaN(from)) {
        try { seq.setPlayerPosition(_secondsToTime(from).ticks); } catch (e1) { return _err("Could not move the playhead: " + e1.message); }
    }
    var before = _nimbusNpHead(seq);
    var method = "";
    try { q.player.play(speed); method = "player.play"; }
    catch (e2) {
        try {
            if (speed !== 1) return _err("Premiere would not play at speed " + speed + ": " + e2.message);
            q.player.startPlayback(); method = "player.startPlayback";
        } catch (e3) { return _err("Premiere refused to start playback: " + e3.message); }
    }
    _nimbusNpSleep(350);
    var after = _nimbusNpHead(seq);
    var moved = speed > 0 ? (after > before + NIMBUS_NP_EPS) : (after < before - NIMBUS_NP_EPS);
    return _ok({ playing: moved, verified: moved, method: method, speed: speed, startedAt: startedAt, from: before, now: after,
        sequenceId: _nimbusNpId(seq), fps: _nimbusNpFps(seq),
        reason: moved ? "" : "the playhead did not move (end of the sequence, or Premiere is busy)" });
}

// Pause playback where it is. Tries stop, then play(0), then the toggle, checking after each that the playhead stopped.
function nimbusNavplusStop() {
    var seq = _nimbusNpSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var q = _nimbusNpQE();
    if (!q || !q.player) return _err("Premiere's playback control (QE) is not available in this version");
    var a = _nimbusNpHead(seq);
    _nimbusNpSleep(160);
    var b = _nimbusNpHead(seq);
    var wasPlaying = Math.abs(b - a) > NIMBUS_NP_EPS;
    var method = "", stopped = !wasPlaying;
    if (wasPlaying) {
        var tries = ["stop", "pause0", "toggle"];
        for (var i = 0; i < tries.length && !stopped; i++) {
            try {
                if (tries[i] === "stop") q.player.stop();
                else if (tries[i] === "pause0") q.player.play(0);
                else q.player.startPlayback();
                method = tries[i];
            } catch (e2) { continue; }
            _nimbusNpSleep(200);
            var p1 = _nimbusNpHead(seq);
            _nimbusNpSleep(160);
            var p2 = _nimbusNpHead(seq);
            stopped = Math.abs(p2 - p1) <= NIMBUS_NP_EPS;
        }
    }
    return _ok({ wasPlaying: wasPlaying, stopped: stopped, verified: stopped, method: method,
        position: _nimbusNpHead(seq), fps: _nimbusNpFps(seq), sequenceId: _nimbusNpId(seq) });
}

// ---- timeline zoom -----------------------------------------------------------------------------
// mode: fit | selection | in | out. Tries the QE call first, then the menu command by name.
// Premiere gives no way to read the zoom back, so verified is always false: the caller must say "asked", not "did".
var NIMBUS_NP_ZOOM_MENU = {
    fit: ["Zoom to Sequence", "Zoom to Fit", "Fit Sequence to Window", "Zoom to Fit Sequence"],
    selection: ["Zoom to Selection", "Zoom Selection"],
    "in": ["Zoom In"],
    out: ["Zoom Out"]
};

function nimbusNavplusZoom(mode, times) {
    var seq = _nimbusNpSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    mode = String(mode || "fit");
    var n = Number(times);
    if (isNaN(n) || n < 1) n = 1;
    if (n > 8) n = 8;
    var tried = [];
    var q = _nimbusNpQE();
    var qeName = (mode === "fit") ? "zoomToFit" : (mode === "selection") ? "zoomToSelection" : "";
    if (q && qeName && typeof q[qeName] === "function") {
        try { q[qeName](); return _ok({ requested: true, verified: false, method: "qe." + qeName, mode: mode }); }
        catch (e) { tried.push("qe." + qeName + ": " + e.message); }
    } else if (qeName) { tried.push("qe." + qeName + ": missing"); }
    var names = NIMBUS_NP_ZOOM_MENU[mode];
    if (!names) return _err("Unknown zoom mode: " + mode);
    if (!app.findMenuCommandId || !app.executeCommand) {
        tried.push("menu commands: not available");
        return _err("This Premiere version gives scripts no timeline zoom (" + tried.join("; ") + "). Press \\ in the timeline to fit.");
    }
    for (var i = 0; i < names.length; i++) {
        var id = 0;
        try { id = app.findMenuCommandId(names[i]); } catch (e2) { id = 0; }
        if (!id) { tried.push("menu " + names[i] + ": not found"); continue; }
        try {
            for (var r = 0; r < n; r++) app.executeCommand(id);
            return _ok({ requested: true, verified: false, method: "menu:" + names[i], mode: mode, times: n });
        } catch (e3) { tried.push("menu " + names[i] + ": " + e3.message); }
    }
    return _err("Premiere did not accept a timeline zoom (" + tried.join("; ") + "). Press \\ in the timeline to fit.");
}
