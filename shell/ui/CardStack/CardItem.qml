import QtQuick
import QtQuick.Layouts
import "../c"
import ".."

// One card in the stack: generic Card spec + type dispatch. Owned by CardStack.
// card: {id,type,title,icon,body,actions[{id,label,variant,icon}],state,urgency,ts,quiet}
FocusScope {
    id: root
    property var card: ({})
    property bool pinned: false
    property var typeSources: ({})          // type -> component url; receives `card` and emits action(id)
    property bool atTop: false              // bar edge; cards rise away from it
    property bool expandedBody: false
    signal action(string actionId)
    signal dismiss()
    signal pin()
    signal step(int dir)                    // -1 / +1 focus neighbour

    readonly property string cid: card.id !== undefined ? String(card.id) : ""
    readonly property string kind: card.type || "info"
    readonly property string bodyText: card.body !== undefined ? String(card.body) : (card.text !== undefined ? String(card.text) : "")
    readonly property var acts: card.actions || []
    readonly property var items: card.items || []
    readonly property string st: card.state || "normal"
    readonly property string urg: card.urgency || "normal"
    readonly property int chars: (card.title || "").length + bodyText.length
    readonly property string typeUrl: typeSources[kind] || ""

    implicitWidth: Theme.stackW
    implicitHeight: face.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: card.title || ""
    Accessible.description: bodyText

    Keys.onEscapePressed: root.dismiss()
    Keys.onUpPressed: root.step(-1)
    Keys.onDownPressed: root.step(1)
    Keys.onPressed: function (e) {
        if ((e.modifiers & Qt.ControlModifier) && e.key === Qt.Key_P) { root.pin(); e.accepted = true }
    }

    // enter: rise from the bar edge (translate <= 8 px), opacity only when motion is reduced
    opacity: 0
    property real rise: Motion.reduced ? 0 : 8
    transform: Translate { y: root.opacity < 1 ? (root.atTop ? -1 : 1) * root.rise * (1 - root.opacity) : 0 }
    Component.onCompleted: opacity = 1
    Behavior on opacity { NumberAnimation { duration: Motion.reduced ? 60 : Motion.slow; easing.type: Motion.enter } }

    Card {
        id: face
        anchors.fill: parent
        focus: true
        title: root.card.title || ""
        icon: root.card.icon || ""
        status: root.st
        urgency: root.urg
        summary: root.bodyText
        // autoFade: reading speed, never for high urgency / pinned / running work
        autoFade: !root.pinned && root.urg !== "high" && root.st !== "working"
        fadeMs: Math.min(30000, 6000 + 50 * root.chars)
        onFaded: root.dismiss()

        trailing: [
            IconButton {
                iconName: "push_pin"; selected: root.pinned
                tip: root.pinned ? qsTr("Unpin") : qsTr("Pin")
                onClicked: root.pin()
            },
            IconButton {
                iconName: "close"; tip: qsTr("Dismiss")
                onClicked: root.dismiss()
            }
        ]

        // ---- body: type component when registered, else generic text/list ----
        Loader {
            id: typed
            Layout.fillWidth: true
            visible: root.typeUrl !== ""
            active: visible
            source: root.typeUrl
            onLoaded: { if (item.card !== undefined) item.card = Qt.binding(function () { return root.card })
                        if (item.action) item.action.connect(root.action) }
        }
        ColumnLayout {
            Layout.fillWidth: true
            visible: root.typeUrl === "" && (root.bodyText !== "" || root.items.length > 0)
            spacing: 8
            Label {
                id: bodyLabel
                visible: root.bodyText !== ""
                Layout.fillWidth: true
                text: root.bodyText
                dim: true
                maximumLineCount: root.expandedBody ? 1000 : 6
                elide: Text.ElideRight
            }
            Repeater {
                model: root.items
                delegate: RowLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 8
                    Icon { name: "circle"; size: 16; color: Theme.textFaint; Layout.alignment: Qt.AlignTop; Layout.topMargin: 1 }
                    Label { Layout.fillWidth: true; text: typeof modelData === "string" ? modelData : (modelData.text || modelData.title || ""); role: "body" }
                }
            }
            Button {
                visible: bodyLabel.truncated || root.expandedBody
                variant: "subtle"
                Layout.leftMargin: -leftPadding        // text lines up with the body edge
                text: root.expandedBody ? qsTr("Show less") : qsTr("Show more")
                onClicked: root.expandedBody = !root.expandedBody
            }
        }
        Row {
            visible: root.st === "working" && root.typeUrl === ""
            spacing: 8
            Spinner { size: 16; anchors.verticalCenter: parent.verticalCenter }
            Label { text: root.card.progressText || qsTr("Working"); dim: true; role: "caption"; anchors.verticalCenter: parent.verticalCenter }
        }

        // ---- actions (in the body slot so an empty row adds no gap) ----
        RowLayout {
            visible: root.acts.length > 0
            Layout.fillWidth: true
            Layout.topMargin: 4
            spacing: 8
            Repeater {
                model: root.acts
                delegate: Button {
                    required property var modelData
                    required property int index
                    text: modelData.label || ""
                    iconName: modelData.icon || ""
                    variant: modelData.variant || (index === 0 && root.st !== "working" ? "primary" : "secondary")
                    onClicked: root.action(String(modelData.id))
                }
            }
            Item { Layout.fillWidth: true }
        }
    }
}
