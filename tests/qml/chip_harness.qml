// Offscreen render of ListenChip in every state. Run by tests/test_listen_ui.py:
//   QT_QPA_PLATFORM=offscreen qml6 chip_harness.qml <output directory for the PNGs>
import QtQuick
import QtQuick.Window
import "../../shell"

Window {
    id: top
    visible: true; width: 360; height: 60; color: "#10131f"
    Item {
    id: win
    anchors.fill: parent
    property var cases: [
        { name: "listening",  s: "listening", info: {},                         peek: "",         hover: false },
        { name: "hover",      s: "followup",  info: {},                         peek: "",         hover: true },
        { name: "muted",      s: "muted",     info: { until: 1766154720 },      peek: "",         hover: false },
        { name: "peek",       s: "listening", info: {},                         peek: "TV audio", hover: false },
        { name: "enrolling",  s: "enrolling", info: { have: 1, need: 3 },       peek: "",         hover: false },
        { name: "onlyme",     s: "followup",  info: { only_me: true },          peek: "",         hover: true },
        { name: "strict",     s: "listening", info: { strict: "media" },        peek: "",         hover: true },
        { name: "call",       s: "call",      info: {},                         peek: "",         hover: false }
    ]
    property int idx: 0
    QtObject {
        id: ui
        property string lstate: "listening"
        property var lstateInfo: ({})
        property string peekLabel: ""
        property bool orbHovered: false
        property string sans: "sans"
    }
    Rectangle { anchors.fill: parent; color: "#10131f" }
    ListenChip { id: chip; ui: ui; x: 12; y: 17 }

    function apply(c) {
        ui.lstate = c.s; ui.lstateInfo = c.info; ui.peekLabel = c.peek; ui.orbHovered = c.hover
    }
    Timer {
        id: step; interval: 120; repeat: true; running: true
        property bool shot: false
        onTriggered: {
            if (win.idx >= win.cases.length) { step.stop(); Qt.quit(); return }
            const c = win.cases[win.idx]
            if (!shot) { win.apply(c); shot = true; return }
            const args = Qt.application.arguments
            const dir = args[args.length - 1]
            win.grabToImage(function(r) {
                r.saveToFile(dir + "/out_" + c.name + ".png")
                console.log("CHIP " + c.name + " | visible=" + chip.visible + " | text=" + chip.text)
            })
            shot = false
            win.idx++
        }
    }
}
}
