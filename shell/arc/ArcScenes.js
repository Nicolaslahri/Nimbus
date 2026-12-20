.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// Scene registry: the 26 ArcScene ids in firmware enum order, then the 14 Nimbus-only scenes from scenes/more/, with Nimbus wording.
// Each entry: {index, id, title, subtitle, params, enter, prepare, node, mark, hold, paletteRGB, accent}
// Adding/changing a scene means editing only its scenes/<id>.js file.

.import "ArcPalette.js" as P
.import "scenes/paired.js" as S00
.import "scenes/thinking.js" as S01
.import "scenes/screenshot.js" as S02
.import "scenes/powershell.js" as S03
.import "scenes/click.js" as S04
.import "scenes/type.js" as S05
.import "scenes/shortcut.js" as S06
.import "scenes/scroll.js" as S07
.import "scenes/applaunch.js" as S08
.import "scenes/speaking.js" as S09
.import "scenes/fault.js" as S10
.import "scenes/complete.js" as S11
.import "scenes/wifi.js" as S12
.import "scenes/tunnel.js" as S13
.import "scenes/ready.js" as S14
.import "scenes/waiting.js" as S15
.import "scenes/ignition.js" as S16
.import "scenes/ota.js" as S17
.import "scenes/listening.js" as S18
.import "scenes/userspeaking.js" as S19
.import "scenes/muted.js" as S20
.import "scenes/dormant.js" as S21
.import "scenes/desktop.js" as S22
.import "scenes/reconnecting.js" as S23
.import "scenes/waking.js" as S24
.import "scenes/switching.js" as S25
// ---- additional scenes (scenes/more/), indexes 26+
.import "scenes/more/countdown.js" as M00
.import "scenes/more/alarm.js" as M01
.import "scenes/more/notebook.js" as M02
.import "scenes/more/loop-scroll.js" as M03
.import "scenes/more/lens.js" as M04
.import "scenes/more/doc-scan.js" as M05
.import "scenes/more/vault.js" as M06
.import "scenes/more/pay.js" as M07
.import "scenes/more/otp.js" as M08
.import "scenes/more/clone.js" as M09
.import "scenes/more/learn.js" as M10
.import "scenes/more/eq.js" as M11
.import "scenes/more/handoff.js" as M12
.import "scenes/more/offline.js" as M13

var scenes = []
var byId = {}

function entry(index, m) {
    var p = m.params || {}
    var rgb = P.resolve(p.palette)
    var e = {
        index: index, id: m.id, title: m.title, subtitle: m.subtitle, params: p,
        enter: m.enter, prepare: m.prepare, node: m.node, mark: m.mark || null, titleFor: m.titleFor || null,
        hold: p.hold || 0, paletteRGB: rgb, accent: rgb.accent
    }
    scenes.push(e)
    byId[m.id] = e
    return e
}

    entry(0, S00)
    entry(1, S01)
    entry(2, S02)
    entry(3, S03)
    entry(4, S04)
    entry(5, S05)
    entry(6, S06)
    entry(7, S07)
    entry(8, S08)
    entry(9, S09)
    entry(10, S10)
    entry(11, S11)
    entry(12, S12)
    entry(13, S13)
    entry(14, S14)
    entry(15, S15)
    entry(16, S16)
    entry(17, S17)
    entry(18, S18)
    entry(19, S19)
    entry(20, S20)
    entry(21, S21)
    entry(22, S22)
    entry(23, S23)
    entry(24, S24)
    entry(25, S25)
    entry(26, M00)
    entry(27, M01)
    entry(28, M02)
    entry(29, M03)
    entry(30, M04)
    entry(31, M05)
    entry(32, M06)
    entry(33, M07)
    entry(34, M08)
    entry(35, M09)
    entry(36, M10)
    entry(37, M11)
    entry(38, M12)
    entry(39, M13)

function get(id) { return byId[id] || byId["ready"] }
function ids() { return scenes.map(function (s) { return s.id }) }
