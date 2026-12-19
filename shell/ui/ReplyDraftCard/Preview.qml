import QtQuick
import QtQuick.Layouts
import ".."

// Render harness: every state of ReplyDraftCard stacked. Not used at runtime.
Item {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    implicitWidth: 2 * 640 + 24 + 48
    implicitHeight: grid.implicitHeight + 48
    GridLayout {
        id: grid
        x: 24; y: 24
        columns: 2
        columnSpacing: 24; rowSpacing: 24
        Repeater {
            model: root.fx.scenarios || []
            ReplyDraftCard {
                required property var modelData
                Layout.alignment: Qt.AlignTop
                recipients: modelData.recipients
                subject: modelData.subject || ""
                text: modelData.body
                tones: root.fx.tones
                tone: modelData.tone || ""
                channel: modelData.channel || "email"
                phase: modelData.phase || "drafting"
                error: modelData.error || ""
                Component.onCompleted: if (modelData.confirm) _confirming = true
            }
        }
    }
}
