import QtQuick
import "ResultArt.js" as Art
import "../HeroLogic.js" as HL

// One face for the floating orb, both command bars and the activity island.
// The parent routes clicks after its drag threshold. The dial never grabs the pointer.
Item {
    id: face
    required property var payload
    property var dataIn: payload || ({})
    readonly property string kind: HL.dialKind(dataIn)
    property int maxFps: 30
    property bool paused: false
    property bool interactive: false
    readonly property bool controls: interactive && width >= 108
    readonly property bool copyable: kind === "calc" || kind === "convert"
    readonly property bool currency: kind === "convert" && / [A-Z]{3}$/.test(dataIn.from) && / [A-Z]{3}$/.test(dataIn.to)
    readonly property bool flowing: countdown || playing || copyable || sky || analog || calendar ||
        ["agenda","notes","mail","inbox","reminder","ring","shot"].includes(kind) ||
        (kind==="system" && width>=78) ||
        kind==="answer" || (kind==="job" && ["running","rendering"].includes(dataIn.state))
    readonly property bool calendar: kind==="date" || kind==="event"
    readonly property bool analog: kind==="clock"
    readonly property bool sky: kind==="weather"
    readonly property bool crowded: media && controls
    readonly property bool hasSymbols: Qt.fontFamilies().includes("Material Symbols Rounded")
    function actionAt(x,y) {
        if (!controls || y < height*.57 || y > height*.815) return null
        const offset = x / width - .5
        if (media && Math.abs(offset) < .325) return ["media",offset < -.11 ? "previous" : offset > .11 ? "next" : "toggle"]
        if (copyable && Math.abs(offset)<.19) return ["copy",String(kind === "calc" ? dataIn.result : dataIn.to)]
        return null
    }
    property bool reduced: false
    property string family: "sans"
    property real now: Date.now() / 1000
    property real phase: 0
    readonly property bool media: kind === "media"
    readonly property bool playing: media && !!dataIn.playing
    readonly property bool countdown: kind === "timer" || kind === "reminder"
    readonly property real remaining: Math.max(0,(dataIn.ends || dataIn.at || 0)-now)
    readonly property real duration: dataIn.len || 0
    readonly property real elapsed: Math.min(duration,Math.max(0,(dataIn.pos || 0)+(playing ? now-(dataIn.t0 || now) : 0)))
    readonly property real fraction: Math.max(0,Math.min(1,
        kind === "timer" ? remaining/Math.max(1,dataIn.total || remaining) :
        media && duration ? elapsed/duration :
        kind === "job" ? (dataIn.percent || 0)/100 :
        kind === "system" ? ((dataIn.rows || [])[0]?.pct || 0)/100 : 1))
    readonly property string label: ({
        clock:"TIME",date:"TODAY",event:"UP NEXT",mail:"UNREAD",agenda:"AGENDA",inbox:"INBOX",
        timer:"TIMER", reminder:"REMINDER", ring:"ALERT", media:playing ? "PLAYING" : "PAUSED",
        calc:dataIn.expr || "Result", convert:dataIn.from || "Convert", weather:"WEATHER", notes:"NOTES", shot:"CAPTURE",
        job:"PROGRESS", system:dataIn.rows?.[0]?.label || "SYSTEM", answer:"NIMBUS", info:"INFO"
    })[kind] || "NIMBUS"
    readonly property string value: {
        switch (kind) {
        case "timer": case "reminder": return clock(Math.ceil(remaining))
        case "clock": case "date": case "event": return dataIn.title || ""
        case "inbox": return String(dataIn.title || "").match(/^\d+/)?.[0] || String(dataIn.items?.length || 0)
        case "answer": return String(dataIn.text || "")
        case "agenda": return dataIn.items?.[0] === "Nothing planned" ? "0" : String(dataIn.items?.length || 0)
        case "mail": return String(dataIn.title || "").match(/^\d+/)?.[0] || String(dataIn.items?.length || 0)
        case "media": if (crowded) return dataIn.title || dataIn.player || "Music"
                      return duration ? clock(Math.floor(elapsed)) : playing ? "♫" : "Ⅱ"
        case "weather": return dataIn.temp + "°"
        case "calc": return String(dataIn.result ?? "")
        case "convert": return dataIn.to || ""
        case "system": return dataIn.rows?.length ? dataIn.rows[0].pct+"%" : "—"
        case "job": return dataIn.state === "failed" ? "!" : dataIn.state === "done" ? "✓" : Math.round(fraction*100)+"%"
        case "notes": return String((dataIn.items || []).length)
        case "ring": return dataIn.kind === "timer" ? "00:00" : "!"
        case "shot": return "✓"
        default: return "N"
        }
    }
    // Never elide a digit. The surrounding card keeps the exact source and
    // result if a line can't fit here at a readable size.
    readonly property int readableSize: Math.max(11, Math.round(width * .08))
    TextMetrics {
        id: sourceWidth
        font.family: face.family; font.pixelSize: face.readableSize; font.weight: Font.DemiBold
        text: face.copyable ? face.label : ""
    }
    TextMetrics {
        id: resultWidth
        font.family: face.family; font.pixelSize: face.readableSize; font.weight: Font.Medium
        font.features: { "tnum": 1 }
        text: face.copyable ? face.value : ""
    }
    readonly property bool wideSource: copyable && (sourceWidth.advanceWidth > width*.60 || /[\r\n]/.test(label))
    readonly property bool wideResult: copyable && (resultWidth.advanceWidth > width*.73 || /[\r\n]/.test(value))
    readonly property string shownLabel: !wideSource && !wideResult ? label :
        currency ? label.slice(-3) + " → " + value.slice(-3) : kind === "calc" ? "RESULT" : "UNITS"
    TextMetrics {
        id: amountWidth
        font: resultWidth.font
        text: face.currency ? face.value.slice(0,-4) : ""
    }
    TextMetrics {
        id: compactWidth
        font: resultWidth.font
        text: face.wideResult ? HL.compactDecimal(face.currency ? amountWidth.text : face.value) : ""
    }
    readonly property string shownValue: !wideResult ? value :
        currency && amountWidth.advanceWidth <= width*.73 ? amountWidth.text :
        compactWidth.text && compactWidth.advanceWidth <= width*.73 ? compactWidth.text :
        kind === "calc" ? "=" : "⇄"
    function clock(s) {
        const h=Math.floor(s/3600)
        return (h ? h+":" : "") + String(Math.floor(s/60)%60).padStart(2,"0")+":"+String(s%60).padStart(2,"0")
    }
    onPayloadChanged: {
        now = Date.now()/1000
        copied.stop()
    }
    function showCopied() { if (controls && copyable) copied.restart() }
    Timer { id: copied; interval: 1350 }
    onPausedChanged: if (!paused) now = Date.now()/1000
    onVisibleChanged: if (visible) now = Date.now()/1000
    Timer {
        interval: 250; repeat: true
        running: face.visible && !face.paused && (face.countdown || face.playing)
        onTriggered: face.now = Date.now()/1000
    }
    Timer {
        // Advance by real elapsed time even when the compositor drops frames.
        property real previous: 0
        interval: Math.ceil(1000 / Math.max(1, Math.min(30, face.maxFps)))
        repeat: true
        running: face.visible && !face.paused && face.flowing && !face.reduced
        onRunningChanged: previous = Date.now()
        onTriggered: {
            const ms = Date.now()
            face.phase += Math.max(0,Math.min(64,ms-previous))*.001*(face.media ? 2.1 : 1)
            previous = ms
        }
    }
    onPhaseChanged: rim.requestPaint()
    onDataInChanged: rim.requestPaint()
    onCrowdedChanged: rim.requestPaint()
    onFractionChanged: rim.requestPaint()
    onKindChanged: {
        rim.requestPaint()
        if (visible && !reduced && kind) settle.restart()
    }
    property real tickShift: 0
    onTickShiftChanged: rim.requestPaint()
    NumberAnimation {
        id: settle
        target: face; property: "tickShift"; from: -.24; to: 0
        duration: 320; easing.type: Easing.OutCubic
    }
    onPlayingChanged: rim.requestPaint()
    onReducedChanged: {
        if (reduced) { settle.stop(); tickShift = 0 }
        rim.requestPaint()
    }
    Canvas {
        id: rim
        anchors.fill: parent
        onPaint: Art.paint(getContext("2d"),face)
        scale: 1+face.tickShift*.36
    }
    Accessible.role: Accessible.StaticText
    Accessible.name: label + " " + value
    Text {
        anchors.centerIn: parent
        anchors.verticalCenterOffset: -face.width*(face.media ? .218 : face.copyable ? .174 : .156)
        width: parent.width*(face.copyable ? .62 : .51); horizontalAlignment: Text.AlignHCenter
        visible: face.width >= 78 && !face.crowded && !face.analog && !face.sky && !face.calendar
        height: face.width*.13; verticalAlignment: Text.AlignVCenter
        text: face.copyable ? face.shownLabel : face.label.toUpperCase(); textFormat: Text.PlainText; elide: Text.ElideRight
        font.family: face.family; font.pixelSize: Math.max(8,face.width*(face.copyable ? .10 : .068))
        fontSizeMode: Text.HorizontalFit; minimumPixelSize: face.copyable ? face.readableSize : 9
        font.letterSpacing: face.copyable ? 0 : face.width*.007; font.weight: Font.DemiBold
        color: face.currency ? "#ffcb8d" : face.kind==="system" ? "#78efcf" : "#94e9ff"
    }
    Text {
        anchors.centerIn: parent
        anchors.verticalCenterOffset: face.width * (face.crowded ? -.068 : face.analog ? .141 : face.calendar ? -.064 : face.copyable || face.width < 78 ? 0 : .025)
        width: parent.width*(face.copyable ? .75 : face.calendar || face.kind==="system" ? .56 : .62); horizontalAlignment: Text.AlignHCenter
        height: face.width*.26; verticalAlignment: Text.AlignVCenter
        text: face.shownValue; textFormat: Text.PlainText; elide: Text.ElideRight
        font.family: face.family; font.pixelSize: face.width*(face.crowded ? .13 : face.kind === "calc" ? .20 : face.analog ? .14 : .21)
        fontSizeMode: Text.HorizontalFit; minimumPixelSize: face.crowded ? 12 : face.copyable ? face.readableSize : 9
        font.weight: Font.Medium; font.features: { "tnum": 1 }
        color: "#f1f7ff"
    }
    Text {
        anchors.centerIn: parent
        anchors.verticalCenterOffset: face.width*(face.crowded ? .04 : face.analog ? .253 : face.calendar ? .116 : face.sky ? .204 : .187)
        visible: face.kind !== "notes"
        width: parent.width*.49; horizontalAlignment: Text.AlignHCenter
        text: {
            switch(face.kind) {
            case "media": return face.crowded ? face.dataIn.artist || face.dataIn.player || "" : face.dataIn.title || ""
            case "weather": return face.dataIn.cond || ""
            case "timer": case "reminder": return face.dataIn.label || ""
            case "clock": case "date": case "event": return face.dataIn.text || ""
            case "agenda": return "Events"
            case "inbox": case "mail": return "Messages"
            case "notes": return face.dataIn.added ? "Saved" : "Items"
            case "job": return face.dataIn.stage || ""
            case "convert": return face.controls ? "" : face.currency ? "Currency" : "Units"
            default: return ""
            }
        }
        fontSizeMode: Text.HorizontalFit; minimumPixelSize: 8
        textFormat: Text.PlainText; elide: Text.ElideRight
        font.family: face.family; font.pixelSize: Math.max(8,face.width*.069)
        color: "#c2b4ff"
    }

    // Keep these visual controls inside the host's circular hit region.
    Repeater {
        model: face.crowded ? 3 : 0
        delegate: Rectangle {
            required property int index
            width: face.width*.192; height: width; radius: width/2
            x: face.width*(.5 + (index-1)*.218)-width/2
            y: face.height*.684-height/2
            color: index===1 ? "#83e4fa" : "transparent"
            Text {
                anchors.centerIn: parent
                font.family: face.hasSymbols ? "Material Symbols Rounded" : face.family
                font.pixelSize: face.width*.135
                color: parent.index===1 ? "#081222" : "#eff5ff"
                text: face.hasSymbols ? ["skip_previous",face.playing ? "pause" : "play_arrow","skip_next"][parent.index]
                                      : ["⏮",face.playing ? "Ⅱ" : "▶","⏭"][parent.index]
            }
        }
    }
    Text {
        visible: face.controls && face.copyable
        anchors.centerIn: parent
        anchors.verticalCenterOffset: face.height*.18
        color: face.currency ? "#ffcb8d" : face.kind==="system" ? "#78efcf" : "#94e9ff"
        font.family: face.family; font.pixelSize: Math.max(9,face.width*.075)
        text: copied.running ? "Copied" : "Copy"
    }
}
