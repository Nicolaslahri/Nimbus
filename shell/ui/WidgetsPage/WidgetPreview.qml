import QtQuick
import ".."
import "../c"

// A quiet schematic of what a widget looks like (shapes, not live data). Decorative, hidden from screen readers.
Rectangle {
    id: root
    property string type: ""
    property bool dimmed: false
    readonly property string kind: {
        var t = type.toLowerCase()
        if (/clock|time|date/.test(t)) return "time"
        if (/system|monitor|cpu|gauge/.test(t)) return "gauge"
        if (/pomodoro|timer|countdown|exam/.test(t)) return "timer"
        if (/playing|music|media/.test(t)) return "now"
        if (/weather|usd|inr|bitcoin|price|stock|rate/.test(t)) return "value"
        if (/todo|notes|agenda|hacker|github|news|list/.test(t)) return "list"
        return "generic"
    }
    readonly property color ink: Theme.strokeStrong
    readonly property color soft: Theme.stroke
    radius: Theme.r.sm
    color: Theme.surfaceInput
    border.width: 1
    border.color: Theme.stroke
    clip: true
    opacity: dimmed ? 0.5 : 1
    Behavior on opacity { NumberAnimation { duration: Motion.base } }
    Accessible.ignored: true

    // time
    Column {
        visible: root.kind === "time"
        anchors.centerIn: parent; spacing: 6
        Text { anchors.horizontalCenter: parent.horizontalCenter; text: "10:42"; color: Theme.text
            font: Type.font("hero"); renderType: Text.NativeRendering }
        Rectangle { anchors.horizontalCenter: parent.horizontalCenter; width: 72; height: 6; radius: 3; color: root.soft }
    }
    // gauge: three bars
    Column {
        visible: root.kind === "gauge"
        anchors.centerIn: parent; spacing: 10; width: parent.width - 32
        Repeater {
            model: [0.62, 0.38, 0.8]
            delegate: Item {
                required property real modelData
                width: parent.width; height: 8
                Rectangle { anchors.fill: parent; radius: 4; color: root.soft }
                Rectangle { width: parent.width * modelData; height: parent.height; radius: 4; color: root.ink }
            }
        }
    }
    // timer: ring
    Canvas {
        visible: root.kind === "timer"
        anchors.centerIn: parent; width: Math.min(parent.height - 20, 64); height: width
        property color c1: root.ink
        property color c2: root.soft
        onC1Changed: requestPaint(); onC2Changed: requestPaint(); onWidthChanged: requestPaint()
        onPaint: {
            var g = getContext("2d"); g.reset()
            var r = width / 2 - 4
            g.lineWidth = 6; g.lineCap = "round"
            g.strokeStyle = c2; g.beginPath(); g.arc(width / 2, height / 2, r, 0, Math.PI * 2); g.stroke()
            g.strokeStyle = c1; g.beginPath(); g.arc(width / 2, height / 2, r, -Math.PI / 2, Math.PI * 0.7); g.stroke()
        }
    }
    // now playing
    Row {
        visible: root.kind === "now"
        anchors.centerIn: parent; spacing: 12
        Rectangle { width: 44; height: 44; radius: Theme.r.xs; color: root.soft
            Icon { anchors.centerIn: parent; name: "music_note"; size: 20; color: root.ink } }
        Column {
            anchors.verticalCenter: parent.verticalCenter; spacing: 7
            Rectangle { width: 76; height: 7; radius: 3; color: root.ink }
            Rectangle { width: 52; height: 6; radius: 3; color: root.soft }
            Rectangle { width: 76; height: 3; radius: 2; color: root.soft
                Rectangle { width: 28; height: 3; radius: 2; color: root.ink } }
        }
    }
    // value
    Column {
        visible: root.kind === "value"
        anchors.centerIn: parent; spacing: 6
        Text { anchors.horizontalCenter: parent.horizontalCenter; text: "84.2"; color: Theme.text
            font: Type.font("numeral"); renderType: Text.NativeRendering }
        Rectangle { anchors.horizontalCenter: parent.horizontalCenter; width: 56; height: 6; radius: 3; color: root.soft }
    }
    // list
    Column {
        visible: root.kind === "list"
        anchors.centerIn: parent; spacing: 9; width: parent.width - 32
        Repeater {
            model: [0.9, 0.7, 0.8]
            delegate: Row {
                required property real modelData
                spacing: 8
                Rectangle { width: 8; height: 8; radius: 4; anchors.verticalCenter: parent.verticalCenter; color: root.ink }
                Rectangle { width: (parent.parent.width - 16) * modelData; height: 6; radius: 3; anchors.verticalCenter: parent.verticalCenter; color: root.soft }
            }
        }
    }
    Icon { visible: root.kind === "generic"; anchors.centerIn: parent; name: "widgets"; size: 24; color: root.ink }
}
