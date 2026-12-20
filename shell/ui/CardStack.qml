import QtQuick
import QtQuick.Layouts
import "c"
import "CardStack"

// Host for result cards. In: cards [{id,type,title,icon,body,actions[],state,urgency,ts,quiet}].
// Out: action(cardId, actionId), dismiss(id), pin(id). Empty = renders nothing.
// Order: newest sits next to the bar. barAtTop flips the direction (stack grows downward).
FocusScope {
    id: root
    property var cards: []
    property int maxVisible: 3
    property bool barAtTop: false
    property var typeSources: ({})           // card type -> QML url (AnswerCards etc.); unset = generic body
    signal action(string cardId, string actionId)
    signal dismiss(string id)
    signal pin(string id)

    property var faded: ({})                 // ids hidden by auto-fade or dismiss (host side)
    property var pinnedIds: ({})
    property var seen: ({})
    property bool showAll: false

    function _id(c) { return String(c.id) }
    readonly property var live: {
        var a = [], i
        for (i = 0; i < cards.length; i++) if (!faded[_id(cards[i])]) a.push({ c: cards[i], n: i })
        a.sort(function (x, y) { var d = (x.c.ts || 0) - (y.c.ts || 0); return d !== 0 ? d : x.n - y.n })
        return a.map(function (x) { return x.c })
    }
    // newest first; high urgency is never hidden behind the +N chip
    readonly property var shown: {
        if (showAll || live.length <= maxVisible) return live
        var keep = {}, n = 0, i
        for (i = live.length - 1; i >= 0; i--) if (live[i].urgency === "high" && n < maxVisible) { keep[i] = 1; n++ }
        for (i = live.length - 1; i >= 0 && n < maxVisible; i--) if (!keep[i]) { keep[i] = 1; n++ }
        return live.filter(function (c, k) { return keep[k] })
    }
    readonly property int overflow: live.length - shown.length
    readonly property bool hasCards: shown.length > 0

    visible: hasCards
    implicitWidth: Theme.stackW
    implicitHeight: hasCards ? col.implicitHeight : 0
    Accessible.role: Accessible.List
    Accessible.name: qsTr("Cards")

    Announcer { id: announcer }

    onCardsChanged: {
        var ids = {}, i, c
        for (i = 0; i < cards.length; i++) {
            c = cards[i]; var id = _id(c); ids[id] = 1
            if (!seen[id]) {
                seen[id] = 1
                delete faded[id]            // a re-used id is a new card
                if (!c.quiet)
                    announcer.announce((c.title || "") + (c.body || c.text ? ". " + (c.body || c.text) : ""), c.urgency === "high")
            }
        }
        for (var k in seen) if (!ids[k]) { delete seen[k]; delete faded[k]; delete pinnedIds[k] }
        faded = faded; pinnedIds = pinnedIds
        if (live && live.length <= maxVisible) showAll = false
    }

    function focusFirst() { var it = list.itemAt(0); if (it) it.forceActiveFocus() }
    function _hide(id) { faded[id] = true; faded = faded; root.dismiss(id) }
    function _step(from, dir) {
        var n = list.count, j = from + dir
        if (j >= 0 && j < n) list.itemAt(j).forceActiveFocus()
        else if (dir > 0 && overflowChip.visible) overflowChip.forceActiveFocus()
    }

    // bar at bottom: stack above it, oldest first so the newest ends next to the bar.
    // bar at top: stack below it, newest first.
    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.sm
        layoutDirection: Qt.LeftToRight

        Chip {
            id: overflowChip
            visible: root.barAtTop ? false : root.overflow > 0 || (root.showAll && root.live.length > root.maxVisible)
            Layout.alignment: Qt.AlignHCenter
            iconName: "expand_less"
            text: root.showAll ? qsTr("Show fewer") : qsTr("+%1 more").arg(root.overflow)
            checkable: false
            onClicked: root.showAll = !root.showAll
        }
        Repeater {
            id: list
            model: root.barAtTop ? root.shown.slice().reverse() : root.shown
            delegate: CardItem {
                required property var modelData
                required property int index
                Layout.fillWidth: true
                card: modelData
                typeSources: root.typeSources
                atTop: root.barAtTop
                pinned: !!root.pinnedIds[cid]
                onAction: function (a) { root.action(cid, a) }
                onDismiss: root._hide(cid)
                onPin: { root.pinnedIds[cid] = !root.pinnedIds[cid]; root.pinnedIds = root.pinnedIds; root.pin(cid) }
                onStep: function (d) { root._step(index, d) }
            }
        }
        Chip {
            id: overflowChipBottom
            visible: root.barAtTop && (root.overflow > 0 || (root.showAll && root.live.length > root.maxVisible))
            Layout.alignment: Qt.AlignHCenter
            iconName: "expand_more"
            text: root.showAll ? qsTr("Show fewer") : qsTr("+%1 more").arg(root.overflow)
            checkable: false
            onClicked: root.showAll = !root.showAll
        }
    }
}
