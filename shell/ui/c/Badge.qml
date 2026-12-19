import QtQuick
import ".."

// Count / status / capability tag. Always text or a glyph, never a colour dot alone.
Rectangle {
    id: root
    property string text: ""
    property string icon: ""
    property string tone: "neutral"      // neutral accent success warning danger
    readonly property color ink: Theme.tone(tone)
    implicitHeight: 20
    implicitWidth: row.implicitWidth + 10
    radius: Theme.r.xs
    color: tone === "neutral" ? Theme.surfaceRaised : Theme.tint(ink, 0.16)
    border.width: Theme.hc ? 1 : (tone === "neutral" ? 0 : 1)
    border.color: Theme.hc ? Theme.text : Theme.tint(ink, 0.45)
    Accessible.role: Accessible.StaticText
    Accessible.name: text
    Row {
        id: row
        anchors.centerIn: parent
        spacing: 4
        Icon { visible: root.icon !== ""; name: root.icon; size: 16; color: root.ink; anchors.verticalCenter: parent.verticalCenter }
        Label { visible: root.text !== ""; text: root.text; role: "caption"; color: root.ink; wrapMode: Text.NoWrap
            lineHeight: 1; anchors.verticalCenter: parent.verticalCenter }
    }
}
