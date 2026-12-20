import QtQuick

// Layered ribbons, sampled only while the bar is on screen.
Canvas {
    id: wave
    required property var ui
    // Nimbus talking back: a calmer, warmer ribbon, only while it is actually speaking.
    readonly property bool talking: ui.speaking === true && !ui.listening && !ui.hearing
    property real amplitude: ui.listening || ui.hearing ? 5 + Math.min(1, ui.level * 2) * 17
                           : talking ? 6 + Math.min(1, ui.speakLevel) * 8 : ui.busy ? 12 : 8
    Behavior on amplitude { NumberAnimation { duration: 100 } }
    property real phase: 0
    property real gain: 1   // scales the ribbons so a short canvas does not clip them
    Timer {
        // Animates only while listening, hearing or working; idle it is drawn once and stays still (a Canvas is
        // painted on the CPU, and repainting it 20 times a second for nothing made the Windows bar sluggish).
        readonly property bool live: wave.ui.listening || wave.ui.hearing || wave.ui.busy || wave.talking
        interval: live ? 33 : 50
        running: wave.visible && wave.opacity > 0 && live
        repeat: true
        onTriggered: {
            wave.phase = (wave.phase + (wave.ui.busy ? 0.13 : wave.ui.listening ? 0.09 : wave.talking ? 0.07 : 0.035)) % (Math.PI * 4)
            wave.requestPaint()
        }
    }
    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        const g = ctx.createLinearGradient(0, 0, width, 0)
        const hc = wave.ui.hc === true  // high contrast: plain white ribbons on pure black, no tinted blends
        g.addColorStop(0, hc ? "rgba(255,255,255,0)" : talking ? "rgba(255,210,147,0)" : "rgba(110,210,255,0)")
        g.addColorStop(0.32, hc ? "#ffffff" : talking ? "#ffd293" : "#79dcff")
        g.addColorStop(0.65, hc ? "#ffffff" : talking ? "#ffb4ca" : "#bc9cff")
        g.addColorStop(0.84, hc ? "#ffffff" : talking ? "#ffc9a8" : "#f0b8ff")
        g.addColorStop(1, hc ? "rgba(255,255,255,0)" : talking ? "rgba(255,180,202,0)" : "rgba(197,156,255,0)")
        ctx.strokeStyle = g
        for (let j = 0; j < 9; j++) {
            ctx.beginPath()
            ctx.lineWidth = j === 0 || j === 8 ? 1.35 : 0.8
            ctx.globalAlpha = j === 0 || j === 8 ? 0.92 : 0.38
            for (let x = 0; x <= width; x += 3) {
                const t = x / width
                const a = Math.sin(Math.PI * t)
                const y = height / 2 + amplitude * gain * a * a * (Math.sin(16 * t + phase + j * 0.39)
                        + 0.44 * Math.sin(27 * t - phase * 1.5 + j * 0.15))
                if (x === 0) ctx.moveTo(x, y)
                else ctx.lineTo(x, y)
            }
            ctx.stroke()
        }
    }
    onTalkingChanged: requestPaint()
    onAmplitudeChanged: if (!visible || opacity === 0) return; else if (!(ui.listening || ui.hearing || ui.busy || talking)) requestPaint()
    Component.onCompleted: requestPaint()
    onWidthChanged: requestPaint()
    Connections { target: wave.ui; function onHcChanged() { wave.requestPaint() } }
}
