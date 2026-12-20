// BloomState: ui.* + daemon events -> one beat (BloomBeats.js has the rules). Read-only over `ui`; draws nothing.
// The beat only changes when its content does (compared as JSON), so a pill's rows and buttons are not rebuilt by unrelated
// property churn. Time-dependent text (countdowns, timers) is NOT in the beat: the stage reads the clock for those.
import QtQuick
import "BloomBeats.js" as BB

QtObject {
    id: st
    required property var ui
    property var ctx: ({})                  // local UI state from the stage: typing, panel, eyes, notice
    property real now: Date.now()           // the stage moves this while something is counting down
    property int rev: 0                     // bumped when the steps list changes in place
    property var beat: BB.compute(null, ({}))
    readonly property var next: { st.rev; return BB.compute(st.ui, Object.assign({}, st.ctx, { now: st.now })) }
    property string _key: ""
    onNextChanged: {
        const k = JSON.stringify(next)
        if (k === _key) return
        _key = k
        beat = next
    }
    readonly property Connections stepWatch: Connections {
        target: st.ui ? st.ui.stepsModel : null
        ignoreUnknownSignals: true
        function onCountChanged() { st.rev++ }
        function onDataChanged() { st.rev++ }
    }
}
