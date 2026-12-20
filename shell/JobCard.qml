pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: job
    required property var ui
    property bool floating: false
    required property var payload
    signal action(string what, var arg)
    readonly property var j: payload || ({})
    readonly property bool preview: j.state === "preview"
    readonly property bool finished: ["done", "failed", "cancelled"].includes(j.state)
    readonly property color tint: j.state === "failed" ? ui.danger : j.state === "done" ? "#80e3bc" : preview ? "#c1a6ff" : ui.cyan
    property real split: 0.5
    property bool confirming: false
    property bool sharing: false
    property string key: j.id || ""
    onKeyChanged: { confirming = false; sharing = false; split = 0.5 }
    spacing: 10
    Accessible.role: Accessible.Pane
    Accessible.name: (j.label || "Video") + ", " + (j.stage || "") + (j.percent && !finished && !preview ? ", " + j.percent + " percent" : "")

    component Caption: Text {
        style: job.floating ? Text.Outline : Text.Normal; styleColor: "#080e1b"
        color: job.ui.dim
        font.family: job.ui.sans
        font.pixelSize: Math.round(13 * job.ui.fs)
        textFormat: Text.PlainText
        elide: Text.ElideRight
    }
    component Action: NimbusButton {
        ui: job.ui
        accent: job.tint
        floating: job.floating
    }
    RowLayout {
        Layout.fillWidth: true
        spacing: 12
        Rectangle {
            visible: !job.preview && !!job.j.thumb
            implicitWidth: 88; implicitHeight: 52
            color: "#10121e"; radius: 9
            Image {
                anchors.fill: parent
                Accessible.ignored: true
                source: job.j.thumb || ""
                fillMode: Image.PreserveAspectFit
                cache: false; asynchronous: true
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 3
            Caption {
                Layout.fillWidth: true; color: job.ui.ink
                elide: Text.ElideMiddle  // keep the extension of a long file name visible
                text: job.j.label || "Video"
                font.pixelSize: Math.round(17 * job.ui.fs); font.weight: Font.DemiBold
            }
            Caption {
                Layout.fillWidth: true
                text: job.j.detail || job.j.stage || ""
                maximumLineCount: job.j.state === "failed" ? 3 : 2
                wrapMode: Text.Wrap
            }
        }
        Caption {
            text: job.finished || job.preview || !job.j.percent ? job.j.stage || "" : job.j.percent + "%"
            Layout.maximumWidth: 120; Layout.alignment: Qt.AlignTop
            color: job.tint; font.pixelSize: Math.round(16 * job.ui.fs); font.weight: Font.DemiBold; font.features: { "tnum": 1 }
        }
        Action {
            visible: job.finished
            fallback: "×"; symbol: "close"; hint: "Dismiss job"
            onClicked: job.action("dismiss", job.key)
        }
    }
    RowLayout {
        visible: job.preview && !!job.j.count
        Layout.fillWidth: true
        Action { text: "‹"; hint: "Previous shot"; onClicked: job.action("previous",job.key) }
        Caption {
            text: "Shot " + ((job.j.shot || 0) + 1) + " of " + (job.j.count || 1)
            color: job.tint; font.weight: Font.DemiBold
        }
        Action { text: "›"; hint: "Next shot"; onClicked: job.action("next",job.key) }
        Caption {
            Layout.fillWidth: true; horizontalAlignment: Text.AlignRight
            text: job.j.approve !== "Grade copy" ? "One grade per shot" :
                  job.j.basic ? "Lumetri may approximate the preview" : "Requires a writable Lumetri LUT"
        }
    }
    Rectangle {
        id: compare
        objectName: "compare"
        visible: job.preview && !!job.j.before
        Layout.fillWidth: true; implicitHeight: 176
        color: "#0a0b13"; clip: true
        // Keyboard: Tab to the comparison, Left/Right move the divider, Home/End jump to either side.
        activeFocusOnTab: true
        border.width: activeFocus ? 2 : 0; border.color: job.ui.ink
        Accessible.role: Accessible.Slider
        Accessible.name: "Before and after comparison"
        Accessible.description: Math.round(job.split * 100) + " percent before"
        Keys.onLeftPressed: job.split = Math.max(0, job.split - 0.05)
        Keys.onRightPressed: job.split = Math.min(1, job.split + 0.05)
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Home) { job.split = 0; event.accepted = true }
            else if (event.key === Qt.Key_End) { job.split = 1; event.accepted = true }
        }
        Image {
            anchors.fill: parent
            source: compare.visible ? job.j.thumb : ""
            fillMode: Image.PreserveAspectFit; cache: false
        }
        Item {
            width: parent.width * job.split; height: parent.height; clip: true
            Image {
                width: compare.width; height: compare.height
                source: compare.visible ? job.j.before : ""
                fillMode: Image.PreserveAspectFit; cache: false
            }
        }
        Repeater {
            model: ["Before", "After"]
            Rectangle {
                required property string modelData
                required property int index
                x: index ? compare.width - width - 9 : 9; y: 8
                color: "#cc10111c"; radius: 7; width: 62; height: 24
                Caption { anchors.centerIn: parent; text: parent.modelData; color: "white"; font.pixelSize: Math.round(12 * job.ui.fs) }
            }
        }
        Rectangle {
            x: job.split * parent.width - 1; width: 2; height: parent.height; color: "white"
            Rectangle {
                anchors.centerIn: parent; radius: 14; width: 28; height: 28
                Caption { anchors.centerIn: parent; text: "↔"; color: "#111421"; font.pixelSize: Math.round(18 * job.ui.fs) }
            }
        }
        MouseArea {
            anchors.fill: parent; cursorShape: Qt.SplitHCursor
            onPressed: m => { compare.forceActiveFocus(Qt.MouseFocusReason); job.split = m.x / width }
            onPositionChanged: m => { if (pressed) job.split = Math.max(0, Math.min(1, m.x / width)) }
        }
    }
    RowLayout {
        visible: !job.finished
        Layout.fillWidth: true
        Repeater {
            model: (job.j.stages || []).length
            ColumnLayout {
                id: segment
                required property int index
                Layout.fillWidth: true; Layout.preferredWidth: 1; spacing: 6
                Rectangle {
                    Layout.fillWidth: true; implicitHeight: 4; radius: 2; color: "#33455171"
                    Rectangle {
                        height: parent.height; radius: 2; color: job.tint
                        width: parent.width * (segment.index < job.j.index ? 1 : segment.index === job.j.index ?
                               (job.preview ? 1 : Math.max(0.06, (job.j.percent || 0)/100)) : 0)
                        Behavior on width { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
                    }
                }
                Caption {
                    Layout.fillWidth: true
                    text: (segment.index < job.j.index ? "✓  " : "") + job.j.stages[segment.index]
                    color: segment.index === job.j.index ? job.tint : job.ui.dim
                }
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true
        visible: !job.finished || !!job.j.output
        Caption {
            Layout.fillWidth: true
            text: job.confirming ? (job.j.sidecar ? "Delete video and subtitles?" : "Delete the output file?") : job.preview ? (job.j.reviewHint ? job.j.reviewHint : job.sharing ? "Share stills?" : "Drag to compare") :
                  [job.j.stage, job.j.speed, job.j.eta].filter(Boolean).join("  ·  ")
        }
        Action { visible: !job.finished && !job.j.committing; text: "Cancel"; onClicked: job.action("cancel", job.key) }
        Action { visible: job.preview && !!job.j.review; text: job.sharing ? "Send stills" : "AI review"
            hint: "Send the request, measurements and two stills to the selected AI for up to two review rounds"
            onClicked: { if (job.sharing) job.action("review", job.key); job.sharing = !job.sharing } }
        Action { visible: job.preview && !job.j.reviewHint; text: "Stats"; onClicked: job.action("stats", job.key) }
        Action { visible: job.preview && !job.j.reviewHint; text: "Scopes"; onClicked: job.action("scopes", job.key) }
        Action { visible: job.preview && !!job.j.canExport; text: "Save LUT"
            hint: "Save this preview as a .cube file instead of rendering"
            onClicked: job.action("export", job.key) }
        Action { visible: job.preview; primary: true; text: job.j.approve || "Render"; onClicked: job.action("render", job.key) }
        Action { visible: !!job.j.output; text: job.confirming ? "Keep" : "Show in folder"
            onClicked: { if (job.confirming) job.confirming = false; else job.action("folder", job.key) } }
        Action { visible: !!job.j.output; text: job.confirming ? "Delete output" : "Undo"; accent: job.ui.danger
            onClicked: { if (job.confirming) job.action("undo", job.key); job.confirming = !job.confirming } }
        Action { visible: !!job.j.output && !job.confirming; primary: true; text: "Open"; onClicked: job.action("open", job.key) }
    }
}
