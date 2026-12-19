import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One provider: summary row (expands), inline error and test result, write-only key field, model list.
// keyState: "saved" | "missing" | "none" (local server, no key needed).
Rectangle {
    id: root
    property var provider: ({})
    property string defaultModel: ""
    property string fastModel: ""
    property bool routingOn: false
    property bool testing: false
    property var result: null                  // {ok, message} for this provider, or null
    property bool expanded: false
    readonly property var models: provider.models || []
    readonly property string keyState: provider.keyState || "missing"
    readonly property bool needsKey: keyState !== "none"
    signal toggled()
    signal testRequested()
    signal keySaved(string secret)
    signal keyRemoveRequested()
    signal modelPicked(string id)

    implicitHeight: col.implicitHeight
    radius: Theme.r.md
    color: Theme.surface
    border.width: 1
    border.color: Theme.hc ? Theme.text : (provider.error ? Theme.tint(Theme.danger, 0.55) : Theme.stroke)
    Accessible.role: Accessible.Grouping
    Accessible.name: provider.name || provider.id || ""

    function _caps(m) { return m.caps || [] }
    function _capLabel(c) { return c === "vision" ? qsTr("Vision") : c === "tools" ? qsTr("Tools") : c === "fast" ? qsTr("Fast") : c }
    function _capIcon(c) { return c === "vision" ? "visibility" : c === "tools" ? "extension" : c === "fast" ? "bolt" : "" }
    readonly property string summaryText: {
        var n = models.length
        var parts = [n === 0 ? qsTr("No models listed") : n === 1 ? qsTr("1 model") : qsTr("%1 models").arg(n)]
        if (provider.detected) parts.push(qsTr("running on this PC"))
        return parts.join(" · ")
    }
    readonly property string keyWord: keyState === "saved" ? qsTr("key saved") : keyState === "none" ? qsTr("no key needed") : qsTr("no key yet")

    ColumnLayout {
        id: col
        width: parent.width
        spacing: 0

        // ---------- summary row ----------
        RowLayout {
            Layout.fillWidth: true
            Layout.margins: Theme.sp.xs
            Layout.rightMargin: Theme.sp.sm
            spacing: Theme.sp.xs

            T.AbstractButton {
                id: head
                Layout.fillWidth: true
                implicitHeight: Math.max(56, rowInfo.implicitHeight + 2 * Theme.sp.md)
                hoverEnabled: true
                focusPolicy: Qt.StrongFocus
                onClicked: root.toggled()
                Keys.onReturnPressed: root.toggled()
                Accessible.role: Accessible.Button
                Accessible.name: (root.provider.name || root.provider.id) + ", " + root.summaryText + ", " + root.keyWord
                Accessible.description: (root.expanded ? qsTr("Expanded") : qsTr("Collapsed")) + (root.provider.error ? ". " + root.provider.error : "")
                background: Rectangle {
                    radius: Theme.r.sm
                    color: Qt.alpha(Theme.text, head.down ? 0.08 : head.hovered ? 0.04 : 0)
                    Behavior on color { ColorAnimation { duration: Motion.fast } }
                }
                contentItem: RowLayout {
                    id: rowInfo
                    spacing: Theme.sp.md
                    Item { Layout.preferredWidth: Theme.sp.xs }
                    Rectangle {
                        Layout.preferredWidth: 36; Layout.preferredHeight: 36
                        radius: Theme.r.sm
                        color: Theme.surfaceRaised
                        Icon { anchors.centerIn: parent; name: root.provider.detected ? "memory" : "language"; size: 20; color: Theme.textDim }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0
                        Label { Layout.fillWidth: true; text: root.provider.name || root.provider.id; role: "bodyStrong"; wrapMode: Text.NoWrap; elide: Text.ElideRight
                            Accessible.ignored: true }
                        Label { Layout.fillWidth: true; text: root.summaryText; role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight
                            Accessible.ignored: true }
                    }
                    Badge { visible: root.provider.detected === true; text: qsTr("Detected"); icon: "check"; tone: "accent"; Accessible.ignored: true }
                    Badge { visible: root.keyState === "saved"; text: qsTr("Key saved"); icon: "key"; tone: "success"; Accessible.ignored: true }
                    Badge { visible: root.keyState === "missing"; text: qsTr("Needs key"); icon: "key"; tone: "warning"; Accessible.ignored: true }
                    Badge { visible: root.keyState === "none"; text: qsTr("No key needed"); Accessible.ignored: true }
                    Icon { name: root.expanded ? "expand_less" : "expand_more"; size: 20; color: Theme.textDim }
                }
                FocusRing { target: head }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
            }
            Button {
                text: qsTr("Test")
                iconName: "bolt"
                busy: root.testing
                enabled: root.keyState !== "missing"
                reason: qsTr("Save a key first")
                Accessible.name: qsTr("Test %1").arg(root.provider.name || root.provider.id)
                onClicked: if (!root.testing) root.testRequested()
            }
        }

        // ---------- inline error / test result ----------
        Banner {
            visible: !!root.provider.error
            Layout.fillWidth: true; Layout.leftMargin: Theme.sp.md; Layout.rightMargin: Theme.sp.md; Layout.bottomMargin: Theme.sp.md
            severity: "danger"
            title: qsTr("Could not use %1").arg(root.provider.name || root.provider.id)
            text: root.provider.error || ""
            actionText: qsTr("Test again")
            onAction: if (!root.testing) root.testRequested()
        }
        Banner {
            visible: root.result !== null && !root.provider.error
            Layout.fillWidth: true; Layout.leftMargin: Theme.sp.md; Layout.rightMargin: Theme.sp.md; Layout.bottomMargin: Theme.sp.md
            severity: root.result && root.result.ok ? "success" : "danger"
            title: root.result && root.result.ok ? qsTr("Connection works") : qsTr("Test failed")
            text: root.result ? (root.result.message || "") : ""
        }

        // ---------- details ----------
        ColumnLayout {
            visible: root.expanded
            Layout.fillWidth: true
            Layout.leftMargin: Theme.sp.lg; Layout.rightMargin: Theme.sp.lg; Layout.bottomMargin: Theme.sp.lg
            spacing: Theme.sp.lg

            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.stroke }

            RowLayout {
                visible: root.needsKey
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                TextField {
                    id: keyField
                    Layout.fillWidth: true
                    label: qsTr("API key")
                    placeholder: qsTr("Paste a key to save it")
                    secret: true
                    stored: root.keyState === "saved"
                    clearable: false
                    help: stored ? qsTr("Saved on this PC. Nimbus never shows it again; replace or remove it here.")
                                 : qsTr("Write-only. Once saved the key is hidden.")
                    Accessible.description: help + " " + qsTr("Write-only field.")
                    onStoredChanged: { editing = !(secret && stored); if (stored) { text = ""; reveal = false } }
                    onAccepted: if (text.trim() !== "") root.keySaved(text.trim())
                    onRemoveRequested: root.keyRemoveRequested()
                }
                Button {
                    visible: keyField.editing && keyField.text.trim() !== ""
                    Layout.alignment: Qt.AlignTop
                    Layout.topMargin: 22
                    text: qsTr("Save key")
                    variant: "primary"
                    onClicked: root.keySaved(keyField.text.trim())
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.xs
                Label { text: qsTr("Models"); role: "bodyStrong" }
                Label {
                    visible: root.models.length === 0
                    Layout.fillWidth: true
                    text: root.provider.detected ? qsTr("The server is running but has no models loaded.")
                        : root.keyState === "missing" ? qsTr("Save a key and Nimbus will list the models this provider offers.")
                        : qsTr("This provider did not list any models. Run Test to refresh.")
                    dim: true
                }
                Repeater {
                    model: root.models
                    delegate: Rectangle {
                        id: mrow
                        required property var modelData
                        required property int index
                        readonly property bool isDefault: root.defaultModel === modelData.id
                        readonly property bool isFast: root.routingOn && root.fastModel === modelData.id
                        Layout.fillWidth: true
                        implicitHeight: Math.max(Theme.rowH, mline.implicitHeight + 2 * Theme.sp.sm)
                        radius: Theme.r.sm
                        color: isDefault ? Theme.tint(Theme.accent, 0.10) : (mhover.hovered ? Qt.alpha(Theme.text, 0.04) : "transparent")
                        Accessible.role: Accessible.ListItem
                        Accessible.name: modelData.id + (isDefault ? ", " + qsTr("default model") : "") + (isFast ? ", " + qsTr("fast model") : "")
                        Accessible.description: (modelData.caps || []).join(", ")
                        HoverHandler { id: mhover }
                        RowLayout {
                            id: mline
                            anchors.fill: parent; anchors.leftMargin: Theme.sp.md; anchors.rightMargin: Theme.sp.sm
                            spacing: Theme.sp.sm
                            Label { Layout.fillWidth: true; Layout.minimumWidth: 80; Layout.fillHeight: true; verticalAlignment: Text.AlignVCenter; text: mrow.modelData.id; role: "mono"; wrapMode: Text.NoWrap; elide: Text.ElideMiddle
                                Accessible.ignored: true }
                            Repeater {
                                model: mrow.modelData.caps || []
                                delegate: Badge {
                                    required property string modelData
                                    text: root._capLabel(modelData); icon: root._capIcon(modelData)
                                    tone: "neutral"
                                    Accessible.ignored: true
                                }
                            }
                            Badge { visible: mrow.isFast; text: qsTr("Fast model"); icon: "check"; tone: "accent"; Accessible.ignored: true }
                            Badge { visible: mrow.isDefault; text: qsTr("Default"); icon: "check"; tone: "success"; Accessible.ignored: true }
                            Item {
                                implicitWidth: 64; implicitHeight: useBtn.implicitHeight
                                Button {
                                    id: useBtn
                                    anchors.right: parent.right
                                    visible: !mrow.isDefault
                                    text: qsTr("Use")
                                    variant: "subtle"
                                    Accessible.name: qsTr("Use %1 as default").arg(mrow.modelData.id)
                                    onClicked: root.modelPicked(mrow.modelData.id)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
