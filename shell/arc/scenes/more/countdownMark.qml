// Overlay for the "countdown" scene (loaded by ArcView for card and full; the label shows at 360 only).
// Reads inp.cdLabel / inp.cdAmber that scenes/more/countdown.js writes each frame, so it follows the
// same smoothed clock as the ring. Also takes over the built-in title block (it would sit on the ring).
import QtQuick
import "../../ArcPalette.js" as P

Item {
    id: mark
    function tok(n) { var c = P.rgb(n); return Qt.rgba(c[0] / 255, c[1] / 255, c[2] / 255, 1) }
    property var arc: null                       // set by ArcView's Loader
    readonly property bool full: arc ? arc.effectivePreset === "full" : false
    property string text: "0:00"
    property real amber: 0
    readonly property color cyanInk: tok("ink")
    readonly property color amberInk: tok("amber")

    function sync() {
        var e = arc ? arc._eng : null
        if (!e) return
        var s = e.inp.cdLabel
        if (s !== undefined && s !== text) text = s
        var a = e.inp.cdAmber
        if (a !== undefined && Math.abs(a - amber) > 0.002) amber = a
    }
    Connections { target: mark.arc; function onFrameMsChanged() { mark.sync() } function onLineCountChanged() { mark.sync() } }
    Timer { interval: 250; running: mark.full; repeat: true; onTriggered: mark.sync() }

    onArcChanged: { if (arc) { sync(); arc.showTitle = false } }
    Component.onDestruction: {
        if (arc) arc.showTitle = Qt.binding(function () { return arc.effectivePreset === "full" })
    }

    Column {
        visible: mark.full
        anchors.horizontalCenter: parent.horizontalCenter
        y: parent.height * 0.5 + parent.height * 0.07
        spacing: parent.height * 0.006
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: mark.text
            color: Qt.tint(mark.cyanInk, Qt.alpha(mark.amberInk, mark.amber))
            font.pixelSize: Math.round(mark.height * 0.115)
            font.weight: Font.DemiBold
            font.letterSpacing: 1
            font.features: { "tnum": 1 }
            font.family: mark.arc && mark.arc.titleFont !== "" ? mark.arc.titleFont : Qt.application.font.family
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: "COUNTDOWN"
            color: mark.arc ? mark.arc.textDim : tok("dim")
            font.pixelSize: Math.round(mark.height * 0.034)
            font.letterSpacing: 2.2
            font.family: mark.arc && mark.arc.titleFont !== "" ? mark.arc.titleFont : Qt.application.font.family
        }
    }
}
