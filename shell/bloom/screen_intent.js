.pragma library
// screen_intent: what the buttons of the Screen and System beats (screen_beats.js) do on the host side. The stage emits
// intent("screen", { op, ... }); the hosts hand it here with their root `ui`. Ops the stage keeps to itself (the microphone test,
// closing the microphone card, dismissing the wallet pill: ScreenState.act) are ignored here. Every branch calls a command or function
// that the old card behind the same button already called.
function run(ui, d) {
    d = d || {}
    switch (d.op) {
    case "reconnect": ui.toClient({ cmd: "net_recheck" }); break                  // probe the net again now (nimbusd: net_recheck)
    case "network_settings": ui.toClient({ cmd: "open_network_settings" }); break // the system's own network page (nimbusd -> offline.open_network_settings)
    case "handoff": if (ui.walletHost) ui.walletHost.answerHandoff(d.what); break  // UPI wait: "continue" (I have finished) | "cancel"
    case "camera": ui.toClient({ cmd: "camera", op: d.what }); break               // Away: presence_stop | presence_resume
    case "cvv": {       // the card code typed in the pill's secret field: straight to shop.cvv, then the step waits for Continue
        const w = ui.walletHost
        if (w && w.submit("cvv", String(d.task || ""), String(d.value || "")) && w.handoff)
            w.handoff = Object.assign({}, w.handoff, { secure_input: false, message: "Your CVV was sent to the page. Check it, then press Continue." })
        break
    }
    case "wallet_unlock": if (ui.walletHost) ui.walletHost.submit("master", "", String(d.value || "")); break
    case "audio_default": ui.cardAction("audio_default", { id: d.id }); break      // Sound output: the audio card's own button
    case "apps_close": if (ui.repo) ui.repo.showApps = false; break
    }
}
