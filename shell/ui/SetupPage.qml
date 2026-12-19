import QtQuick
import QtQuick.Layouts
import "OnboardingWizard"
import "SetupPage"

// Settings > Setup. One row per onboarding step with a status badge and one button, a banner when the brain
// is missing, the privacy summary, and the two footer actions. Look tokens only (see OnboardingWizard/Look.qml).
//
// In : ob            the latest `onboarding` event {version, phase, steps[{id,status,detail?,reason?,code?,fix?}], repair[]}
//      osName        "windows" | "linux"  (diagnostics only)
//      providerName  "Claude" ... the brain in use, for the privacy card; "" = none yet
//      localOnly     true when the brain is a local server
// Out: setupFix(id)            ui.send("setup_fix", {id})
//      openWizard(step, mode)  mode "single" = that screen only, then back here; "full" = from welcome, nothing hidden
//      runFullSetup()          same as openWizard("welcome", "full")
//      command(cmd)            any other Copy fixCommand (open_url:, perm_open_settings:, rescan:, ...)
//      diagnosticsCopied()
// Page contract (SettingsWindow/SettingsPage.qml): sectionId, query, embedded, focusSetting(key).
Item {
    id: root
    property var ob: ({})
    property string osName: ""
    property string providerName: ""
    property bool localOnly: false
    property string sectionId: ""
    property string query: ""
    property bool embedded: false
    property bool copied: false

    signal setupFix(string id)
    signal openWizard(string step, string mode)
    signal runFullSetup()
    signal command(string cmd)
    signal diagnosticsCopied()

    // Rows in the order people meet them. Only ids the daemon reports are shown; `welcome` is not a row.
    readonly property var order: ["brain", "mic", "hotkey", "voicereply", "connect", "browser", "premiere", "try"]
    readonly property var stepList: (ob && ob.steps) ? ob.steps : []
    readonly property var rows: {
        var out = []
        var q = query.toLowerCase()
        for (var i = 0; i < order.length; ++i) {
            var id = order[i], s = null
            for (var j = 0; j < stepList.length; ++j) if (stepList[j].id === id) { s = stepList[j]; break }
            if (!s) continue
            var meta = Copy.step(id)
            var status = s.applies === false ? "na" : (s.status || "todo")
            var required = id === "brain" || s.required === true
            var reason = s.code ? Copy.error(s.code).body
                : (s.reason || s.msg || s.detail || "")
            if (reason === "") reason = status === "na" ? qsTr("Not needed right now.") : meta.reason
            var btn = status === "ok" ? Copy.setup.rerun
                : (status === "fail" || status === "warn") ? Copy.setup.fix
                : (status === "na" || status === "checking") ? "" : Copy.setup.setUp
            var title = s.title || meta.title
            if (q !== "" && (title + " " + reason).toLowerCase().indexOf(q) < 0) continue
            out.push({ id: id, icon: meta.icon, title: title, status: status, required: required, reason: reason,
                       button: btn, code: s.code || "", fix: s.fix || null,
                       tone: s.code ? Copy.error(s.code).tone : "", isNew: s.new === true })
        }
        return out
    }
    readonly property var brainStep: {
        for (var j = 0; j < stepList.length; ++j) if (stepList[j].id === "brain") return stepList[j]
        return null
    }
    // The banner shows when the one required check is not passing. While it is still being checked, stay quiet.
    readonly property bool brainBroken: brainStep !== null && brainStep.status !== "ok" && brainStep.status !== "checking"
    readonly property string diagnosticsText: {
        var lines = ["Nimbus setup diagnostics", "os: " + (osName || "unknown"),
                     "onboarding version: " + (ob && ob.version !== undefined ? ob.version : "unknown"),
                     "phase: " + (ob && ob.phase ? ob.phase : "unknown")]
        for (var i = 0; i < stepList.length; ++i) {
            var s = stepList[i]
            var l = s.id + ": " + (s.status || "unknown")
            if (s.code) l += " (" + s.code + ")"
            var d = s.msg || s.detail || s.reason || ""
            if (d !== "") l += " - " + Copy.redact(d)
            lines.push(l)
        }
        return lines.join("\n")
    }

    function focusSetting(key) {
        for (var i = 0; i < repeater.count; ++i) {
            var it = repeater.itemAt(i)
            if (it && it.stepId === key) { it.focusButton(); return }
        }
    }

    function run(row) {
        var cmd = ""
        if (row.fix && row.fix.do) cmd = "setup_fix:" + row.fix.do
        else if (row.code) cmd = Copy.error(row.code).fixCommand
        if (cmd.indexOf("setup_fix:") === 0) { setupFix(cmd.substring(10)); return }
        if (cmd.indexOf("wizard:") === 0) { openWizard(cmd.substring(7), "single"); return }
        if (cmd !== "" && cmd !== "retry" && cmd !== "dismiss") { command(cmd); return }
        openWizard(row.id, "single")
    }

    function copyDiagnostics() {
        clip.text = diagnosticsText
        clip.selectAll()
        clip.copy()
        clip.deselect()
        copied = true
        copiedTimer.restart()
        diagnosticsCopied()
    }

    // Render/test hook: seed from `fixture` (flat, or {show, cases:{name:{...}}}).
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        var f = fixture
        if (f.cases && f.show && f.cases[f.show]) f = f.cases[f.show]
        for (var k in f) if (k in root) root[k] = f[k]
    }

    implicitWidth: 640
    implicitHeight: page.implicitHeight
    Accessible.role: Accessible.Pane
    Accessible.name: Copy.setup.title

    TextEdit { id: clip; visible: false; Accessible.ignored: true }
    Timer { id: copiedTimer; interval: 2200; onTriggered: root.copied = false }

    ColumnLayout {
        id: page
        width: parent.width
        spacing: Look.stack

        Txt { Layout.fillWidth: true; Layout.bottomMargin: 4; visible: !root.embedded; role: "title"; text: Copy.setup.title }
        Txt { Layout.fillWidth: true; Layout.leftMargin: 2; role: "detail"; text: Copy.setup.lead }

        // Banner: the brain is the only required step
        Rectangle {
            Layout.fillWidth: true
            visible: root.brainBroken
            implicitHeight: bannerRow.implicitHeight + 28
            radius: Look.rTile + 1
            color: Qt.alpha(Look.danger, 0.07)
            border.width: 1
            border.color: Qt.alpha(Look.danger, 0.38)
            Accessible.role: Accessible.AlertMessage
            Accessible.name: Copy.setup.banner
            RowLayout {
                id: bannerRow
                anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 14 }
                spacing: 12
                Rectangle {
                    implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                    color: Qt.alpha(Look.danger, 0.16)
                    Glyph { anchors.centerIn: parent; name: "error"; size: 20; color: Look.danger }
                }
                Txt { Layout.fillWidth: true; role: "step"; text: Copy.setup.banner }
                Btn {
                    text: Copy.setup.bannerAction
                    primary: true
                    onClicked: root.openWizard("brain", "single")
                }
            }
        }

        // Steps
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: stepsCol.implicitHeight + 40
            radius: Look.rCard
            border.width: 1
            border.color: Look.hairline
            gradient: Gradient {
                GradientStop { position: 0; color: Look.cardTop }
                GradientStop { position: 1; color: Look.cardBottom }
            }
            ColumnLayout {
                id: stepsCol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20 }
                spacing: 8
                Repeater {
                    id: repeater
                    model: root.rows
                    delegate: SetupRow {
                        required property var modelData
                        Layout.fillWidth: true
                        stepId: modelData.id
                        iconName: modelData.icon
                        title: modelData.title
                        status: modelData.status
                        isRequired: modelData.required
                        tone: modelData.tone
                        isNew: modelData.isNew
                        reason: modelData.reason
                        buttonText: modelData.button
                        onActivated: root.run(modelData)
                    }
                }
                EmptyHint {
                    Layout.fillWidth: true
                    Layout.topMargin: 12
                    Layout.bottomMargin: 12
                    visible: root.rows.length === 0
                    iconName: "search_off"
                    title: root.query !== "" ? qsTr("No steps match") : qsTr("Nothing to show yet")
                    help: root.query !== "" ? qsTr("Try a different word.") : qsTr("Setup details appear here once Nimbus has checked this computer.")
                }
            }
        }

        // Privacy summary
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: privacyCol.implicitHeight + 40
            radius: Look.rCard
            border.width: 1
            border.color: Look.hairline
            gradient: Gradient {
                GradientStop { position: 0; color: Look.cardTop }
                GradientStop { position: 1; color: Look.cardBottom }
            }
            Accessible.role: Accessible.Grouping
            Accessible.name: Copy.setup.privacyTitle
            ColumnLayout {
                id: privacyCol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20 }
                spacing: 10
                Txt { role: "step"; text: Copy.setup.privacyTitle }
                Repeater {
                    model: {
                        var m = [
                            { icon: "mic", label: Copy.setup.privacyVoice, value: Copy.setup.privacyVoiceValue },
                            { icon: "send", label: Copy.setup.privacyRequests,
                              value: root.localOnly ? qsTr("Stay on this computer") : Copy.requestsValue(root.providerName) }
                        ]
                        if (root.localOnly) m.push({ icon: "cloud_off", label: Copy.setup.privacyCloud, value: Copy.setup.privacyCloudNone })
                        return m
                    }
                    delegate: Rectangle {
                        required property var modelData
                        Layout.fillWidth: true
                        implicitHeight: 48
                        radius: Look.rTile
                        color: Look.tile
                        border.width: 1
                        border.color: Look.tileLine
                        Accessible.role: Accessible.StaticText
                        Accessible.name: modelData.label + ": " + modelData.value
                        RowLayout {
                            anchors { fill: parent; leftMargin: 14; rightMargin: 14 }
                            spacing: 12
                            Glyph { name: modelData.icon; size: 20; color: Look.cyan }
                            Txt { role: "step"; text: modelData.label; wrapMode: Text.NoWrap }
                            Item { Layout.fillWidth: true }
                            Txt {
                                Layout.maximumWidth: 360
                                horizontalAlignment: Text.AlignRight
                                role: "detail"
                                text: modelData.value
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                }
            }
        }

        // Footer
        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 2
            spacing: 8
            Btn {
                text: Copy.setup.runFull
                iconName: "restart_alt"
                selected: true
                onClicked: root.runFullSetup()
            }
            Btn {
                text: root.copied ? Copy.setup.copied : Copy.setup.copyDiagnostics
                iconName: root.copied ? "check" : "content_copy"
                accent: Look.cyan
                selected: root.copied
                onClicked: root.copyDiagnostics()
            }
            Item { Layout.fillWidth: true }
        }
        Txt { Layout.fillWidth: true; Layout.leftMargin: 2; role: "fine"; text: Copy.setup.diagnosticsNote }
    }
}
