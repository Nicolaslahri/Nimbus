import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Settings > System > Install missing parts. `parts` is the daemon's parts_state event:
// {groups[{id, title, detail, state, missing[], can_install, hint, error}], missing_count, installing, error?}.
// Out: install(id) -> {cmd:"parts_install", id}; refresh() -> {cmd:"parts_state"}. Nothing installs until a button is pressed.
ColumnLayout {
    id: root
    property var parts: ({})
    signal install(string id)
    signal refresh()

    readonly property var groups: (parts && parts.groups) || []
    readonly property int missingCount: (parts && parts.missing_count) || 0
    readonly property bool installing: !!(parts && parts.installing)
    spacing: Theme.sp.md

    SectionHeader {
        Layout.fillWidth: true
        title: qsTr("Install missing parts")
        description: root.groups.length === 0 ? qsTr("Checking which optional parts are installed.")
            : root.missingCount === 0 ? qsTr("Everything optional is installed.")
            : qsTr("%1 optional part(s) are not installed. Each one is installed only when you press Install.").arg(root.missingCount)
        Button {
            objectName: "partsRefresh"
            text: qsTr("Check again"); iconName: "sync"; variant: "secondary"
            enabled: !root.installing
            onClicked: root.refresh()
        }
    }
    Banner {
        objectName: "partsError"
        visible: !!(root.parts && root.parts.error)
        Layout.fillWidth: true
        severity: "warning"
        title: qsTr("Nothing was installed")
        text: (root.parts && root.parts.error) || ""
    }
    Panel {
        visible: root.groups.length > 0
        Layout.fillWidth: true
        Accessible.role: Accessible.List
        Accessible.name: qsTr("Optional parts")
        Repeater {
            model: root.groups
            PartRow {
                required property var modelData
                required property int index
                Layout.fillWidth: true
                partId: modelData.id
                title: modelData.title
                detail: modelData.detail || ""
                hint: modelData.hint || ""
                error: modelData.error || ""
                missing: modelData.missing || []
                state: modelData.state || "ok"
                canInstall: modelData.can_install === true && !root.installing
                last: index === root.groups.length - 1
                onInstallRequested: root.install(modelData.id)
            }
        }
    }
}
