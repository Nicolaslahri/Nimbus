import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Camera. One switch per camera feature, all off by default: nothing here is granted by a feature itself.
// Instant apply: each change goes to the daemon ({cmd:"camera", op, ...}) and it answers with camera_settings,
// which the host binds back into `st`.
// Out: camera({op:"grant"|"revoke"|"cloud"|"ledger_persist"|"ledger_clear"|"forget_face"|"kill"|"clear"|"state", ...}).
Item {
    id: root

    // ---- in ----
    property var st: ({ features: [], killed: false, cloud_target: null, error: "", ledger: { persist: false } })
    property bool loading: false

    // ---- out ----
    signal camera(var msg)

    property string cloudAsk: ""   // the feature whose "frames leave this computer" notice is open
    readonly property var features: (st && st.features) || []
    readonly property var asked: features.find(f => f.id === cloudAsk) || null
    readonly property var target: (st && st.cloud_target) || null
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Camera settings")

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        root.camera({ op: "state" })
    }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            Label { Layout.fillWidth: true; text: qsTr("Camera"); role: "title"; Accessible.role: Accessible.Heading }

            Banner {
                Layout.fillWidth: true
                severity: root.st.killed ? "warning" : "info"
                title: root.st.killed ? qsTr("The camera is switched off") : qsTr("Off until you turn a feature on")
                text: root.st.killed ? qsTr("Nothing can use it until you turn it back on.")
                    : root.features.length === 0 ? qsTr("No camera features are installed yet.")
                    : qsTr("A dot shows whenever the camera is reading frames. Frames stay on this computer unless you allow a cloud model for a feature.")
                actionText: root.st.killed ? qsTr("Turn camera back on") : ""
                onAction: root.camera({ op: "clear", confirmed: true })
            }

            Banner {
                visible: !!root.st.error
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Camera problem")
                text: root.st.error || ""
            }

            // ------------------------------------------------ features
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                visible: root.features.length > 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Features") }
                Repeater {
                    model: root.features
                    delegate: ColumnLayout {
                        id: feat
                        required property var modelData
                        Layout.fillWidth: true
                        spacing: 0
                        SettingRow {
                            Layout.fillWidth: true
                            title: feat.modelData.title || feat.modelData.id
                            description: feat.modelData.description || ""
                            enabled: !root.st.killed
                            onActivated: sw.toggle()
                            Toggle {
                                id: sw
                                objectName: "camSwitch_" + feat.modelData.id
                                implicitWidth: 40
                                Binding on checked { value: feat.modelData.enabled === true }
                                Accessible.name: feat.modelData.title || feat.modelData.id
                                onToggled: root.camera({ op: checked ? "grant" : "revoke", feature: feat.modelData.id })
                            }
                        }
                        SettingRow {
                            visible: feat.modelData.enabled === true && feat.modelData.cloud_capable === true
                            Layout.fillWidth: true
                            Layout.leftMargin: Theme.sp.xl
                            title: qsTr("Send frames to a cloud model")
                            description: feat.modelData.cloud && root.target
                                ? qsTr("Frames go to %1 on %2").arg(root.target.model).arg(root.target.host)
                                : root.target ? qsTr("Frames stay on this computer") : qsTr("No cloud model is set up")
                            onActivated: cl.toggle()
                            Toggle {
                                id: cl
                                implicitWidth: 40
                                enabled: !!root.target || feat.modelData.cloud === true
                                Binding on checked { value: feat.modelData.cloud === true }
                                Accessible.name: qsTr("Send frames to a cloud model")
                                onToggled: {
                                    if (!checked) root.camera({ op: "cloud", feature: feat.modelData.id, on: false })
                                    else { checked = false; root.cloudAsk = feat.modelData.id }   // only after the notice
                                }
                            }
                        }
                    }
                }
            }

            // Data leaves the computer only after this notice names the model and the host.
            Banner {
                visible: root.asked !== null && !!root.target
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Send camera frames to the cloud?")
                text: root.asked && root.target
                    ? qsTr("Each frame %1 looks at will be sent to %2 on %3. The camera dot turns amber while this is on.")
                        .arg(root.asked.title || root.asked.id).arg(root.target.model).arg(root.target.host)
                    : ""
                actionText: qsTr("Send frames")
                dismissible: true
                onAction: { root.camera({ op: "cloud", feature: root.cloudAsk, on: true, ack: true }); root.cloudAsk = "" }
                onDismissed: root.cloudAsk = ""
            }

            // ------------------------------------------------ history and control
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("History") }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Keep camera history on this computer")
                    description: qsTr("A daily tally of which feature used the camera and for how long. No pictures, no names. Say \"what used the camera\" to see it.")
                    onActivated: hist.toggle()
                    Toggle {
                        id: hist
                        implicitWidth: 40
                        Binding on checked { value: !!(root.st.ledger && root.st.ledger.persist) }
                        Accessible.name: qsTr("Keep camera history on this computer")
                        onToggled: root.camera({ op: "ledger_persist", on: checked })
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Button { text: qsTr("Forget my face"); iconName: "face_retouching_off"; onClicked: root.camera({ op: "forget_face" }) }
                Button { text: qsTr("Clear history"); iconName: "delete_history"; onClicked: root.camera({ op: "ledger_clear" }) }
                Button {
                    visible: root.st.killed !== true
                    objectName: "cameraOff"
                    text: qsTr("Camera off")
                    iconName: "videocam_off"
                    variant: "danger"
                    Accessible.description: qsTr("Switches the camera off for every feature until you turn it back on")
                    onClicked: root.camera({ op: "kill" })
                }
                Button {
                    visible: root.st.killed === true
                    text: qsTr("Turn camera back on")
                    iconName: "videocam"
                    Accessible.description: qsTr("Features stay off until you enable them")
                    onClicked: root.camera({ op: "clear", confirmed: true })
                }
            }
        }
    }
}
