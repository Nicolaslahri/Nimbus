// D0State: the state behind design0_beats.js (the Asleep, Waking, Looking, A choice, A repeating task, A standing goal, Install plan,
// Bank check, Paying and Done pills). It listens to the host's `daemonEvent(ev, data)` signal and to ui.loopList / ui.walletHost,
// keeps one plain object (`s`, the beats read it as ctx.d0), drops what ran out, and answers the pills' buttons (act).
// Non-visual. The stage owns one and adds it to the beat's context.
import QtQuick
import "design0_beats.js" as D0

QtObject {
    id: d0
    required property var ui
    property var beat: null                 // the stage's current beat: Esc on the password pill leaves it
    property var s: D0.fresh()
    property bool asleep: false             // the idle eyes have been left alone long enough to doze (the stage's timer sets it)
    readonly property var ctx: Object.assign({}, s, { asleep: asleep })
    signal intent(string kind, var data)    // an answer for the host: the stage passes it on as its own intent

    function now() { return Date.now() }
    function apply(n) { if (n && n !== s) s = n }
    function act(d) { apply(D0.run(ui, d, s, now())) }
    // a click on the pill, or Esc: true when it was taken here
    function dismiss() {
        if (beat && beat.id === "password" && beat.secretId !== undefined) { intent("secret", { id: beat.secretId, cancel: true }); return true }
        if (beat && beat.walletResult === true && ui.walletHost) { ui.walletHost.answerHandoff("dismiss"); return true }    // a finished order: Done
        const n = D0.dismiss(s, beat ? beat.id : "")
        if (!n) return false
        s = n
        return true
    }

    readonly property Connections hostEvents: Connections {
        target: d0.ui
        ignoreUnknownSignals: true
        function onDaemonEvent(ev, data) { d0.apply(D0.onEvent(d0.s, ev, data, d0.now())) }
        function onLoopListChanged() { d0.apply(D0.setLoops(d0.s, d0.ui.loopList, d0.now())) }
    }
    readonly property Connections wallet: Connections {
        target: d0.ui ? d0.ui.walletHost : null
        ignoreUnknownSignals: true
        function onConfirmChanged() { if (d0.ui.walletHost.confirm) d0.s = D0.markPay(d0.s, d0.now()) }
    }
    readonly property Timer sweep: Timer {
        interval: 250; repeat: true; running: D0.pending(d0.s)
        onTriggered: d0.apply(D0.expire(d0.s, d0.now()))
    }
}
