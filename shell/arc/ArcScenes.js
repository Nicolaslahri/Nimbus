.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// Scene registry: the 26 ArcScene ids in firmware enum order, with Nimbus wording.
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

function get(id) { return byId[id] || byId["ready"] }
function ids() { return scenes.map(function (s) { return s.id }) }
