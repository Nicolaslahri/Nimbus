pragma ComponentBehavior: Bound
// Run-time gate for a scheduled job: a live countdown ring, then it runs (or is held when nobody confirmed it).
// `now` is seconds since the epoch, ticked by the host; `payload.t0` is when the card arrived.
import QtQuick
import QtQuick.Layouts

RowLayout {
    id: cd
    required property var ui
    required property var payload
    property real now: Date.now() / 1000
    property color tone: ui.cyan
    signal action(string what, var arg)
    readonly property var p: payload || ({})
    readonly property real total: Math.max(1, p.countdown_s || 30)
    readonly property real remaining: Math.max(0, Math.min(total, total - (now - (p.t0 || now))))
    readonly property bool risky: !!(p.risk && p.risk.length > 0)
    readonly property color accent: risky ? "#ffca89" : tone
    spacing: 18

    Item {
        implicitWidth: 76; implicitHeight: 76
        Canvas {
            id: ring
            objectName: "ring"
            anchors.fill: parent
            property real frac: cd.remaining / cd.total
            onFracChanged: requestPaint()
            onPaint: {
                const c = getContext("2d"); c.reset()
                c.lineWidth = 6; c.lineCap = "round"
                c.strokeStyle = "#24ffffff"
                c.beginPath(); c.arc(width / 2, height / 2, width / 2 - 6, 0, Math.PI * 2); c.stroke()
                c.strokeStyle = cd.accent
                c.beginPath()
                c.arc(width / 2, height / 2, width / 2 - 6, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac)
                c.stroke()
            }
        }
        Text {
            objectName: "secs"
            anchors.centerIn: parent; text: Math.ceil(cd.remaining)
            font.family: cd.ui.sans; font.pixelSize: 26; font.weight: Font.DemiBold; color: cd.ui.ink
            font.features: { "tnum": 1 }
        }
    }
    ColumnLayout {
        Layout.fillWidth: true; spacing: 4
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
            text: "Scheduled job in " + Math.ceil(cd.remaining) + " s"
            font.family: cd.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold; color: cd.accent
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            textFormat: Text.PlainText
            text: cd.p.name || "Scheduled job"
            font.family: cd.ui.sans; font.pixelSize: 20; font.weight: Font.DemiBold; color: cd.ui.ink
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            textFormat: Text.PlainText
            text: cd.p.summary || ""
            font.family: cd.ui.sans; font.pixelSize: 13; color: cd.ui.dim
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            visible: cd.risky || !!cd.p.will_hold
            text: cd.p.will_hold ? "Not confirmed when it was set up, so it will wait for you instead of running."
                                 : "Needs care: " + (cd.p.risk || []).join(", ")
            font.family: cd.ui.sans; font.pixelSize: 12; color: "#ffca89"
        }
    }
    ColumnLayout {
        spacing: 6
        NimbusButton {
            objectName: "cancelBtn"
            ui: cd.ui; accent: cd.ui.danger; primary: true; text: "Cancel"; symbol: "stop"; fallback: "■"
            hint: "Cancel this run"
            onClicked: cd.action("job_cancel", cd.p.id)
        }
        NimbusButton {
            objectName: "runNowBtn"
            ui: cd.ui; accent: cd.accent; selected: true; text: "Run now"; symbol: "play_arrow"; fallback: "▶"
            visible: !cd.p.will_hold && !cd.risky
            onClicked: cd.action("job_run_now", cd.p.id)
        }
        NimbusButton {
            objectName: "skipBtn"
            ui: cd.ui; accent: cd.accent; text: "Skip once"; visible: !!cd.p.recurring
            onClicked: cd.action("job_skip_once", cd.p.id)
        }
    }
}
