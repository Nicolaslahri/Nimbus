pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Settings page "Look": accent colour, light/dark/auto, size, compact, bar position, name, persona, picture.
// Every change is previewed live (the daemon turns the draft into a look and the whole bar repaints); nothing is
// kept until Save, and closing the panel without saving puts the saved look back.
ColumnLayout {
    id: page
    required property var ui
    property var draft: ({})
    property bool dirty: false
    spacing: 12
    readonly property var saved: ui.appearance.settings || ({})

    function reload() { draft = Object.assign({}, saved); dirty = false }
    function change(key, value) {
        const d = Object.assign({}, draft); d[key] = value; draft = d; dirty = true
        ui.appearanceSend("preview", d)
    }
    function revert() { if (dirty) { dirty = false; draft = Object.assign({}, saved); ui.appearanceSend("get") } }
    onVisibleChanged: if (visible) reload(); else revert()
    Connections { target: page.ui; function onAppearanceChanged() { if (!page.dirty) page.reload() } }
    Component.onCompleted: reload()

    component Caption: Text {
        font.family: page.ui.sans; font.pixelSize: 14; color: page.ui.ink
    }
    component Heading: Text {
        font.family: page.ui.sans; font.pixelSize: 12; font.weight: Font.Medium; color: page.ui.dim
        Layout.preferredWidth: 78; Layout.alignment: Qt.AlignTop; topPadding: 8
    }
    component Choice: NimbusButton {
        ui: page.ui
        property string key
        property var value
        selected: page.draft[key] === value
        accent: page.ui.cyan
        onClicked: page.change(key, value)
    }
    component Field: TextField {
        Layout.fillWidth: true
        color: page.ui.ink; font.family: page.ui.sans; font.pixelSize: 13
        placeholderTextColor: page.ui.dim; selectionColor: page.ui.cyan; selectedTextColor: page.ui.onAccent
        leftPadding: 10; rightPadding: 10; implicitHeight: 34
        background: Rectangle { radius: 11; color: page.ui.field; border.color: parent.activeFocus ? page.ui.cyan : page.ui.hairline }
    }

    // ---- accent
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Accent" }
        Flow {
            Layout.fillWidth: true; spacing: 8
            Repeater {
                model: page.ui.appearance.presets
                Rectangle {
                    id: sw
                    required property var modelData
                    width: 30; height: 30; radius: 15
                    readonly property bool on: page.draft.accent === modelData.id
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: sw.modelData.accent }
                        GradientStop { position: 1; color: sw.modelData.accent2 }
                    }
                    border.width: on ? 2 : 1; border.color: on ? page.ui.ink : page.ui.hairline
                    Accessible.role: Accessible.RadioButton; Accessible.name: modelData.label; Accessible.checked: on
                    ToolTip.visible: swHover.hovered; ToolTip.text: modelData.label; ToolTip.delay: 400
                    HoverHandler { id: swHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: page.change("accent", sw.modelData.id) }
                }
            }
            Field {
                id: hex
                width: 110; Layout.fillWidth: false
                placeholderText: "#rrggbb"
                maximumLength: 7
                text: /^#/.test(page.draft.accent || "") ? page.draft.accent : ""
                onTextEdited: if (/^#[0-9a-fA-F]{6}$/.test(text)) page.change("accent", text.toLowerCase())
            }
        }
    }

    // ---- light / dark
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Theme" }
        Repeater {
            model: [["dark", "Dark"], ["light", "Light"], ["auto", "Match system"]]
            Choice { required property var modelData; key: "mode"; value: modelData[0]; text: modelData[1] }
        }
        Item { Layout.fillWidth: true }
    }

    // ---- size and compact
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Size" }
        Repeater {
            model: [["small", "Small"], ["medium", "Medium"], ["large", "Large"]]
            Choice { required property var modelData; key: "size"; value: modelData[0]; text: modelData[1] }
        }
        Choice { key: "compact"; value: true; text: "Compact"; selected: page.draft.compact === true
                 onClicked: page.change("compact", page.draft.compact !== true) }
        Item { Layout.fillWidth: true }
    }

    // ---- position
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Position" }
        Flow {
            Layout.fillWidth: true; spacing: 6
            Repeater {
                model: [["custom", "Where I put it"], ["bottom", "Bottom"], ["bottom-left", "Bottom left"], ["bottom-right", "Bottom right"],
                        ["top", "Top"], ["top-left", "Top left"], ["top-right", "Top right"]]
                Choice {
                    required property var modelData
                    key: "position"; value: modelData[0]; text: modelData[1]
                    visible: page.ui.canTop || modelData[0].indexOf("top") !== 0
                }
            }
        }
    }

    // ---- names and persona
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Name" }
        Field { placeholderText: "Nimbus"; maximumLength: 24; text: page.draft.name || ""
                onTextEdited: page.change("name", text) }
        Field { placeholderText: "Wake word shown (same as name)"; maximumLength: 24; text: page.draft.wake || ""
                onTextEdited: page.change("wake", text) }
    }
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Persona" }
        ScrollView {
            Layout.fillWidth: true; implicitHeight: 64
            TextArea {
                id: persona
                wrapMode: TextEdit.Wrap; color: page.ui.ink; font.family: page.ui.sans; font.pixelSize: 13
                placeholderText: "How should it talk? e.g. calm, short and a little dry."
                placeholderTextColor: page.ui.dim; selectionColor: page.ui.cyan; selectedTextColor: page.ui.onAccent
                text: page.draft.persona || ""
                onTextChanged: if (activeFocus && text.length <= 500) page.change("persona", text)
                background: Rectangle { radius: 11; color: page.ui.field; border.color: persona.activeFocus ? page.ui.cyan : page.ui.hairline }
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Heading { text: "Picture" }
        Field { id: picture; placeholderText: "Path to a PNG, JPG or WebP (max 2 MB)"; text: "" }
        NimbusButton { ui: page.ui; text: "Use"; enabled: picture.text !== ""
                       onClicked: { page.ui.toClient({ cmd: "appearance", op: "avatar", path: picture.text }); picture.text = "" } }
        NimbusButton { ui: page.ui; text: "Remove"; visible: !!page.saved.avatar
                       onClicked: page.ui.toClient({ cmd: "appearance", op: "avatar", path: "" }) }
    }

    // ---- actions
    RowLayout {
        Layout.fillWidth: true; spacing: 8
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight
            text: page.ui.appearanceError !== "" ? page.ui.appearanceError : (page.dirty ? "Previewing. Save to keep it." : "")
            font.family: page.ui.sans; font.pixelSize: 12
            color: page.ui.appearanceError !== "" ? page.ui.danger : page.ui.dim
        }
        NimbusButton { ui: page.ui; text: "Reset"; onClicked: { page.dirty = false; page.ui.appearanceSend("reset") } }
        NimbusButton { ui: page.ui; text: "Save"; primary: true; enabled: page.dirty
                       onClicked: { page.ui.appearanceSend("set", page.draft); page.dirty = false } }
    }
}
