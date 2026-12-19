// Offline status chip: shown while there is no internet (Nimbus then works on this PC with a local model, local
// speech recognition and a local voice) and while requests are waiting for the net. Click it to list what waits.
import QtQuick

NimbusButton {
    id: badge
    readonly property bool away: ui.offline
    symbol: away ? "cloud_off" : "schedule"
    fallback: away ? "⌁" : "◷"
    text: away ? (ui.offlineQueued > 0 ? "Offline · " + ui.offlineQueued : "Offline") : ui.offlineQueued + " waiting"
    accent: away ? "#ffca89" : ui.cyan
    selected: true
    visible: away || ui.offlineQueued > 0
    hint: ui.offlineHint !== "" ? ui.offlineHint + ". Click to see what is waiting." : "Click to see what is waiting"
    onClicked: ui.send("what's queued")
}
