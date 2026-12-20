import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Routines. A routine is a name, optional extra phrases, and steps written the way you would say them.
// Saying the name (or an extra phrase) runs the steps in order; an optional schedule runs it by itself.
// Out: routine({op:"list"|"save"|"duplicate"|"delete"|"run", ...}); the daemon answers each with routines_state,
// which the host binds into `st`.
//   save      {old, name, phrases[], steps[], schedule}     (old = the name being edited, "" for a new one)
//   duplicate {name}   delete {name, confirmed:true}   run {name}
Item {
    id: root

    // ---- in ----
    property var st: ({ routines: [], can_schedule: false, max_routines: 40, max_steps: 20, notice: "", error: "", saved: "" })
    property bool loading: false

    // ---- out ----
    signal routine(var msg)

    readonly property var items: (st && st.routines) || []
    readonly property bool canSchedule: !!(st && st.can_schedule)
    readonly property int maxSteps: (st && st.max_steps) || 20

    // editor state
    property bool editing: false
    property bool saving: false
    property string editOld: ""
    property var draftSteps: [""]
    property string localError: ""
    property var deleteTarget: ({})
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Routines settings")

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        root.routine({ op: "list" })
    }

    // Every daemon answer lands here: close the editor after a good save, show a note otherwise.
    onStChanged: {
        if (saving) {
            saving = false
            if (!(st && st.error)) editing = false
        }
        if (st && st.notice) { toast.text = st.notice; toast.visible = true }
    }

    function openEditor(r) {
        editOld = r ? r.name : ""
        nameField.text = r ? r.name : ""
        phrasesField.text = r ? (r.phrases || []).join(", ") : ""
        scheduleField.text = r ? (r.schedule || "") : ""
        draftSteps = r && r.steps && r.steps.length ? r.steps.slice() : [""]
        localError = ""
        saving = false
        editing = true
        Qt.callLater(function () { nameField.inputField.forceActiveFocus() })
    }
    function setStep(i, text) { var a = draftSteps.slice(); a[i] = text; draftSteps = a }
    function addStep() { if (draftSteps.length < maxSteps) draftSteps = draftSteps.concat([""]) }
    function removeStep(i) { var a = draftSteps.slice(); a.splice(i, 1); draftSteps = a.length ? a : [""] }
    function moveStep(i, d) {
        var j = i + d
        if (j < 0 || j >= draftSteps.length) return
        var a = draftSteps.slice(); var t = a[i]; a[i] = a[j]; a[j] = t; draftSteps = a
    }
    function submit() {
        var steps = draftSteps.map(s => String(s).trim()).filter(s => s !== "")
        if (nameField.text.trim() === "") { localError = qsTr("Give the routine a name."); return }
        if (steps.length === 0) { localError = qsTr("Add at least one step."); return }
        localError = ""
        saving = true
        root.routine({ op: "save", old: editOld, name: nameField.text.trim(), phrases: phrasesField.text,
                       steps: steps, schedule: scheduleField.text.trim() })
    }
    function subtitleOf(r) {
        var n = (r.steps || []).length
        var parts = [n === 1 ? qsTr("1 step") : qsTr("%1 steps").arg(n)]
        if (r.phrases && r.phrases.length) parts.push(qsTr("also: %1").arg(r.phrases.join(", ")))
        if (r.scheduled) parts.push(r.schedule_text || r.schedule)
        else if (r.schedule) parts.push(qsTr("schedule ended: %1").arg(r.schedule))
        return parts.join("  ·  ")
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

            Banner {
                visible: !root.editing
                Layout.fillWidth: true
                severity: "info"
                title: qsTr("Say the name to run it")
                text: qsTr("A routine runs its steps in order. Anything that sends a message or powers the computer off still asks first, every time.")
            }

            Banner {
                visible: !!(root.st && root.st.error) || root.localError !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Routine problem")
                text: root.localError !== "" ? root.localError : ((root.st && root.st.error) || "")
            }

            // ------------------------------------------------ list
            ColumnLayout {
                visible: !root.editing
                Layout.fillWidth: true
                spacing: 0
                SectionHeader {
                    Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Your routines")
                    Button {
                        objectName: "routineNew"
                        text: qsTr("New routine"); iconName: "add"; variant: "primary"
                        enabled: root.items.length < ((root.st && root.st.max_routines) || 40)
                        onClicked: root.openEditor(null)
                    }
                }
                Repeater {
                    id: rows
                    model: root.items
                    delegate: ListRow {
                        id: rr
                        required property var modelData
                        required property int index
                        objectName: "routineRow_" + modelData.name
                        Layout.fillWidth: true
                        icon: modelData.scheduled ? "schedule" : "playlist_play"
                        title: modelData.name
                        subtitle: root.subtitleOf(modelData)
                        pos: index
                        count: root.items.length
                        Accessible.name: qsTr("Routine %1").arg(modelData.name)
                        onActivated: root.openEditor(modelData)
                        Keys.onDeletePressed: { root.deleteTarget = modelData; del.open() }
                        Item {
                            implicitWidth: act.implicitWidth; implicitHeight: act.implicitHeight
                            RowLayout {
                                id: act
                                spacing: Theme.sp.xs
                                Button {
                                    objectName: "routineRun_" + rr.modelData.name
                                    text: qsTr("Run"); variant: "subtle"; iconName: "play_arrow"
                                    Accessible.name: qsTr("Run %1").arg(rr.modelData.name)
                                    onClicked: root.routine({ op: "run", name: rr.modelData.name })
                                }
                                IconButton {
                                    objectName: "routineEdit_" + rr.modelData.name
                                    iconName: "edit"; tip: qsTr("Edit %1").arg(rr.modelData.name)
                                    onClicked: root.openEditor(rr.modelData)
                                }
                                IconButton {
                                    objectName: "routineCopy_" + rr.modelData.name
                                    iconName: "content_copy"; tip: qsTr("Duplicate %1").arg(rr.modelData.name)
                                    onClicked: root.routine({ op: "duplicate", name: rr.modelData.name })
                                }
                                IconButton {
                                    objectName: "routineDelete_" + rr.modelData.name
                                    iconName: "delete"; tone: "danger"; tip: qsTr("Delete %1").arg(rr.modelData.name)
                                    onClicked: { root.deleteTarget = rr.modelData; del.open() }
                                }
                            }
                        }
                    }
                }
                EmptyState {
                    visible: root.items.length === 0 && !root.loading
                    Layout.preferredWidth: 460; Layout.maximumWidth: 460; Layout.alignment: Qt.AlignHCenter
                    Layout.topMargin: Theme.sp.xxxl; Layout.bottomMargin: Theme.sp.xxxl
                    icon: "playlist_play"
                    title: qsTr("No routines yet")
                    help: qsTr("Make one here, or say “when I say start work, open Spotify and turn on do not disturb”.")
                    actionText: qsTr("New routine")
                    onAction: root.openEditor(null)
                }
            }

            // ------------------------------------------------ editor
            ColumnLayout {
                visible: root.editing
                Layout.fillWidth: true
                spacing: Theme.sp.xl

                SectionHeader {
                    Layout.fillWidth: true
                    title: root.editOld === "" ? qsTr("New routine") : qsTr("Edit routine")
                }
                TextField {
                    id: nameField
                    objectName: "routineName"
                    Layout.fillWidth: true
                    label: qsTr("Name")
                    placeholder: qsTr("start work")
                    help: qsTr("Saying this runs the routine.")
                    onAccepted: root.submit()
                }
                TextField {
                    id: phrasesField
                    objectName: "routinePhrases"
                    Layout.fillWidth: true
                    label: qsTr("Other phrases")
                    placeholder: qsTr("begin, get to work")
                    help: qsTr("Optional. Separate with commas. Any of them runs the routine too.")
                    onAccepted: root.submit()
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Label { text: qsTr("Steps"); role: "bodyStrong"; Layout.fillWidth: true }
                    Label {
                        Layout.fillWidth: true; role: "caption"; dim: true
                        text: qsTr("Write each step the way you would say it. They run in this order.")
                    }
                    Repeater {
                        model: root.draftSteps.length
                        delegate: RowLayout {
                            id: sr
                            required property int index
                            Layout.fillWidth: true
                            spacing: Theme.sp.sm
                            Label { text: (sr.index + 1) + "."; dim: true; Layout.preferredWidth: 24; Layout.alignment: Qt.AlignVCenter }
                            TextField {
                                id: stepField
                                objectName: "routineStep_" + sr.index
                                Layout.fillWidth: true
                                placeholder: qsTr("open Spotify")
                                text: root.draftSteps[sr.index] || ""
                                Accessible.name: qsTr("Step %1").arg(sr.index + 1)
                                onTextChanged: if (text !== (root.draftSteps[sr.index] || "")) root.setStep(sr.index, text)
                                onAccepted: { root.addStep(); Qt.callLater(function () { root.focusStep(sr.index + 1) }) }
                            }
                            IconButton { iconName: "arrow_upward"; tip: qsTr("Move step up"); enabled: sr.index > 0; onClicked: root.moveStep(sr.index, -1) }
                            IconButton { iconName: "arrow_downward"; tip: qsTr("Move step down"); enabled: sr.index < root.draftSteps.length - 1; onClicked: root.moveStep(sr.index, 1) }
                            IconButton { iconName: "close"; tone: "danger"; tip: qsTr("Remove step"); onClicked: root.removeStep(sr.index) }
                        }
                    }
                    Button {
                        objectName: "routineAddStep"
                        text: qsTr("Add step"); iconName: "add"
                        enabled: root.draftSteps.length < root.maxSteps
                        onClicked: root.addStep()
                    }
                }

                TextField {
                    id: scheduleField
                    objectName: "routineSchedule"
                    visible: root.canSchedule
                    Layout.fillWidth: true
                    label: qsTr("Schedule")
                    placeholder: qsTr("every weekday at 8am")
                    help: qsTr("Optional. Say when to run it by itself, in your own words. Leave empty to run it only when you ask.")
                    onAccepted: root.submit()
                }

                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    Button {
                        objectName: "routineSave"
                        text: qsTr("Save"); variant: "primary"; busy: root.saving
                        enabled: !root.saving
                        onClicked: root.submit()
                    }
                    Button {
                        objectName: "routineCancel"
                        text: qsTr("Cancel")
                        onClicked: { root.editing = false; root.localError = "" }
                    }
                }
            }
        }
    }

    function focusStep(i) {
        var f = root.findByName(flick.contentItem, "routineStep_" + i)
        if (f) f.inputField.forceActiveFocus()
    }
    function findByName(item, nm) {
        if (!item) return null
        if (item.objectName === nm) return item
        var kids = item.children || []
        for (var i = 0; i < kids.length; i++) { var r = findByName(kids[i], nm); if (r) return r }
        return null
    }

    Toast {
        id: toast
        visible: false
        anchors.bottom: parent.bottom
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottomMargin: Theme.pagePad
        width: Math.min(implicitWidth, parent.width - 2 * Theme.pagePad)
        tone: "success"
        icon: "check_circle"
        timeout: 4000
        onDismissed: visible = false
    }

    Dialog {
        id: del
        title: qsTr("Delete this routine?")
        body: qsTr("“%1” and its schedule will be removed. You can make it again later.").arg(root.deleteTarget.name || "")
        confirmText: qsTr("Delete routine")
        destructive: true
        onAccepted: root.routine({ op: "delete", name: root.deleteTarget.name, confirmed: true })
    }
}
