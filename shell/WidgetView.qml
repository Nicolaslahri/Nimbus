pragma ComponentBehavior: Bound
// The inside of one desktop widget: the Nimbus glass card, the picture (a resolved spec frame, or a checked QML
// widget), a close button and a resize grip on hover, and the inline question when Nimbus needs a yes.
// Hosted by WidgetLayer.qml (a Quickshell PanelWindow on Linux) and windows/widgets_win.py (a frameless Qt window).
import QtQuick
import QtQuick.Layouts
import "bloom/cards-widgets" as CW

Item {
    id: view
    required property var ui          // the bar's palette: glass, hairline, cyan, violet, ink, dim, danger, sans
    property string widgetId: ""
    property string title: ""
    property var frame: null          // spec widget: {style, root}
    property string qmlSource: ""     // QML widget: text already checked by widgets.check_qml
    property var qmlData: ({})        // QML widget: {data, vars}
    property var qmlStyle: ({ background: "glass", radius: 22, padding: 14 })
    property var confirm: null        // {token, id, kind, prompt} from the daemon
    property bool draggable: true
    property bool resizable: true
    property string errorText: ""

    signal act(string name, var args)
    signal answer(string token, bool ok)
    signal hideRequested()
    signal moveBegin()
    signal moveBy(real dx, real dy)
    signal moveEnd()
    signal resizeBegin()
    signal resizeBy(real dx, real dy)
    signal resizeEnd()

    readonly property var style: frame && frame.style ? frame.style : qmlStyle
    readonly property real pad: style.padding !== undefined ? style.padding : 14
    readonly property string bgKind: style.background || "glass"
    readonly property bool asking: confirm !== null && confirm.id === widgetId && (confirm.kind === "action" || confirm.kind === "host")
    readonly property bool hovered: hover.hovered
    property bool dragging: false
    property real arrive: 0           // the tile opens a moment after it appears
    Component.onCompleted: arrive = 1
    Behavior on arrive { NumberAnimation { duration: 600; easing.type: Easing.OutCubic } }
    opacity: arrive; scale: 0.9 + 0.1 * arrive

    HoverHandler { id: hover }
    function slot(item, key, fallback) { return item && item[key] !== undefined ? item[key] : fallback }

    // the skin: glass edged in beads, a cross on hover (bloom/cards-widgets/TileChrome.qml)
    CW.TileChrome {
        id: card
        anchors.fill: parent
        radius: view.style.radius !== undefined ? view.style.radius : 22
        tint: view.ui.cyan
        hc: view.ui.hc === true
        bare: view.bgKind === "none"
        hovered: view.hovered
        dragging: view.dragging
        still: view.ui.reducedMotion === true
        delay: (view.widgetId.length % 7) / 7
        onHideRequested: view.hideRequested()
    }

    // dragging the card (anything that is not a button) moves it
    MouseArea {
        anchors.fill: parent
        enabled: view.draggable
        property real px: 0
        property real py: 0
        cursorShape: pressed ? Qt.ClosedHandCursor : Qt.ArrowCursor
        onPressed: mouse => { px = mouse.x; py = mouse.y; view.dragging = true; view.moveBegin() }
        onPositionChanged: mouse => { if (pressed) view.moveBy(mouse.x - px, mouse.y - py) }
        onReleased: { view.dragging = false; view.moveEnd() }
        onCanceled: { view.dragging = false; view.moveEnd() }
    }

    // ---- the picture
    Item {
        id: body
        x: view.pad; y: view.pad
        width: parent.width - 2 * view.pad
        height: parent.height - 2 * view.pad
        clip: true
        opacity: view.asking ? 0.15 : 1
        Behavior on opacity { NumberAnimation { duration: 120 } }

        Component {
            id: nodeC     // what every container uses for its children: the same WidgetNode, told how to sit in its parent
            WidgetNode {
                required property var modelData
                node: modelData
                ui: view.ui
                self: nodeC
                inRow: view.slot(parent, "isRow", false) === true
                childAlign: view.slot(parent, "childAlign", "start")
                onAct: (name, args) => view.act(name, args)
            }
        }
        Loader {
            id: specLoader
            active: view.frame !== null && view.frame.root !== undefined
            width: parent.width
            sourceComponent: WidgetNode {
                node: view.frame ? view.frame.root : ({})
                ui: view.ui
                self: nodeC
                width: body.width
                onAct: (name, args) => view.act(name, args)
            }
        }

        Item {
            id: qmlHost
            anchors.fill: parent
            property var item: null
            property string builtFor: ""
            readonly property var api: widgetApi
            function rebuild() {
                if (item) { item.visible = false; item.destroy(); item = null }
                view.errorText = ""
                if (view.qmlSource === "") return
                try {
                    item = Qt.createQmlObject(view.qmlSource, qmlHost, "widget-" + view.widgetId)
                    if (item === null) return
                    if ("widget" in item) item.widget = widgetApi
                    item.width = Qt.binding(() => qmlHost.width)
                    item.height = Qt.binding(() => qmlHost.height)
                } catch (e) {
                    const first = e.qmlErrors && e.qmlErrors.length ? e.qmlErrors[0].message : String(e)
                    view.errorText = ("This widget has a mistake: " + first).slice(0, 200)
                }
            }
            Connections { target: view; function onQmlSourceChanged() { qmlHost.rebuild() } }
            Component.onCompleted: rebuild()
        }

        // What a QML widget sees as `widget`: its data, its vars, the palette, and act() to press a named action.
        QtObject {
            id: widgetApi
            readonly property var data: view.qmlData && view.qmlData.data ? view.qmlData.data : ({})
            readonly property var vars: view.qmlData && view.qmlData.vars ? view.qmlData.vars : ({})
            readonly property string name: view.title
            readonly property var theme: ({ cyan: view.ui.cyan, violet: view.ui.violet, ink: view.ui.ink, dim: view.ui.dim,
                                            danger: view.ui.danger, glass: view.ui.glass, hairline: view.ui.hairline,
                                            sans: view.ui.sans })
            function act(name, args) { view.act(String(name), args || ({})) }
        }

        Text {
            visible: view.errorText !== ""
            anchors.fill: parent
            text: view.errorText
            wrapMode: Text.Wrap
            color: view.ui.danger; font.family: view.ui.sans; font.pixelSize: 12
        }
    }

    // ---- hover controls: the cross is the tile's own (TileChrome); the resize grip is below
    MouseArea {
        id: grip
        visible: view.resizable && view.hovered
        width: 22; height: 22
        anchors { right: parent.right; bottom: parent.bottom }
        property real px: 0
        property real py: 0
        cursorShape: Qt.SizeFDiagCursor
        onPressed: mouse => { px = mouse.x; py = mouse.y; view.resizeBegin() }
        onPositionChanged: mouse => { if (pressed) view.resizeBy(mouse.x - px, mouse.y - py) }
        onReleased: view.resizeEnd()
        Canvas {
            anchors.fill: parent
            onPaint: {
                const c = getContext("2d"); c.reset()
                c.strokeStyle = "rgba(255,255,255,0.35)"; c.lineWidth = 1.5; c.lineCap = "round"
                for (let i = 0; i < 2; i++) { const o = 6 + i * 5; c.beginPath(); c.moveTo(width - 4, height - o); c.lineTo(width - o, height - 4); c.stroke() }
            }
        }
    }

    // ---- the question ("Run: send an email...?"), answered in place
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        visible: view.asking
        color: "#f51b1d30"
        border.color: view.ui.cyan
        ColumnLayout {
            anchors { fill: parent; margins: 14 }
            spacing: 10
            Text {
                Layout.fillWidth: true; Layout.fillHeight: true
                text: view.confirm ? view.confirm.prompt : ""
                textFormat: Text.PlainText
                wrapMode: Text.Wrap; elide: Text.ElideRight
                color: view.ui.ink; font.family: view.ui.sans; font.pixelSize: 14
                verticalAlignment: Text.AlignVCenter
            }
            RowLayout {
                spacing: 8
                NimbusButton { ui: view.ui; text: "Yes"; primary: true; onClicked: view.answer(view.confirm.token, true) }
                NimbusButton { ui: view.ui; text: "No"; onClicked: view.answer(view.confirm.token, false) }
            }
        }
    }
}
