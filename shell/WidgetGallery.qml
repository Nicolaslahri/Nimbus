pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Settings > Gallery: add widgets from the gallery, see them live, change their settings, remove them.
// Talks to nimbusd through ui.toClient (cmd: gallery, gallery_add, gallery_set, gallery_remove, gallery_act).
Item {
    id: gallery
    required property var ui
    property var field: null
    implicitHeight: 330
    Layout.fillWidth: true
    Layout.preferredHeight: 330
    readonly property bool symbols: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property var catalog: ui.galleryCatalog || []
    readonly property var models: ui.galleryModels || []

    function send(o) { ui.toClient(o) }
    function countOf(type) { return models.filter(m => m.type === type).length }
    function preview(m) {
        if (m.error) return m.error
        const t = m.rows.find(r => r.type === "text" && r.text !== "")
        const l = m.rows.find(r => r.type === "list")
        if (l && l.items.length) return l.items.map(i => i.title).slice(0, 2).join(" · ")
        return t ? t.text : ""
    }

    // keep the previews live while this page is open
    Timer { interval: 3000; repeat: true; running: gallery.visible; triggeredOnStart: true; onTriggered: gallery.send({ cmd: "gallery" }) }

    component Action: NimbusButton { ui: gallery.ui }
    component Glyph: Text {
        required property string name
        property string fallback: "•"
        text: gallery.symbols ? name : fallback
        font.family: gallery.symbols ? "Material Symbols Rounded" : gallery.ui.sans
        font.pixelSize: 20
    }

    Flickable {
        id: scroller
        anchors.fill: parent
        contentWidth: width; contentHeight: column.implicitHeight
        clip: true; boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar {}
        ColumnLayout {
            id: column
            width: scroller.width - 12; spacing: 10

            // ---- a confirmation (deleting a widget or a task) or an error from the last action
            Rectangle {
                visible: gallery.ui.galleryConfirm !== null && gallery.ui.galleryConfirm !== undefined
                Layout.fillWidth: true; implicitHeight: ask.implicitHeight + 20; radius: 12
                color: "#2a2230"; border.color: "#ffca89"
                RowLayout {
                    id: ask
                    anchors.fill: parent; anchors.margins: 10; spacing: 8
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        text: gallery.ui.galleryConfirm ? gallery.ui.galleryConfirm.message : ""
                        textFormat: Text.PlainText
                        font.family: gallery.ui.sans; font.pixelSize: 13; color: gallery.ui.ink
                    }
                    Action { text: "Cancel"; onClicked: gallery.ui.galleryConfirm = null }
                    Action {
                        text: "Yes, do it"; primary: true; accent: "#ffca89"
                        onClicked: {
                            const c = gallery.ui.galleryConfirm
                            gallery.ui.galleryConfirm = null
                            gallery.send({ cmd: c.cmd, uid: c.uid, action: c.action, args: c.args, confirmed: true })
                        }
                    }
                }
            }
            Text {
                visible: gallery.ui.galleryMsg !== ""
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                text: gallery.ui.galleryMsg
                font.family: gallery.ui.sans; font.pixelSize: 12; color: "#ffca89"
            }

            // ---- added widgets
            Text {
                visible: gallery.models.length > 0
                text: "Your widgets"; font.family: gallery.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: gallery.ui.ink
            }
            Repeater {
                model: gallery.models
                delegate: Rectangle {
                    id: card
                    required property var modelData
                    property bool open: false
                    Layout.fillWidth: true; implicitHeight: body.implicitHeight + 20; radius: 14
                    color: "#101220"; border.color: gallery.ui.hairline
                    ColumnLayout {
                        id: body
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 10; spacing: 8
                        RowLayout {
                            spacing: 10
                            Glyph { name: card.modelData.icon; color: card.modelData.accent }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 1
                                Text { text: card.modelData.name; font.family: gallery.ui.sans; font.pixelSize: 13; font.weight: Font.Medium; color: gallery.ui.ink }
                                Text {
                                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                                    text: gallery.preview(card.modelData)
                                    font.family: gallery.ui.sans; font.pixelSize: 12; color: gallery.ui.dim
                                }
                            }
                            Action { visible: card.modelData.params.length > 0; symbol: "tune"; fallback: "…"; hint: "Widget settings"; selected: card.open; onClicked: card.open = !card.open }
                            Action { symbol: "delete"; fallback: "×"; hint: "Remove widget"; onClicked: gallery.send({ cmd: "gallery_remove", uid: card.modelData.uid }) }
                        }
                        // live rows: bars, tick lists, buttons
                        Repeater {
                            model: card.modelData.rows
                            delegate: ColumnLayout {
                                id: rowItem
                                required property var modelData
                                Layout.fillWidth: true; spacing: 4
                                visible: modelData.type === "bar" || modelData.type === "list" || modelData.type === "buttons"
                                RowLayout {
                                    visible: rowItem.modelData.type === "bar"; Layout.fillWidth: true; spacing: 8
                                    Text { text: rowItem.modelData.label; Layout.preferredWidth: 52; font.family: gallery.ui.sans; font.pixelSize: 12; color: gallery.ui.dim }
                                    Rectangle {
                                        Layout.fillWidth: true; implicitHeight: 6; radius: 3; color: "#262a40"
                                        Rectangle { width: parent.width * (rowItem.modelData.pct || 0) / 100; height: parent.height; radius: 3; color: card.modelData.accent }
                                    }
                                    Text { text: rowItem.modelData.text; font.family: gallery.ui.sans; font.pixelSize: 12; color: gallery.ui.ink }
                                }
                                Repeater {
                                    model: rowItem.modelData.type === "list" ? rowItem.modelData.items : []
                                    delegate: RowLayout {
                                        id: it
                                        required property var modelData
                                        Layout.fillWidth: true; spacing: 6
                                        Action {
                                            visible: card.modelData.actions.some(a => a.id === "toggle")
                                            symbol: it.modelData.checked ? "check_circle" : "radio_button_unchecked"; fallback: it.modelData.checked ? "✓" : "○"
                                            hint: "Tick"; onClicked: gallery.send({ cmd: "gallery_act", uid: card.modelData.uid, action: "toggle", args: { id: it.modelData.id } })
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true; spacing: 0
                                            Text {
                                                Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText; text: it.modelData.title
                                                font.family: gallery.ui.sans; font.pixelSize: 13; font.strikeout: it.modelData.checked
                                                color: it.modelData.checked ? gallery.ui.dim : gallery.ui.ink
                                            }
                                            Text { visible: it.modelData.sub !== ""; text: it.modelData.sub; textFormat: Text.PlainText; font.family: gallery.ui.sans; font.pixelSize: 11; color: gallery.ui.dim }
                                        }
                                        Action {
                                            visible: card.modelData.actions.some(a => a.id === "remove")
                                            symbol: "close"; fallback: "×"; hint: "Delete task"
                                            onClicked: gallery.send({ cmd: "gallery_act", uid: card.modelData.uid, action: "remove", args: { id: it.modelData.id } })
                                        }
                                    }
                                }
                                Text {
                                    visible: rowItem.modelData.type === "list" && rowItem.modelData.items.length === 0
                                    text: rowItem.modelData.empty; font.family: gallery.ui.sans; font.pixelSize: 12; color: gallery.ui.dim
                                }
                                RowLayout {
                                    visible: rowItem.modelData.type === "buttons"; spacing: 6
                                    Repeater {
                                        model: rowItem.modelData.type === "buttons" ? rowItem.modelData.items : []
                                        delegate: Action {
                                            required property var modelData
                                            text: modelData.label; selected: true; accent: card.modelData.accent
                                            onClicked: gallery.send({ cmd: "gallery_act", uid: card.modelData.uid, action: modelData.action, args: { id: modelData.id } })
                                        }
                                    }
                                }
                            }
                        }
                        // actions that take text (add a task)
                        Repeater {
                            model: card.modelData.actions.filter(a => a.input !== "")
                            delegate: RowLayout {
                                id: typed
                                required property var modelData
                                Layout.fillWidth: true; spacing: 8
                                TextField {
                                    id: typedField
                                    Layout.fillWidth: true; implicitHeight: 34; leftPadding: 10
                                    font.family: gallery.ui.sans; font.pixelSize: 13
                                    placeholderText: typed.modelData.input; placeholderTextColor: gallery.ui.dim; color: gallery.ui.ink
                                    background: Rectangle { radius: 10; color: "#171927"; border.color: typedField.activeFocus ? gallery.ui.cyan : gallery.ui.hairline }
                                    onAccepted: typedAdd.go()
                                }
                                Action {
                                    id: typedAdd
                                    primary: true; text: typed.modelData.label; implicitHeight: 32
                                    function go() {
                                        if (!typedField.text.trim()) return
                                        gallery.send({ cmd: "gallery_act", uid: card.modelData.uid, action: typed.modelData.id, args: { text: typedField.text } })
                                        typedField.clear()
                                    }
                                    onClicked: go()
                                }
                            }
                        }
                        // settings of this widget
                        ColumnLayout {
                            visible: card.open; Layout.fillWidth: true; spacing: 6
                            Repeater {
                                model: card.open ? card.modelData.params : []
                                delegate: ColumnLayout {
                                    id: prm
                                    required property var modelData
                                    Layout.fillWidth: true; spacing: 2
                                    readonly property var cur: card.modelData.params_now ? card.modelData.params_now[modelData.key] : undefined
                                    Text { text: prm.modelData.label; Layout.fillWidth: true; wrapMode: Text.Wrap; font.family: gallery.ui.sans; font.pixelSize: 12; color: gallery.ui.dim }
                                    Action {
                                        visible: prm.modelData.type === "bool" || prm.modelData.type === "choice"
                                        text: prm.modelData.type === "bool" ? (prm.cur ? "On" : "Off") : String(prm.cur)
                                        selected: true; accent: gallery.ui.violet
                                        onClicked: {
                                            const v = {}
                                            if (prm.modelData.type === "bool") v[prm.modelData.key] = !prm.cur
                                            else { const o = prm.modelData.options; v[prm.modelData.key] = o[(o.indexOf(prm.cur) + 1) % o.length] }
                                            gallery.send({ cmd: "gallery_set", uid: card.modelData.uid, params: v })
                                        }
                                    }
                                    TextField {
                                        id: prmField
                                        visible: prm.modelData.type === "text" || prm.modelData.type === "number" || prm.modelData.type === "lines"
                                        Layout.fillWidth: true; implicitHeight: 32; leftPadding: 10
                                        text: prm.cur === undefined ? "" : String(prm.cur).replace(/\n/g, " ; ")
                                        font.family: gallery.ui.sans; font.pixelSize: 13; color: gallery.ui.ink
                                        background: Rectangle { radius: 10; color: "#171927"; border.color: prmField.activeFocus ? gallery.ui.cyan : gallery.ui.hairline }
                                        onEditingFinished: {
                                            const v = {}
                                            v[prm.modelData.key] = prm.modelData.type === "lines" ? text.split(";").map(s => s.trim()).filter(s => s).join("\n") : text
                                            gallery.send({ cmd: "gallery_set", uid: card.modelData.uid, params: v })
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // ---- the gallery
            Text {
                text: "Add a widget"; font.family: gallery.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: gallery.ui.ink
            }
            GridLayout {
                Layout.fillWidth: true; columns: 2; rowSpacing: 8; columnSpacing: 8
                Repeater {
                    model: gallery.catalog
                    delegate: Rectangle {
                        id: tile
                        required property var modelData
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        implicitHeight: 74; radius: 14
                        color: "#101220"; border.color: gallery.ui.hairline
                        opacity: modelData.available ? 1 : 0.45
                        RowLayout {
                            anchors.fill: parent; anchors.margins: 10; spacing: 10
                            Glyph { name: tile.modelData.icon; color: tile.modelData.accent; Layout.alignment: Qt.AlignTop }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                Text { text: tile.modelData.name; font.family: gallery.ui.sans; font.pixelSize: 13; font.weight: Font.Medium; color: gallery.ui.ink }
                                Text {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight; textFormat: Text.PlainText
                                    text: tile.modelData.available ? tile.modelData.description : "Not available on this system"
                                    font.family: gallery.ui.sans; font.pixelSize: 11; color: gallery.ui.dim
                                }
                            }
                            Action {
                                enabled: tile.modelData.available
                                symbol: "add"; fallback: "+"
                                hint: "Add " + tile.modelData.name + (gallery.countOf(tile.modelData.id) ? " (you have " + gallery.countOf(tile.modelData.id) + ")" : "")
                                onClicked: gallery.send({ cmd: "gallery_add", type: tile.modelData.id })
                            }
                        }
                    }
                }
            }
        }
    }
}
