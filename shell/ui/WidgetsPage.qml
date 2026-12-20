import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "WidgetsPage"

// Settings > Widgets. A gallery of desktop widgets (preview + on/off + in-place set up), the pinned desktop layer
// (shown here as a small map; the real layer is WidgetsPage/WidgetLayer.qml in its own click-through window) and
// the sticky notes, editable in place.
//
// In : widgets [{id,type,enabled,pos:{x,y},size:{w,h},config, name?, description?, params?}],
//      stickies [{id,title,text,tint: yellow|orange|pink|purple|blue|green|grey, checklist:[{t,done}], pinned, pos?}],
//      layerVisible, loading, error,
//      confirmAsk (the widget runtime wants a yes/no: {token, id, kind: delete|host|..., prompt} or null).
// Out: widgetSet(id, enabled), move(id, pos), resize(id, size), config(id, cfg), sticky(op),
//      layerToggled(on), arrangeRequested(), dismissError().
//      sticky op is {op: new|text|title|tint|pin|item|add_item|move|delete, id, ...}.
Item {
    id: root

    // ---- in ----
    property var widgets: []
    property var stickies: []
    readonly property var hiddenWidgets: widgets.filter(function (w) { return w.enabled !== true && w.broken !== true })   // hidden by their cross, by voice, or never shown
    property bool layerVisible: true
    property bool loading: false
    property string error: ""
    property var confirmAsk: null

    // ---- out ----
    signal widgetSet(string id, bool enabled)
    signal move(string id, var pos)
    signal resize(string id, var size)
    signal config(string id, var cfg)
    signal sticky(var op)
    signal layerToggled(bool on)
    signal arrangeRequested()
    signal dismissError()
    signal answer(string token, bool ok)

    property string editingId: ""
    property string confirmId: ""
    readonly property bool narrow: width < 560
    readonly property int cols: Math.max(1, Math.min(3, Math.floor((Math.min(width - Theme.sp.xxxl * 2, 960) + Theme.sp.lg) / (232 + Theme.sp.lg))))
    readonly property int onCount: widgets.filter(function (w) { return w.enabled }).length
    readonly property var names: ({
        "clock": [qsTr("Clock"), qsTr("Time and date at a glance.")],
        "clock-gauge": [qsTr("Clock and gauges"), qsTr("Time with a small system gauge.")],
        "system": [qsTr("System"), qsTr("CPU, memory and disk.")],
        "system-monitor": [qsTr("System monitor"), qsTr("CPU, memory and disk, live.")],
        "pomodoro": [qsTr("Focus timer"), qsTr("Work and break intervals.")],
        "now-playing": [qsTr("Now playing"), qsTr("The track playing right now.")],
        "weather-glance": [qsTr("Weather"), qsTr("Temperature and outlook.")],
        "exam-countdown": [qsTr("Countdown"), qsTr("Days left to a date you pick.")],
        "usd-inr": [qsTr("Exchange rate"), qsTr("Dollar to rupee, updated hourly.")],
        "notes": [qsTr("Notes"), qsTr("Your latest notes.")],
        "agenda": [qsTr("Agenda"), qsTr("Today on your calendar.")],
        "timers": [qsTr("Timers"), qsTr("Running timers and reminders.")]
    })
    function titleOf(w) { return w.name || (names[w.type] ? names[w.type][0] : String(w.type).replace(/[-_]/g, " ")) }
    function descOf(w) { return w.description || (names[w.type] ? names[w.type][1] : "") }
    function noteOf(id) { for (var i = 0; i < stickies.length; ++i) if (stickies[i].id === id) return stickies[i]; return null }
    function heading(n) { var t = (n && n.text ? n.text : "").split("\n")[0].trim(); return t !== "" ? t : qsTr("Empty note") }

    implicitWidth: 760
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Widgets settings")

    // Render/test hook: seed the inputs from the `fixture` context property.
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    Announcer { id: announcer }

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
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 960)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; text: qsTr("Widgets"); role: "title"; Accessible.role: Accessible.Heading }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading widgets") }
                Button {
                    text: qsTr("New sticky note"); iconName: "add"
                    onClicked: root.sticky({ op: "new" })
                }
            }

            Banner {
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Couldn't update widgets")
                text: root.error
                dismissible: true
                onDismissed: root.dismissError()
            }

            // ------------------------------------------------ desktop layer
            ColumnLayout {
                visible: root.onCount > 0 || root.stickies.some(function (n) { return n.pinned })
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("On your desktop")
                    description: qsTr("Widgets and pinned notes sit above your wallpaper. Clicks pass through everywhere else.")
                    Toggle {
                        implicitWidth: 40
                        Binding on checked { value: root.layerVisible }
                        Accessible.name: qsTr("Show widgets on the desktop")
                        onToggled: root.layerToggled(checked)
                    }
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: root.narrow ? 1 : 2
                    columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.md
                    // a small map of the desktop; the real layer drawn at 1920 x 1080 and scaled
                    Rectangle {
                        id: map
                        Layout.fillWidth: true
                        Layout.maximumWidth: 520
                        Layout.preferredHeight: width * 9 / 16
                        radius: Theme.r.md
                        color: Theme.bg
                        border.width: 1; border.color: Theme.stroke
                        clip: true
                        opacity: root.layerVisible ? 1 : 0.4
                        Accessible.role: Accessible.Graphic
                        Accessible.name: qsTr("Desktop layout: %1 widgets and %2 pinned notes")
                            .arg(root.onCount).arg(root.stickies.filter(function (n) { return n.pinned }).length)
                        Item {
                            width: 1920; height: 1080
                            scale: map.width / 1920
                            transformOrigin: Item.TopLeft
                            WidgetLayer {
                                anchors.fill: parent
                                widgets: root.widgets
                                stickies: root.stickies
                                interactive: false
                            }
                        }
                    }
                    ColumnLayout {
                        Layout.alignment: Qt.AlignTop
                        spacing: Theme.sp.md
                        Button {
                            text: qsTr("Arrange with keyboard"); iconName: "open_in_new"
                            enabled: root.layerVisible
                            reason: qsTr("Show widgets on the desktop first")
                            onClicked: root.arrangeRequested()
                        }
                        Label { Layout.fillWidth: root.narrow; Layout.preferredWidth: root.narrow ? -1 : 220; role: "caption"; dim: true
                            text: qsTr("Arrow keys move a widget. Alt and arrow keys resize it. Shift moves in bigger steps. Esc finishes.") }
                        Row { spacing: Theme.sp.xs
                            KeyCap { keys: ["Alt", "←↑→↓"] } }
                    }
                }
            }

            // ------------------------------------------------ hidden: put away with their cross or by voice, still here
            ColumnLayout {
                visible: root.hiddenWidgets.length > 0
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Hidden")
                    description: qsTr("Put away from the desktop. Show one to bring it back where you left it.")
                }
                Repeater {
                    model: root.hiddenWidgets
                    delegate: RowLayout {
                        required property var modelData
                        Layout.fillWidth: true
                        spacing: Theme.sp.md
                        Label { Layout.fillWidth: true; text: root.titleOf(modelData); elide: Text.ElideRight }
                        Button {
                            text: qsTr("Show")
                            onClicked: { root.widgetSet(modelData.id, true); announcer.announce(qsTr("%1 added to the desktop").arg(root.titleOf(modelData)), false) }
                        }
                    }
                }
            }

            // ------------------------------------------------ gallery
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Gallery")
                    description: root.widgets.length > 0 ? qsTr("%1 of %2 on the desktop").arg(root.onCount).arg(root.widgets.length) : ""
                }
                EmptyState {
                    visible: root.widgets.length === 0 && !root.loading
                    Layout.fillWidth: true
                    icon: "widgets"
                    title: qsTr("No widgets available")
                    help: qsTr("Ask Nimbus to make one, for example “add a widget that shows my next meeting”.")
                }
                GridLayout {
                    visible: root.widgets.length > 0
                    Layout.fillWidth: true
                    columns: root.cols
                    columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.lg
                    Repeater {
                        model: root.widgets
                        delegate: WidgetTile {
                            required property var modelData
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            Layout.alignment: Qt.AlignTop
                            widget: modelData
                            title: root.titleOf(modelData)
                            description: root.descOf(modelData)
                            editing: root.editingId === modelData.id
                            onSetEnabled: function (on) {
                                root.widgetSet(modelData.id, on)
                                announcer.announce(on ? qsTr("%1 added to the desktop").arg(title) : qsTr("%1 removed from the desktop").arg(title), false)
                            }
                            onToggleEditing: root.editingId = editing ? "" : modelData.id
                            onConfigEdited: function (cfg) { root.config(modelData.id, cfg) }
                        }
                    }
                }
            }

            // ------------------------------------------------ sticky notes
            ColumnLayout {
                visible: root.stickies.length > 0
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Sticky notes")
                    description: qsTr("Pinned notes stay on the desktop. Unpinned notes are kept here.")
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: root.narrow ? 1 : 2
                    columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.lg
                    Repeater {
                        model: root.stickies
                        delegate: StickyEditor {
                            required property var modelData
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            Layout.alignment: Qt.AlignTop
                            note: modelData
                            onSticky: function (op) { root.sticky(op) }
                            onDeleteRequested: { root.confirmId = modelData.id; confirm.open() }
                        }
                    }
                }
            }
        }
    }

    Dialog {
        id: confirm
        title: qsTr("Delete this note?")
        body: qsTr("“%1” will be removed. This can't be undone.").arg(root.heading(root.noteOf(root.confirmId)))
        confirmText: qsTr("Delete note")
        destructive: true
        onAccepted: { root.sticky({ op: "delete", id: root.confirmId }); root.confirmId = ""; close() }
        onRejected: { root.confirmId = ""; close() }
    }

    // the widget runtime asks before it deletes a widget or lets one read a device on the network
    onConfirmAskChanged: if (confirmAsk && confirmAsk.token) ask.open(); else ask.close()
    Dialog {
        id: ask
        title: qsTr("Widgets")
        body: root.confirmAsk ? String(root.confirmAsk.prompt || "") : ""
        confirmText: qsTr("Yes")
        cancelText: qsTr("No")
        destructive: !!root.confirmAsk && root.confirmAsk.kind === "delete"
        onAccepted: if (root.confirmAsk) root.answer(root.confirmAsk.token, true)
        onRejected: if (root.confirmAsk) root.answer(root.confirmAsk.token, false)
    }
}
