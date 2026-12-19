import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "UsagePage"
import "UsagePage/Money.js" as M

// Settings > Usage. What Nimbus has spent today and this month, against optional budgets, split by model.
// Costs are estimates; local models are free. Alerts at 80 % and 100 % raise a Toast, an Island pill and an
// assertive announcement. The host owns the truth and echoes changes back through `usage`.
Item {
    id: root

    // ---- in ----
    // usage: {today, month, limitDay, limitMonth, byModel[], currency, days[]}
    //   today / month: number, or {cost, tokens, calls, unpriced}
    //   byModel: [{name, cost, tokens, calls, free, unpriced}]
    //   the daemon's own shape also works: budget{daily,monthly}, providers[]
    property var usage: ({})
    // usage_alert event: {level: 80|100, kind: "daily"|"monthly", text}. Set it again to raise another alert.
    property var alert: ({})
    property bool loading: false
    property string error: ""
    property real scrollY: 0                        // render/test hook: scroll offset applied once laid out
    Timer { id: scrollTimer; interval: 120; onTriggered: flick.contentY = root.scrollY }
    onScrollYChanged: if (scrollY > 0) scrollTimer.restart()

    // ---- out ----
    signal usageBudget(var patch)              // {daily: n} and/or {monthly: n}; 0 = no limit (daemon usage_budget)
    signal refresh()                           // ask the daemon for a fresh `usage` event
    signal dismissError()
    signal pillRequested(var pill)             // {id, kind:"usage", label, progress, tone, quiet} for the Island

    // ---- derived ----
    readonly property var u: usage ? usage : ({})
    readonly property string currency: u.currency ? u.currency : "USD"
    readonly property real todayCost: M.cost(u.today)
    readonly property real monthCost: M.cost(u.month)
    readonly property real limitDay: u.limitDay !== undefined ? Number(u.limitDay) : (u.budget && u.budget.daily ? Number(u.budget.daily) : 0)
    readonly property real limitMonth: u.limitMonth !== undefined ? Number(u.limitMonth) : (u.budget && u.budget.monthly ? Number(u.budget.monthly) : 0)
    readonly property var models: {
        var src = u.byModel ? u.byModel : (u.providers ? u.providers : [])
        var out = src.slice()
        out.sort(function (a, b) { return M.cost(b) - M.cost(a) })
        return out
    }
    readonly property var days: u.days ? u.days : []
    readonly property bool hasUsage: todayCost > 0 || monthCost > 0 || M.tokenCount(u.today) > 0 || M.tokenCount(u.month) > 0 || models.length > 0
    readonly property bool narrow: width < 620
    property bool showAll: false
    readonly property int collapsedCount: 6
    readonly property var shownModels: showAll || models.length <= collapsedCount + 1 ? models : models.slice(0, collapsedCount)
    readonly property bool hasUnpriced: { for (var i = 0; i < models.length; ++i) if (models[i].unpriced) return true; return (u.today && u.today.unpriced > 0) || false }

    // toast state
    property string toastText: ""
    property string toastTone: "neutral"
    property string toastIcon: "info"
    property string toastAction: ""
    property var toastUndo: null
    property bool toastAssertive: false

    implicitWidth: 640
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Usage settings")

    // Render/test hook: seed from `fixture` (flat, or {show, cases:{name:{...}}}).
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        var f = fixture
        if (f.cases && f.show && f.cases[f.show]) f = f.cases[f.show]
        for (var k in f) if (k in root) root[k] = f[k]
    }

    function statusText(spent, limit, kind) {
        var lvl = limit <= 0 ? "none" : spent >= limit ? "over" : spent / limit >= 0.8 ? "warn" : "ok"
        if (lvl === "none") return qsTr("No limit set")
        var pct = Math.round(spent / limit * 100)
        if (lvl === "over") return qsTr("Over the limit by %1").arg(M.money(spent - limit, currency))
        if (lvl === "warn") return qsTr("%1% used, close to the limit").arg(pct)
        return qsTr("%1% used").arg(pct)
    }
    function levelOf(spent, limit) { return limit <= 0 ? "none" : spent >= limit ? "over" : spent / limit >= 0.8 ? "warn" : "ok" }

    function showToast(text, tone, icon, action, undo, assertive) {
        toastText = ""
        toastText = text; toastTone = tone; toastIcon = icon
        toastAction = action; toastUndo = undo; toastAssertive = assertive
    }

    onAlertChanged: {
        if (!alert || !alert.level) return
        var over = Number(alert.level) >= 100
        var kind = alert.kind === "monthly" ? qsTr("monthly") : qsTr("daily")
        var text = alert.text ? alert.text
            : over ? qsTr("You went over your %1 budget.").arg(kind) : qsTr("You have used 80% of your %1 budget.").arg(kind)
        showToast(text, over ? "danger" : "warning", over ? "error" : "warning", "", null, true)
        announcer.announce(text, true)
        var spent = alert.kind === "monthly" ? monthCost : todayCost
        var limit = alert.kind === "monthly" ? limitMonth : limitDay
        pillRequested({ id: "usage", kind: "usage", label: M.money(spent, currency) + (limit > 0 ? " / " + M.money(limit, currency) : ""),
                        progress: limit > 0 ? Math.min(1, spent / limit) : 0, tone: over ? "danger" : "warning", quiet: false })
    }

    Announcer { id: announcer }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2 + (toastLoader.active ? 72 : 0)
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Math.max(Theme.sp.xxxl, (flick.width - width) / 2); y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl

            // ------------------------------------------------ header
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Label { Layout.fillWidth: true; text: qsTr("Usage"); role: "title"; Accessible.role: Accessible.Heading }
                    Label { Layout.fillWidth: true; text: qsTr("Costs are estimates from token counts. Local models are free."); role: "caption"; dim: true }
                }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading usage") }
                Button {
                    visible: !root.loading
                    text: qsTr("Refresh"); iconName: "sync"; variant: "subtle"
                    onClicked: root.refresh()
                }
            }

            Banner {
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Couldn't load usage")
                text: root.error
                actionText: qsTr("Retry")
                dismissible: true
                onAction: root.refresh()
                onDismissed: root.dismissError()
            }

            // ------------------------------------------------ loading skeleton
            GridLayout {
                visible: root.loading && !root.hasUsage
                Layout.fillWidth: true
                columns: root.narrow ? 1 : 2
                columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.lg
                Accessible.ignored: true
                Repeater {
                    model: 2
                    Rectangle {
                        Layout.fillWidth: true; Layout.preferredHeight: 168
                        radius: Theme.r.md; color: Theme.surface
                        border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                        Column {
                            x: Theme.sp.xl; y: Theme.sp.xl; spacing: Theme.sp.md
                            Rectangle { width: 72; height: 12; radius: 4; color: Theme.surfaceRaised }
                            Rectangle { width: 148; height: 40; radius: 6; color: Theme.surfaceRaised }
                            Rectangle { width: 200; height: 8; radius: 4; color: Theme.surfaceRaised }
                        }
                    }
                }
            }

            // ------------------------------------------------ nothing yet
            EmptyState {
                visible: !root.loading && !root.hasUsage && root.error === ""
                Layout.fillWidth: true
                Layout.topMargin: Theme.sp.xxl
                icon: "monitoring"
                title: qsTr("No usage yet")
                help: qsTr("Spend shows up here once Nimbus calls a paid model. You can set a daily or monthly limit now and get a warning before it is reached.")
            }

            // ------------------------------------------------ today / this month
            GridLayout {
                visible: root.hasUsage
                Layout.fillWidth: true
                columns: root.narrow ? 1 : 2
                columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.lg
                Repeater {
                    model: [
                        { key: "today", name: qsTr("Today"), per: qsTr("daily"), spent: root.todayCost, limit: root.limitDay, src: root.u.today },
                        { key: "month", name: qsTr("This month"), per: qsTr("monthly"), spent: root.monthCost, limit: root.limitMonth, src: root.u.month }
                    ]
                    Rectangle {
                        id: tile
                        required property var modelData
                        readonly property string lvl: root.levelOf(modelData.spent, modelData.limit)
                        readonly property color ink: lvl === "over" ? Theme.danger : lvl === "warn" ? Theme.warning : Theme.textDim
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        implicitHeight: tileCol.implicitHeight + Theme.sp.xl * 2
                        radius: Theme.r.md
                        color: Theme.surface
                        border.width: lvl === "over" || lvl === "warn" || Theme.hc ? 1 : 1
                        border.color: Theme.hc ? Theme.text : lvl === "over" ? Theme.danger : lvl === "warn" ? Theme.warning : Theme.stroke
                        Accessible.role: Accessible.Grouping
                        Accessible.name: qsTr("%1: %2").arg(modelData.name).arg(M.money(modelData.spent, root.currency))

                        ColumnLayout {
                            id: tileCol
                            anchors.fill: parent; anchors.margins: Theme.sp.xl
                            spacing: Theme.sp.md
                            RowLayout {
                                Layout.fillWidth: true
                                Label { Layout.fillWidth: true; text: tile.modelData.name; role: "bodyStrong"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
                                Badge {
                                    visible: tile.lvl === "warn" || tile.lvl === "over"
                                    text: tile.lvl === "over" ? qsTr("Over limit") : qsTr("80% reached")
                                    icon: tile.lvl === "over" ? "error" : "warning"
                                    tone: tile.lvl === "over" ? "danger" : "warning"
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: M.money(tile.modelData.spent, root.currency)
                                role: "numeral"; wrapMode: Text.NoWrap; elide: Text.ElideRight
                                Accessible.ignored: true
                            }
                            Label {
                                Layout.fillWidth: true
                                text: tile.modelData.limit > 0 ? qsTr("of %1 %2 limit").arg(M.money(tile.modelData.limit, root.currency)).arg(tile.modelData.per)
                                                                : qsTr("No %1 limit set").arg(tile.modelData.per)
                                role: "body"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight
                                Accessible.ignored: true
                            }
                            MeterBar {
                                Layout.fillWidth: true
                                visible: tile.modelData.limit > 0
                                name: tile.modelData.name
                                spent: tile.modelData.spent
                                limit: tile.modelData.limit
                                spentText: M.money(tile.modelData.spent, root.currency)
                                limitText: M.money(tile.modelData.limit, root.currency)
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Theme.sp.sm
                                Accessible.ignored: true
                                Icon { visible: tile.lvl === "warn" || tile.lvl === "over"; name: tile.lvl === "over" ? "error" : "warning"; size: 16; color: tile.ink }
                                Label {
                                    Layout.fillWidth: true
                                    text: root.statusText(tile.modelData.spent, tile.modelData.limit, tile.modelData.key)
                                    role: "caption"; wrapMode: Text.NoWrap; elide: Text.ElideRight
                                    color: tile.lvl === "over" || tile.lvl === "warn" ? tile.ink : Theme.textDim
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                readonly property real tk: M.tokenCount(tile.modelData.src)
                                readonly property real cl: M.calls(tile.modelData.src)
                                visible: tk > 0 || cl > 0
                                text: (tk > 0 ? qsTr("%1 tokens").arg(M.tokens(tk)) : "") + (tk > 0 && cl > 0 ? "  ·  " : "") + (cl > 0 ? (cl === 1 ? qsTr("1 call") : qsTr("%1 calls").arg(cl)) : "")
                                role: "caption"; faint: true; wrapMode: Text.NoWrap; elide: Text.ElideRight
                            }
                        }
                    }
                }
            }

            // ------------------------------------------------ trend
            DayChart {
                visible: root.hasUsage && root.days.length > 1
                Layout.fillWidth: true
                days: root.days
                currency: root.currency
            }

            // ------------------------------------------------ by model
            ColumnLayout {
                visible: root.hasUsage
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("By model")
                    description: qsTr("This month, highest spend first.")
                }
                Label {
                    visible: root.hasUnpriced
                    Layout.fillWidth: true
                    text: qsTr("Some models have no known price, so their cost is not counted in the totals.")
                    role: "caption"; dim: true
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    Accessible.role: Accessible.List
                    Accessible.name: qsTr("Usage by model")
                    Repeater {
                        model: root.shownModels
                        ModelRow {
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            pos: index; count: root.models.length
                            name: modelData.name ? modelData.name : (modelData.model ? modelData.model : qsTr("Unknown model"))
                            cost: M.cost(modelData)
                            tokenCount: M.tokenCount(modelData)
                            callCount: M.calls(modelData)
                            share: root.monthCost > 0 ? M.cost(modelData) / root.monthCost : 0
                            free: modelData.free === true
                            unpriced: modelData.unpriced === true || (modelData.unpriced > 0 && M.cost(modelData) <= 0)
                            currency: root.currency
                        }
                    }
                }
                Button {
                    visible: root.models.length > root.collapsedCount + 1
                    text: root.showAll ? qsTr("Show fewer") : qsTr("Show all %1 models").arg(root.models.length)
                    variant: "subtle"
                    iconName: root.showAll ? "expand_less" : "expand_more"
                    onClicked: root.showAll = !root.showAll
                }
            }

            // ------------------------------------------------ budgets
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Budgets")
                    description: qsTr("Nimbus warns you at 80% and again at 100%. It never stops working because of a budget. Leave empty or 0 for no limit.")
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: root.narrow ? 1 : 2
                    columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.lg
                    Repeater {
                        model: [
                            { key: "daily", label: qsTr("Daily limit (%1)").arg(root.currency), get: function () { return root.limitDay } },
                            { key: "monthly", label: qsTr("Monthly limit (%1)").arg(root.currency), get: function () { return root.limitMonth } }
                        ]
                        TextField {
                            id: fld
                            required property var modelData
                            readonly property real current: modelData.get()
                            property real committed: -1
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            label: modelData.label
                            placeholder: qsTr("No limit")
                            help: error === "" ? qsTr("Applies on Enter or when you leave the field.") : ""
                            clearable: false
                            inputField.inputMethodHints: Qt.ImhFormattedNumbersOnly
                            onCurrentChanged: sync()
                            Component.onCompleted: sync()
                            function sync() {
                                if (inputField.activeFocus) return
                                text = current > 0 ? String(current) : ""
                                error = ""
                            }
                            function commit() {
                                var v = M.parseLimit(text)
                                if (isNaN(v)) { error = qsTr("Enter an amount like 5 or 12.50. 0 turns the limit off."); return }
                                error = ""
                                if (Math.abs(v - current) < 0.005) return
                                var patch = {}
                                patch[modelData.key] = v
                                var undo = {}
                                undo[modelData.key] = current
                                var which = modelData.key === "daily" ? qsTr("Daily") : qsTr("Monthly")
                                root.usageBudget(patch)
                                root.showToast(v > 0 ? qsTr("%1 limit set to %2").arg(which).arg(M.money(v, root.currency))
                                                     : qsTr("%1 limit turned off").arg(which),
                                               "success", "check_circle", qsTr("Undo"), undo, false)
                                announcer.announce(root.toastText, false)
                            }
                            onAccepted: commit()
                            inputField.onActiveFocusChanged: if (!inputField.activeFocus) { commit(); sync() }
                        }
                    }
                }
            }
        }
    }

    // ---------------------------------------------------- toast (bottom, over the page)
    Loader {
        id: toastLoader
        active: root.toastText !== ""
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Theme.sp.xl
        width: Math.min(item ? item.implicitWidth : 0, parent.width - Theme.sp.xxl * 2)
        z: 10
        sourceComponent: Toast {
            text: root.toastText
            icon: root.toastIcon
            tone: root.toastTone
            actionText: root.toastAction
            assertive: root.toastAssertive
            timeout: root.toastAssertive ? 12000 : 6000
            onAction: { if (root.toastUndo) root.usageBudget(root.toastUndo); root.toastText = "" }
            onDismissed: root.toastText = ""
        }
    }
}
