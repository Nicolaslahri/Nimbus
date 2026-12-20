// A small pill beside the orb: what the listener is doing ("Listening for a follow-up", "Not listening until 14:32")
// and, for a few seconds after Nimbus ignored something, why ("ignored: TV audio"). Quiet by design: it only shows
// for the odd states, for a peek, or while the orb is hovered. Click-through: the bar's input mask never includes it.
// The same file lives in shell/ and windows/ (keep them identical); `ui` is the bar's root item.
import QtQuick

Item {
    id: chip
    property var ui
    property string family: ui ? ui.sans : "sans"

    readonly property string st: ui ? ui.lstate : "loading"
    readonly property var info: ui ? ui.lstateInfo : ({})
    readonly property bool odd: ["muted", "privacy", "call", "paused", "recovering", "enrolling", "ptt", "loading"].indexOf(st) >= 0
    readonly property bool peeking: ui ? ui.peekLabel !== "" : false

    function pad(n) { return n < 10 ? "0" + n : "" + n }
    function clock(epoch) { const d = new Date(epoch * 1000); return pad(d.getHours()) + ":" + pad(d.getMinutes()) }
    function describe() {
        const s = chip.st, i = chip.info || ({})
        let t
        switch (s) {
        case "loading": t = "Starting to listen…"; break
        case "listening": t = "Listening"; break
        case "hearing": t = "Hearing you"; break
        case "thinking": t = "Working out who that was for"; break
        case "followup": t = "Listening for a follow-up"; break
        case "speaking": t = "Speaking"; break
        case "working": t = "Working, say stop to stop"; break
        case "muted": t = i.until ? "Not listening until " + chip.clock(i.until) : "Not listening"; break
        case "privacy": t = "Privacy mode, not listening"; break
        case "call": t = "On a call, not listening"; break
        case "paused": t = "Paused"; break
        case "recovering": t = "Reconnecting the microphone…"; break
        case "enrolling": t = "Learning your voice (" + (i.have || 0) + "/" + (i.need || 3) + ")"; break
        case "ptt": t = "Push to talk only"; break
        default: t = ""
        }
        if (t !== "" && i.only_me && ["listening", "followup", "hearing"].indexOf(s) >= 0) t += ", your voice only"
        else if (t !== "" && i.strict && s === "listening") t += ", strict (" + (i.strict === "game" ? "game" : "TV or music") + ")"
        return t
    }
    // dot colour per state
    function dotColor() {
        switch (chip.st) {
        case "hearing": return "#83e4fa"
        case "thinking": case "working": return "#bdaaff"
        case "followup": return "#83e4fa"
        case "speaking": return "#ffca89"
        case "muted": case "privacy": case "call": case "paused": return "#ff899c"
        case "recovering": case "loading": case "enrolling": return "#ffca89"
        case "ptt": return "#b0b4ce"
        default: return "#b0b4ce"
        }
    }

    readonly property string text: peeking ? "ignored: " + ui.peekLabel
                                 : (odd || (ui && ui.orbHovered)) ? describe() : ""
    visible: text !== ""
    opacity: visible ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: 180 } }
    implicitWidth: pill.width
    implicitHeight: pill.height

    Rectangle {
        id: pill
        width: label.implicitWidth + 28; height: 26; radius: 13
        color: "#f51b1d30"; border.color: "#24ffffff"; border.width: 1
        Rectangle {
            id: dot
            x: 10; anchors.verticalCenter: parent.verticalCenter
            width: 7; height: 7; radius: 3.5
            color: chip.peeking ? "#b0b4ce" : chip.dotColor()
        }
        Text {
            id: label
            x: 22; anchors.verticalCenter: parent.verticalCenter
            text: chip.text
            color: chip.peeking ? "#b0b4ce" : "#f5f5ff"
            font.family: chip.family; font.pixelSize: 12
        }
    }
}
