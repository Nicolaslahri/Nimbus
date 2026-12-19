pragma ComponentBehavior: Bound
// Sticky notes inside a ResultCard: coloured tiles with in-place editing, a checklist, pin, colour and delete.
// The data and every rule live in stickies.py; this only draws it and sends {op, id, ...} back through `act`.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Controls

ColumnLayout {
    id: board
    required property var ui      // the shell root: palette, fonts
    required property var payload // the sticky card from the daemon
    required property color tone
    signal act(var arg)           // sent to the daemon as a card action "sticky"

    spacing: 10
    readonly property var notes: payload && payload.notes ? payload.notes : []
    readonly property var swatches: payload && payload.palette ? payload.palette : ({})
    readonly property var names: Object.keys(swatches)
    function tint(name) { return swatches[name] || "#ffe27a" }

    component Sym: Text {
        property real size: 18
        font.family: "Material Symbols Rounded"; font.pixelSize: size; color: board.ui.ink
    }
    component Tool: NimbusButton {
        ui: board.ui
        implicitHeight: 30
        selected: false
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 7
        Sym { text: "sticky_note_2"; color: board.tone }
        Text {
            Layout.fillWidth: true
            text: board.notes.length ? "Sticky notes" : "No sticky notes yet"
            font.family: board.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold
            color: board.tone; elide: Text.ElideRight
        }
        Tool {
            symbol: "add"; fallback: "+"; text: "New"; hint: "New sticky note"
            onClicked: board.act({ op: "new" })
        }
    }

    ListView {
        id: list
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(contentHeight, 330)
        clip: true; spacing: 8; model: board.notes
        Controls.ScrollBar.vertical: Controls.ScrollBar {}
        // bring the note just made or changed into view
        onCountChanged: positionViewAtBeginning()
        delegate: Rectangle {
            id: tile
            required property var modelData
            readonly property color paper: board.tint(modelData.color)
            readonly property bool asking: board.payload.confirm === modelData.id
            width: list.width - 10
            height: col.implicitHeight + 20
            radius: 14
            color: Qt.alpha(paper, 0.16)
            border.color: Qt.alpha(paper, modelData.pinned ? 0.75 : 0.35)
            border.width: modelData.pinned ? 2 : 1

            ColumnLayout {
                id: col
                x: 12; y: 10; width: parent.width - 24
                spacing: 6

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    Rectangle { width: 10; height: 10; radius: 5; color: tile.paper }
                    Controls.TextField {
                        id: title
                        Layout.fillWidth: true
                        text: tile.modelData.title; placeholderText: "Title"
                        selectByMouse: true
                        font.family: board.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold
                        color: tile.paper; placeholderTextColor: Qt.alpha(tile.paper, 0.45)
                        background: null; leftPadding: 4; topPadding: 2; bottomPadding: 2
                        onEditingFinished: if (text !== tile.modelData.title) board.act({ op: "title", id: tile.modelData.id, title: text })
                    }
                    // colour dots: click one to recolour in place
                    Repeater {
                        model: tile.asking ? [] : board.names
                        delegate: Rectangle {
                            id: dot
                            required property string modelData
                            width: 14; height: 14; radius: 7
                            color: board.tint(modelData)
                            opacity: modelData === tile.modelData.color ? 1 : 0.45
                            border.color: modelData === tile.modelData.color ? board.ui.ink : "transparent"
                            MouseArea {
                                anchors.fill: parent; anchors.margins: -3; cursorShape: Qt.PointingHandCursor
                                onClicked: board.act({ op: "color", id: tile.modelData.id, color: dot.modelData })
                            }
                        }
                    }
                    Tool {
                        visible: !tile.asking
                        symbol: tile.modelData.pinned ? "keep_off" : "keep"; fallback: tile.modelData.pinned ? "Unpin" : "Pin"
                        hint: tile.modelData.pinned ? "Unpin: let it fade away" : "Pin: keep it on screen"
                        selected: tile.modelData.pinned; accent: tile.paper
                        onClicked: board.act({ op: "pin", id: tile.modelData.id, pinned: !tile.modelData.pinned })
                    }
                    Tool {
                        visible: !tile.asking
                        symbol: "delete"; fallback: "Del"; hint: "Delete this sticky"
                        onClicked: board.act({ op: "ask_delete", id: tile.modelData.id })
                    }
                }

                // delete always asks first
                RowLayout {
                    visible: tile.asking
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        Layout.fillWidth: true; text: "Delete this sticky? This cannot be undone."
                        font.family: board.ui.sans; font.pixelSize: 13; color: board.ui.danger; elide: Text.ElideRight
                    }
                    Tool { text: "Keep"; onClicked: board.act({ op: "show", id: tile.modelData.id }) }
                    Tool {
                        text: "Delete"; selected: true; accent: board.ui.danger
                        onClicked: board.act({ op: "delete", id: tile.modelData.id, confirm: true })
                    }
                }

                // the free text, edited in place and saved when you click away
                Controls.TextArea {
                    id: body
                    Layout.fillWidth: true
                    visible: text !== "" || tile.modelData.items.length === 0 || activeFocus
                    text: tile.modelData.text
                    placeholderText: "Type here"
                    wrapMode: TextEdit.Wrap; selectByMouse: true
                    font.family: board.ui.sans; font.pixelSize: 14
                    color: board.ui.ink; placeholderTextColor: board.ui.dim
                    background: null; padding: 4
                    Component.onCompleted: if (board.payload.focus === tile.modelData.id && tile.modelData.text === "" && tile.modelData.items.length === 0) forceActiveFocus()
                    onActiveFocusChanged: if (!activeFocus && text !== tile.modelData.text) board.act({ op: "text", id: tile.modelData.id, text: text })
                }

                // checklist
                Repeater {
                    model: tile.modelData.items
                    delegate: RowLayout {
                        id: row
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        spacing: 6
                        Rectangle {
                            width: 20; height: 20; radius: 6
                            color: row.modelData.done ? Qt.alpha(tile.paper, 0.85) : "transparent"
                            border.color: tile.paper; border.width: 1.5
                            Text {
                                anchors.centerIn: parent; visible: row.modelData.done
                                text: "✓"; color: "#121929"; font.pixelSize: 13; font.bold: true
                            }
                            MouseArea {
                                anchors.fill: parent; anchors.margins: -4; cursorShape: Qt.PointingHandCursor
                                onClicked: board.act({ op: "toggle", id: tile.modelData.id, item: row.index, done: !row.modelData.done })
                            }
                        }
                        Controls.TextField {
                            Layout.fillWidth: true
                            text: row.modelData.t; selectByMouse: true
                            font.family: board.ui.sans; font.pixelSize: 14; font.strikeout: row.modelData.done
                            color: row.modelData.done ? board.ui.dim : board.ui.ink
                            background: null; topPadding: 3; bottomPadding: 3
                            onEditingFinished: if (text !== row.modelData.t) board.act({ op: "item", id: tile.modelData.id, item: row.index, text: text })
                        }
                        Tool {
                            symbol: "close"; fallback: "x"; hint: "Remove item"; implicitHeight: 24
                            onClicked: board.act({ op: "remove_item", id: tile.modelData.id, item: row.index })
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Sym { text: "add"; size: 16; color: Qt.alpha(tile.paper, 0.8) }
                    Controls.TextField {
                        id: add
                        Layout.fillWidth: true
                        placeholderText: "Add a checklist item"; selectByMouse: true
                        font.family: board.ui.sans; font.pixelSize: 13
                        color: board.ui.ink; placeholderTextColor: board.ui.dim
                        background: null; topPadding: 3; bottomPadding: 3
                        onAccepted: { if (text.trim() !== "") board.act({ op: "add_item", id: tile.modelData.id, text: text }); text = "" }
                    }
                    Tool {
                        visible: tile.modelData.items.some(i => i.done)
                        text: "Clear done"; implicitHeight: 24
                        onClicked: board.act({ op: "clear_done", id: tile.modelData.id })
                    }
                }
            }
        }
    }
}
