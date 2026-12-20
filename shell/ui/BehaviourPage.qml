import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"
import "BehaviourPage"

// Settings > Behaviour: how careful, how chatty and how nosy Nimbus is. Instant apply, no Save button (except the
// spend limits, which are two numbers that belong together).
// Out: review(patch)           {enabled, seconds, categories:{id:bool}, hover, learn}   -> host.setReviewSettings
//      forgetReview()                                                                    -> host.forgetReviewLearning
//      setValue(key, value)    incognito, feedback, quiet, step_mode, run_confirm, auto_update, game_mode, game_auto,
//                              breaks_all|eye|stretch|water|notify, eye_min|stretch_min|water_min, quiet_hours ({start,end}|null),
//                              water_goal (ml), offline_mode
//      saveSpend(perOrder, perDay)                                                       -> daemon, this computer only
Item {
    id: root

    // ---- in: review pause
    property bool reviewEnabled: true
    property real reviewSeconds: 5
    property var reviewCategories: ({})           // {message: true, ...}; a missing key means on
    property bool reviewHover: true
    property bool reviewLearn: true
    // ---- in: everything else
    property bool incognito: false
    property string feedbackLevel: "normal"       // quiet | normal | detailed
    property bool quiet: false
    property bool stepMode: false
    property string runConfirm: "risky"           // risky | always (| off, set by hand in the config file)
    property bool autoUpdate: false
    property bool gameOn: false
    property bool gameAuto: true
    property var breaks: ({})                     // {enabled, eye, stretch, water, notify, eye_min, stretch_min, water_min, quiet_start, quiet_end, goal_ml, glass_ml}
    property string offlineMode: "auto"           // auto | on | off
    property bool offlineNow: false
    property var spend: null                      // {per_order, per_day} in rupees, or null when the wallet is not there
    property bool loading: false
    property string error: ""

    // ---- out
    signal review(var patch)
    signal forgetReview()
    signal setValue(string key, var value)
    signal saveSpend(real perOrder, real perDay)

    property bool forgotten: false
    property string localError: ""
    readonly property var cats: [["message", qsTr("Messages")], ["email", qsTr("Emails")], ["post", qsTr("Posts")], ["submit", qsTr("Forms")],
        ["calendar", qsTr("Calendar")], ["git", qsTr("Git")], ["bulk_delete", qsTr("Bulk deletes")], ["command", qsTr("Commands")],
        ["order_final", qsTr("Final order")]]
    readonly property var holdOptions: [0, 2, 3, 5, 8, 10]
    function _catOn(id) { return (reviewCategories || {})[id] !== false }
    function _catsPicked() { return cats.filter(c => _catOn(c[0])).map(c => c[0]) }
    function _holdCurrent() {
        for (var i = 0; i < holdOptions.length; ++i) if (Math.abs(reviewSeconds - holdOptions[i]) < 0.05) return String(holdOptions[i])
        return ""
    }
    // minutes presets that always include the value in use
    function _gaps(presets, cur) {
        var v = presets.slice()
        if (cur && v.indexOf(cur) < 0) { v.push(cur); v.sort(function (a, b) { return a - b }) }
        return v.map(function (m) { return { value: m, label: qsTr("%1 minutes").arg(m) } })
    }
    // water goal choices in whole litres and half litres, plus whatever the config holds; label in litres and glasses
    function _goals(cur, glass) {
        var v = [1000, 1500, 2000, 2500, 3000, 3500, 4000]
        if (cur > 0 && v.indexOf(cur) < 0) { v.push(cur); v.sort(function (a, b) { return a - b }) }
        var g = glass > 0 ? glass : 250
        return v.map(function (ml) {
            var gl = Math.round(ml / g * 10) / 10
            return { value: ml, label: qsTr("%1 L (%2 glasses)").arg(Math.round(ml / 100) / 10).arg(gl) }
        })
    }
    // "22:00" -> minutes, -1 when empty or unreadable
    function _hm(s) {
        var m = /^(\d{1,2}):(\d\d)$/.exec(String(s || ""))
        return m && Number(m[1]) < 24 && Number(m[2]) < 60 ? Number(m[1]) * 60 + Number(m[2]) : -1
    }
    function _times() {
        var out = []
        for (var m = 0; m < 1440; m += 30) {
            var t = (m < 600 ? "0" : "") + Math.floor(m / 60) + ":" + (m % 60 === 0 ? "00" : "30")
            out.push({ value: t, label: t })
        }
        return out
    }
    function _timeIndex(times, cur, fallback) {
        var m = _hm(cur)
        if (m < 0) m = fallback
        return Math.round(m / 30) % 48
    }
    function _gapIndex(opts, cur) { for (var i = 0; i < opts.length; ++i) if (opts[i].value === cur) return i; return -1 }

    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Behaviour settings")

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture)
            for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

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
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; text: qsTr("Behaviour"); role: "title"; Accessible.role: Accessible.Heading }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading settings") }
            }

            Banner {
                visible: root.error !== "" || root.localError !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Couldn't save that change")
                text: root.localError !== "" ? root.localError : root.error
                dismissible: root.localError !== ""
                onDismissed: root.localError = ""
            }

            // ------------------------------------------------ review pause
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Review pause") }
                ToggleRow {
                    Layout.fillWidth: true
                    name: "reviewMaster"
                    title: qsTr("Hold before the final click")
                    description: qsTr("A few seconds before Nimbus sends, posts or submits. Say \"just send it\" to skip the hold, or \"wait\" to stop it.")
                    value: root.reviewEnabled
                    onToggled: on => root.review({ enabled: on })
                }
                ColumnLayout {
                    objectName: "reviewOptions"
                    Layout.fillWidth: true
                    spacing: 0
                    enabled: root.reviewEnabled
                    opacity: root.reviewEnabled ? 1 : 0.45
                    SettingRow {
                        Layout.fillWidth: true
                        wide: true
                        title: qsTr("Hold for")
                        description: _custom ? qsTr("Custom hold: %1 s (set in the config file)").arg(root.reviewSeconds) : qsTr("How long the pointer waits on the button.")
                        readonly property bool _custom: root._holdCurrent() === ""
                        ChipGroup {
                            objectName: "reviewSeconds"
                            width: parent.width
                            label: qsTr("Hold for")
                            options: root.holdOptions.map(s => ({ id: String(s), label: s === 0 ? qsTr("Off") : qsTr("%1 s").arg(s) }))
                            Binding on current { value: root._holdCurrent() }
                            onChanged: if (current !== "") root.review({ seconds: Number(current) })
                        }
                    }
                    SettingRow {
                        Layout.fillWidth: true
                        wide: true
                        title: qsTr("Pause before")
                        description: qsTr("Which kinds of final step get the hold.")
                        ChipGroup {
                            objectName: "reviewCategories"
                            width: parent.width
                            multi: true
                            label: qsTr("Pause before")
                            options: root.cats.map(c => ({ id: c[0], label: c[1] }))
                            Binding on selected { value: root._catsPicked() }
                            onChanged: {
                                var next = {}
                                for (var i = 0; i < root.cats.length; ++i) next[root.cats[i][0]] = selected.indexOf(root.cats[i][0]) >= 0
                                root.review({ categories: next })
                            }
                        }
                    }
                    ToggleRow {
                        Layout.fillWidth: true
                        name: "reviewHover"
                        title: qsTr("Move the pointer to the button")
                        description: qsTr("Rest the pointer on the button while it counts down.")
                        value: root.reviewHover
                        onToggled: on => root.review({ hover: on })
                    }
                    ToggleRow {
                        Layout.fillWidth: true
                        name: "reviewLearn"
                        title: qsTr("Learn from my choices")
                        description: qsTr("Offer a shorter hold if you often skip it.")
                        value: root.reviewLearn
                        onToggled: on => root.review({ learn: on })
                    }
                    SettingRow {
                        Layout.fillWidth: true
                        divider: false
                        title: qsTr("What it learned about the hold")
                        description: root.forgotten ? qsTr("Forgotten.") : qsTr("Clears the shorter-hold suggestions Nimbus worked out from you.")
                        Button {
                            objectName: "reviewForget"
                            text: qsTr("Forget what it learned")
                            iconName: "delete_history"
                            onClicked: { root.forgetReview(); root.forgotten = true }
                        }
                    }
                }
            }

            // ------------------------------------------------ learning
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Learning") }
                ToggleRow {
                    Layout.fillWidth: true
                    divider: false
                    name: "incognito"
                    title: qsTr("Incognito: stop learning")
                    description: qsTr("Nimbus keeps working but remembers nothing new about you until you turn this off.")
                    value: root.incognito
                    onToggled: on => root.setValue("incognito", on)
                }
            }

            // ------------------------------------------------ how much it says
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("How much Nimbus says") }
                SettingRow {
                    Layout.fillWidth: true
                    wide: true
                    title: qsTr("Feedback")
                    description: qsTr("How much Nimbus narrates while it works. Failures, questions and stops always show.")
                    ChipGroup {
                        objectName: "feedbackLevel"
                        width: parent.width
                        label: qsTr("Feedback")
                        options: [ { id: "quiet", label: qsTr("Quiet") }, { id: "normal", label: qsTr("Normal") }, { id: "detailed", label: qsTr("Detailed") } ]
                        Binding on current { value: root.feedbackLevel }
                        onChanged: root.setValue("feedback", current)
                    }
                }
                ToggleRow {
                    Layout.fillWidth: true
                    divider: false
                    name: "quietMode"
                    title: qsTr("Quiet mode")
                    description: qsTr("Show Nimbus as muted while you work.")
                    value: root.quiet
                    onToggled: on => root.setValue("quiet", on)
                }
            }

            // ------------------------------------------------ control and safety
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Control and safety") }
                ToggleRow {
                    Layout.fillWidth: true
                    name: "stepMode"
                    title: qsTr("Step by step")
                    description: qsTr("Nimbus waits for your go-ahead before each action of a task.")
                    value: root.stepMode
                    onToggled: on => root.setValue("step_mode", on)
                }
                ToggleRow {
                    Layout.fillWidth: true
                    name: "runConfirm"
                    title: qsTr("Confirm before running commands")
                    description: root.runConfirm === "off"
                        ? qsTr("Command checks are switched off in your config file. Turn this on to ask before any command that changes something.")
                        : qsTr("Ask before every shell command that isn't read-only. Off: Nimbus only asks about risky ones, like installs and deletes.")
                    value: root.runConfirm === "always"
                    onToggled: on => root.setValue("run_confirm", on ? "always" : "risky")
                }
                SettingRow {
                    Layout.fillWidth: true
                    divider: false
                    wide: true
                    visible: root.spend !== null
                    title: qsTr("Spending limits")
                    description: qsTr("Nimbus still asks you before every payment, and your yes must come from this computer. These limits stop one order, or one day, from going over (in rupees).")
                    RowLayout {
                        spacing: Theme.sp.lg
                        TextField {
                            id: perOrder
                            objectName: "spendPerOrder"
                            Layout.preferredWidth: 180
                            label: qsTr("Per order")
                            inputField.inputMethodHints: Qt.ImhDigitsOnly
                            inputField.validator: IntValidator { bottom: 0; top: 10000000 }
                        }
                        TextField {
                            id: perDay
                            objectName: "spendPerDay"
                            Layout.preferredWidth: 180
                            label: qsTr("Per day")
                            inputField.inputMethodHints: Qt.ImhDigitsOnly
                            inputField.validator: IntValidator { bottom: 0; top: 10000000 }
                        }
                        Button {
                            objectName: "spendSave"
                            Layout.alignment: Qt.AlignBottom
                            text: qsTr("Save limits")
                            variant: "primary"
                            onClicked: {
                                var a = parseInt(perOrder.text), b = parseInt(perDay.text)
                                if (isNaN(a) || isNaN(b)) { root.localError = qsTr("Enter a whole amount for both limits."); return }
                                if (b < a) { root.localError = qsTr("The daily limit can't be lower than the per-order limit."); return }
                                root.localError = ""
                                root.saveSpend(a, b)
                            }
                        }
                    }
                }
            }

            // ------------------------------------------------ updates and games
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Updates and games") }
                ToggleRow {
                    Layout.fillWidth: true
                    name: "autoUpdate"
                    title: qsTr("Install updates automatically")
                    description: qsTr("On: a new version is installed when you are idle. Off: Nimbus only tells you one is available and keeps this build until you press Update now.")
                    value: root.autoUpdate
                    onToggled: on => root.setValue("auto_update", on)
                }
                ToggleRow {
                    Layout.fillWidth: true
                    name: "gameMode"
                    title: qsTr("Game mode")
                    description: qsTr("Mute notifications and pause background work while you play. Turn it off to put everything back.")
                    value: root.gameOn
                    onToggled: on => root.setValue("game_mode", on)
                }
                ToggleRow {
                    Layout.fillWidth: true
                    divider: false
                    name: "gameAuto"
                    title: qsTr("Switch game mode on by itself")
                    description: qsTr("Notice when a game or a recorder starts, and switch back when it ends.")
                    value: root.gameAuto
                    onToggled: on => root.setValue("game_auto", on)
                }
            }

            // ------------------------------------------------ breaks
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Break and water reminders") }
                ToggleRow {
                    Layout.fillWidth: true
                    name: "breaksAll"
                    title: qsTr("Remind me to take breaks")
                    description: qsTr("Only counts the time you are actually working. Calls, full-screen windows and Do Not Disturb pause it.")
                    value: root.breaks.enabled !== false
                    onToggled: on => root.setValue("breaks_all", on)
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    enabled: root.breaks.enabled !== false
                    opacity: enabled ? 1 : 0.45
                    Repeater {
                        model: [
                            { kind: "eye", title: qsTr("Eye breaks"), help: qsTr("Look at something far away for 20 seconds."), presets: [10, 15, 20, 30, 45, 60] },
                            { kind: "stretch", title: qsTr("Stretch and posture"), help: qsTr("Stand up and roll your shoulders."), presets: [20, 30, 45, 60, 90, 120] },
                            { kind: "water", title: qsTr("Water"), help: qsTr("A glass of water now and then."), presets: [30, 45, 60, 90, 120] }
                        ]
                        delegate: SettingRow {
                            id: br
                            required property var modelData
                            readonly property var opts: root._gaps(modelData.presets, Number(root.breaks[modelData.kind + "_min"]))
                            Layout.fillWidth: true
                            wide: true
                            title: modelData.title
                            description: modelData.help
                            RowLayout {
                                spacing: Theme.sp.xl
                                Toggle {
                                    objectName: "breaks_" + br.modelData.kind
                                    implicitWidth: 40
                                    Binding on checked { value: root.breaks[br.modelData.kind] !== false }
                                    Accessible.name: br.modelData.title
                                    onToggled: root.setValue("breaks_" + br.modelData.kind, checked)
                                }
                                Select {
                                    objectName: "gap_" + br.modelData.kind
                                    implicitWidth: 180
                                    label: qsTr("%1: how often").arg(br.modelData.title)
                                    model: br.opts
                                    Binding on currentIndex { value: root._gapIndex(br.opts, Number(root.breaks[br.modelData.kind + "_min"])) }
                                    onActivated: function (i) { root.setValue(br.modelData.kind + "_min", br.opts[i].value) }
                                }
                            }
                        }
                    }
                    SettingRow {
                        id: goalRow
                        Layout.fillWidth: true
                        wide: true
                        title: qsTr("Daily water goal")
                        description: qsTr("Reminders stop for the day once you have logged this much.")
                        readonly property var opts: root._goals(Number(root.breaks.goal_ml), Number(root.breaks.glass_ml))
                        Select {
                            objectName: "waterGoal"
                            implicitWidth: 220
                            label: qsTr("Daily water goal")
                            model: goalRow.opts
                            Binding on currentIndex { value: root._gapIndex(goalRow.opts, Number(root.breaks.goal_ml)) }
                            onActivated: function (i) { root.setValue("water_goal", goalRow.opts[i].value) }
                        }
                    }
                    SettingRow {
                        id: quietRow
                        Layout.fillWidth: true
                        wide: true
                        title: qsTr("Quiet hours")
                        description: qsTr("No break or water reminders between these times. They can run past midnight.")
                        readonly property bool on: root._hm(root.breaks.quiet_start) >= 0 && root._hm(root.breaks.quiet_end) >= 0
                        readonly property var times: root._times()
                        RowLayout {
                            spacing: Theme.sp.md
                            Toggle {
                                objectName: "quietHours"
                                implicitWidth: 40
                                Binding on checked { value: quietRow.on }
                                Accessible.name: qsTr("Quiet hours")
                                onToggled: root.setValue("quiet_hours", checked ? { start: quietRow.on ? root.breaks.quiet_start : "22:00",
                                                                                    end: quietRow.on ? root.breaks.quiet_end : "08:00" } : null)
                            }
                            Select {
                                objectName: "quietStart"
                                implicitWidth: 100
                                label: qsTr("Quiet hours start")
                                enabled: quietRow.on
                                model: quietRow.times
                                Binding on currentIndex { value: root._timeIndex(quietRow.times, root.breaks.quiet_start, 22 * 60) }
                                onActivated: function (i) { root.setValue("quiet_hours", { start: quietRow.times[i].value, end: root.breaks.quiet_end }) }
                            }
                            Label { text: qsTr("to"); dim: true }
                            Select {
                                objectName: "quietEnd"
                                implicitWidth: 100
                                label: qsTr("Quiet hours end")
                                enabled: quietRow.on
                                model: quietRow.times
                                Binding on currentIndex { value: root._timeIndex(quietRow.times, root.breaks.quiet_end, 8 * 60) }
                                onActivated: function (i) { root.setValue("quiet_hours", { start: root.breaks.quiet_start, end: quietRow.times[i].value }) }
                            }
                        }
                    }
                    ToggleRow {
                        Layout.fillWidth: true
                        divider: false
                        name: "breaksNotify"
                        title: qsTr("Also show a desktop notification")
                        description: qsTr("Not just a card in the bar.")
                        value: root.breaks.notify !== false
                        onToggled: on => root.setValue("breaks_notify", on)
                    }
                }
            }

            // ------------------------------------------------ offline
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("No internet") }
                SettingRow {
                    Layout.fillWidth: true
                    divider: false
                    wide: true
                    title: qsTr("Offline fallback")
                    description: root.offlineNow ? qsTr("Working on this PC only right now.")
                        : qsTr("Automatic switches to a model on this PC when the internet goes, and queues what needs the internet.")
                    ChipGroup {
                        objectName: "offlineMode"
                        width: parent.width
                        label: qsTr("Offline fallback")
                        options: [ { id: "auto", label: qsTr("Automatic") }, { id: "on", label: qsTr("Always offline") }, { id: "off", label: qsTr("Never") } ]
                        Binding on current { value: root.offlineMode }
                        onChanged: root.setValue("offline_mode", current)
                    }
                }
            }
        }
    }

    // keep the limit boxes in step with the daemon unless the user is typing in one
    function _syncSpend() {
        if (!spend) return
        if (!perOrder.inputField.activeFocus) perOrder.text = String(Math.round(spend.per_order))
        if (!perDay.inputField.activeFocus) perDay.text = String(Math.round(spend.per_day))
    }
    onSpendChanged: _syncSpend()
}
