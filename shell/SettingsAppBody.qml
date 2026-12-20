// The pure-QML body of the Nimbus settings window: sidebar, pages and the wiring that maps the daemon's data
// (models, keys, dock ...) onto them. No Quickshell imports, so both hosts share it: shell/SettingsApp.qml
// (FloatingWindow on Linux) and the Windows bar host. The host owns the OS window and the native file picker.
import QtQuick
import "ui"
import "settings_wiring/audio.js" as WAudio
import "settings_wiring/integrations.js" as WIntegrations
import "settings_wiring/learned.js" as WLearned
import "settings_wiring/widgets.js" as WWidgets
import "settings_wiring/profiles.js" as WProfiles
import "settings_wiring/history.js" as WHistory
import "settings_wiring/usage.js" as WUsage
import "settings_wiring2/wallet.js" as WWallet
import "settings_wiring2/phone.js" as WPhone
import "settings_wiring2/behaviour.js" as WBehaviour
import "settings_wiring2/models_extra.js" as WModelsExtra
import "settings_wiring2/meetings.js" as WMeetings
import "settings_wiring2/setup.js" as WSetup
import "settings_wiring2/discover.js" as WDiscover
import "settings_wiring2/accounts.js" as WAccounts
import "settings_wiring2/routines.js" as WRoutines
import "settings_wiring3/parts.js" as WParts

Item {
    id: win
    required property var ui            // the host root (shell.qml or windows/bar.qml)
    property string section: "general"
    property bool showClose: true
    property string appVersion: ""
    signal closeRequested()
    signal chooseAvatarRequested()      // the host opens its native file dialog, then sends {cmd:"appearance", op:"avatar", path}

    property bool hotkeysAsked: false   // the Hotkeys page asked the daemon for its list and has not given up waiting
    Timer { id: hotkeysWait; interval: 6000; onTriggered: win.hotkeysAsked = false }

    function hasSection(id) { for (const s of sections) if (s.id === id) return true; return false }
    function open(id) { if (id && hasSection(id)) section = id }      // an id this build has no page for is ignored
    function openSection(id, key) { win.open(id); if (view) view.openSection(id, key || "") }

    // Providers for the Models page: one per key provider, plus Claude and found servers, with their models.
    readonly property var providers: {
        const out = [], idx = {}
        function ensure(id, name, keyState) {
            if (!(id in idx)) { idx[id] = out.length; out.push({ id: id, name: name, detected: id === "claude", keyState: keyState, models: [] }) }
            return out[idx[id]]
        }
        for (const k of (ui.keys || [])) ensure(k.id, k.name, k.has ? "saved" : "missing")
        for (const m of (ui.models || [])) {
            const id = String(m[0]), key = id.match(/^key:([^#]+)#/), srv = id.startsWith("srv:")
            const p = key ? ensure(key[1], key[1], "saved") : srv ? ensure("servers", "Servers", "none") : ensure("claude", "Claude", "none")
            p.models.push({ id: id, caps: [] })
        }
        return out
    }

    // The orb sizes the old Look popup allowed: 80 to 160 in steps of 8, 112 when unset.
    function snapOrb(v) {
        const n = (v === null || v === undefined || v === "") ? NaN : Number(v)
        return isFinite(n) ? Math.max(80, Math.min(160, Math.round(n / 8) * 8)) : 112
    }
    // The daemon's "Test my setup" result as the System page's rows.
    readonly property var healthChecks: ((ui.diagnose && ui.diagnose.checks) || []).map(c => ({
        id: c.id || c.title, ok: c.status === "ok", msg: (c.title || "") + (c.detail ? ": " + c.detail : ""),
        fix: c.fix ? (c.fix.label || "Fix") : "" }))
    // The System page's "Browser and app bridge" row: connected, or not (with the reason when the daemon gave one).
    readonly property var bridgeInfo: ui.bridgeUp === true ? { state: "connected", detail: qsTr("The browser extension is connected.") }
        : { state: "down", detail: ui.bridgeError ? String(ui.bridgeError) : qsTr("No browser extension is connected. Add or pair it from Integrations.") }
    VoiceBridge { id: voiceBridge; ui: win.ui }

    // Page wiring: called once per page right after it loads.
    function attach(id, p) {
        if (id === "camera") {   // the daemon answers every op with camera_settings, which the host keeps in ui.cameraSettings
            p.st = Qt.binding(() => ui.cameraSettings || ({}))
            p.camera.connect(function (m) { ui.toClient(Object.assign({ cmd: "camera" }, m)) })
            ui.toClient({ cmd: "camera", op: "state" })
        } else if (id === "general") {
            p.dock = Qt.binding(() => ui.dockPos)
            p.alwaysOn = Qt.binding(() => ui.alwaysOn)
            p.error = Qt.binding(() => ui.errorText)
            p.launchAtLogin = Qt.binding(() => ui.launchAtLogin === true)   // the real autostart state, read by the host
            if (typeof ui.refreshLaunchAtLogin === "function") ui.refreshLaunchAtLogin()
            p.setValue.connect(function (key, value) {
                if (key === "alwaysOn") ui.setAlwaysOn(value === true)
                else if (key === "launchAtLogin") { if (typeof ui.setLaunchAtLogin === "function") ui.setLaunchAtLogin(value === true) }
                else if (key === "dock") { ui.dockPos = value; ui.saveSettings() }
            })
            p.quit.connect(function () { ui.toClient({ cmd: "quit" }) })
            p.dismissError.connect(function () { ui.errorText = "" })
        } else if (id === "models") {
            p.providers = Qt.binding(() => win.providers)
            p.defaultModel = Qt.binding(() => ui.model)
            p.connected = Qt.binding(() => ui.bridgeUp || ui.models.length > 0)
            p.result = Qt.binding(() => ui.keyMsg !== "" ? { action: "add", provider: "", ok: !/^(Could|Not|Invalid|No )/.test(ui.keyMsg) && ui.keyMsg.indexOf("rror") < 0, message: ui.keyMsg }
                                       : ui.connectMsg !== "" ? { action: "add", provider: "", ok: ui.connectMsg.startsWith("Added"), message: ui.connectMsg } : null)
            p.apikey.connect(function (pid, secret) { ui.keyMsg = ""; ui.toClient({ cmd: "apikey", provider: pid, key: secret }) })
            p.apikey_remove.connect(function (pid) { ui.keyMsg = ""; ui.toClient({ cmd: "apikey_remove", provider: pid }) })
            p.model.connect(function (mid) { ui.chooseModel(mid) })
            p.provider_add.connect(function (spec) { ui.connectMsg = ""; ui.toClient({ cmd: "connect", text: String(spec && (spec.url || spec.text) || spec || "") }) })
            WModelsExtra.attach(ui, p, Qt)
        } else if (id === "hotkeys") {
            p.actions = Qt.binding(() => ui.hotkeys.actions || [])
            p.supported = Qt.binding(() => ui.hotkeys.supported === true)
            p.error = Qt.binding(() => ui.hotkeys.error || "")
            p.canForce = Qt.binding(() => ui.hotkeys.canForce === true)
            p.note = Qt.binding(() => ui.hotkeys.note || "")
            p.backend = Qt.binding(() => ui.hotkeys.backend || "hyprland")
            // Nothing else asks the daemon for the list on the Windows host (AssistantPanel does it on Linux), so the page
            // sat on its empty default ("This desktop cannot bind global keys") until a restart. Ask now, and spin meanwhile.
            win.hotkeysAsked = true
            hotkeysWait.restart()
            p.loading = Qt.binding(() => win.hotkeysAsked && (ui.hotkeys.actions || []).length === 0 && !ui.hotkeys.error)
            ui.toClient({ cmd: "hotkeys" })
            p.ptt = Qt.binding(() => ui.ptt)
            p.setHotkey.connect(function (hid, combo, force) { ui.toClient({ cmd: "hotkeys_set", action: hid, chord: combo, force: force === true }) })
            p.hotkeysRecord.connect(function (on) { ui.toClient({ cmd: "hotkeys_record", on: on }) })
            p.canSwap = Qt.binding(() => ui.hotkeys.canSwap === true)
            p.swapWithLabel = Qt.binding(() => ui.hotkeys.swapWithLabel || "")
            p.swapChord = Qt.binding(() => ui.hotkeys.swapChord || "")
            p.swapHotkey.connect(function (hid, combo) { ui.toClient({ cmd: "hotkeys_set", action: hid, chord: combo, force: false, swap: true }) })
            p.resetHotkey.connect(function (hid) {
                for (const a of (ui.hotkeys.actions || [])) if (a.id === hid) { ui.toClient({ cmd: "hotkeys_set", action: hid, chord: a["default"] || "", force: false }); return }
            })
            p.setPtt.connect(function (mode) { ui.setPtt({ mode: mode }) })
            p.setPttEnabled.connect(function (on) { ui.setPtt({ enabled: on }) })
            p.setPttKey.connect(function (chord) { ui.setPtt({ key: chord }) })
            p.copyText.connect(function (text) { ui.copyText(text) })
            p.copied.connect(function (text) { ui.copyText(text) })
        } else if (id === "voice") {
            voiceBridge.attach(p)
        } else if (id === "privacy") {
            p.askBefore = Qt.binding(() => ui.askBefore)
            p.privacy.connect(function (patch) { if (patch.askBefore) { ui.askBefore = patch.askBefore; ui.saveSettings() } })
        } else if (id === "system") {
            p.checks = Qt.binding(() => win.healthChecks)
            p.loading = Qt.binding(() => !!ui.diagnose && ui.diagnose.running === true)
            p.summary = Qt.binding(() => ui.diagnose && ui.diagnose.summary ? (ui.diagnose.summary.head || "") : "")
            p.diagnose.connect(function () { ui.diagnose = { running: true, checks: [], summary: { head: "Checking…" } }; ui.toClient({ cmd: "diagnose" }) })
            p.setupFix.connect(function (cid) {
                for (const c of ((ui.diagnose && ui.diagnose.checks) || [])) {
                    if ((c.id || c.title) !== cid || !c.fix) continue
                    const f = c.fix
                    if (f.do === "signin") ui.toClient({ cmd: "signin" })
                    else if (f.do === "settings") win.section = "models"
                    else if (f.do === "extension") ui.send("install your browser extension")
                    else if (f.do === "rescan") ui.toClient({ cmd: "rescan" })
                    return
                }
            })
            p.debugReport.connect(function () { ui.toClient({ cmd: "debug" }) })
            // Connections and Updates rows: the daemon's bridge events (ui.bridgeUp / bridgeError) and update_status (updater.py)
            p.bridge = Qt.binding(() => win.bridgeInfo)
            p.update = Qt.binding(() => ui.updateStatus || ({}))
            p.updateBusy = Qt.binding(() => (ui.updateStatus && ui.updateStatus.busy) || "")
            p.updateError = Qt.binding(() => (ui.updateStatus && ui.updateStatus.error) || "")
            p.updateOp.connect(function (op) { ui.toClient({ cmd: "update", op: op }) })
            ui.toClient({ cmd: "update", op: "status" })
            WParts.attach(ui, p, Qt)
        } else if (id === "appearance") {
            const st = () => (ui.appearance && ui.appearance.settings) || ({})
            p.heroOrb = Qt.binding(() => ui.heroOrb !== false)
            p.alwaysShowBar = Qt.binding(() => ui.alwaysShowBar === true)
            p.orbSize = Qt.binding(() => win.snapOrb(ui.orbSize))
            p.orbAdaptiveShade = Qt.binding(() => ui.orbAdaptiveShade !== false)
            p.barSize = Qt.binding(() => st().size || "medium")
            p.barCompact = Qt.binding(() => st().compact === true)
            p.barPosition = Qt.binding(() => st().position || "custom")
            p.canTop = Qt.binding(() => ui.canTop === true)
            p.name = Qt.binding(() => st().name || "Nimbus")
            p.persona = Qt.binding(() => st().persona || "")
            p.look.connect(function (key, value) {
                if (key === "orbSize") { ui.orbSize = win.snapOrb(value); ui.saveSettings() }
                else if (key === "heroOrb" || key === "alwaysShowBar" || key === "orbAdaptiveShade") { ui[key] = value; ui.saveSettings() }
                else { const d = {}; d[key] = value; ui.appearanceSend("set", d) }
            })
            p.appearance.connect(function (patch) {
                const d = {}
                if (patch.name !== undefined) d.name = patch.name
                if (patch.persona !== undefined) d.persona = patch.persona
                if (patch.scheme === "dark" || patch.scheme === "light" || patch.scheme === "auto") d.mode = patch.scheme
                if (patch.accentSource === "swatch" && patch.accent) d.accent = patch.accent
                if (patch.avatar === "") ui.toClient({ cmd: "appearance", op: "avatar", path: "" })
                if (Object.keys(d).length) ui.appearanceSend("set", d)
            })
            p.chooseAvatar.connect(function () { win.chooseAvatarRequested() })
        } else if (id === "audio") { WAudio.attach(ui, p, Qt)
        } else if (id === "integrations") { WIntegrations.attach(ui, p, Qt)
        } else if (id === "learned") { WLearned.attach(ui, p, Qt)
        } else if (id === "widgets") { WWidgets.attach(ui, p, Qt)
        } else if (id === "profiles") { WProfiles.attach(ui, p, Qt)
        } else if (id === "history") { WHistory.attach(ui, p, Qt, win.open)
        } else if (id === "usage") { WUsage.attach(ui, p, Qt)
        } else if (id === "wallet") { WWallet.attach(ui, p, Qt)
        } else if (id === "phone") { WPhone.attach(ui, p, Qt)
        } else if (id === "behaviour") { WBehaviour.attach(ui, p, Qt)
        } else if (id === "meetings") { WMeetings.attach(ui, p, Qt)
        } else if (id === "setup") { WSetup.attach(ui, p, Qt)
        } else if (id === "discover") { WDiscover.attach(ui, p, Qt)
        } else if (id === "accounts") { WAccounts.attach(ui, p, Qt)
        } else if (id === "routines") { WRoutines.attach(ui, p, Qt)
        }
        // other pages keep their own defaults until the daemon sends their data (see shell/ui/README.md)
    }

    readonly property var sections: [
        {id: "general", label: qsTr("General"), icon: "tune", source: "GeneralPage.qml"},
        {id: "models", label: qsTr("Models and keys"), icon: "key", source: "ModelsPage.qml"},
        {id: "voice", label: qsTr("Voice"), icon: "volume_up", source: "VoicePage.qml"},
        {id: "audio", label: qsTr("Audio"), icon: "mic", source: "AudioPage.qml"},
        {id: "hotkeys", label: qsTr("Hotkeys"), icon: "keyboard", source: "HotkeysPage.qml"},
        {id: "behaviour", label: qsTr("Behaviour"), icon: "tune", source: "BehaviourPage.qml"},
        {id: "integrations", label: qsTr("Integrations"), icon: "extension", source: "IntegrationsPage.qml"},
        {id: "accounts", label: qsTr("Accounts"), icon: "manage_accounts", source: "AccountsPage.qml"},
        {id: "phone", label: qsTr("Phone"), icon: "smartphone", source: "PhonePage.qml"},
        {id: "wallet", label: qsTr("Wallet"), icon: "account_balance_wallet", source: "WalletPage.qml"},
        {id: "meetings", label: qsTr("Meetings"), icon: "event_note", source: "MeetingsPage.qml"},
        {id: "routines", label: qsTr("Routines"), icon: "playlist_play", source: "RoutinesPage.qml"},
        {id: "learned", label: qsTr("Learned"), icon: "psychology", source: "LearnedPage.qml"},
        {id: "widgets", label: qsTr("Widgets"), icon: "widgets", source: "WidgetsPage.qml"},
        {id: "profiles", label: qsTr("Profiles"), icon: "person", source: "ProfilesPage.qml"},
        {id: "appearance", label: qsTr("Appearance"), icon: "palette", source: "AppearancePage.qml"},
        {id: "privacy", label: qsTr("Privacy"), icon: "shield", source: "PrivacyPage.qml"},
        {id: "camera", label: qsTr("Camera"), icon: "videocam", source: "CameraPage.qml"},
        {id: "history", label: qsTr("History"), icon: "history", source: "HistoryPage.qml"},
        {id: "usage", label: qsTr("Usage"), icon: "monitoring", source: "UsagePage.qml"},
        {id: "discover", label: qsTr("Discover"), icon: "explore", source: "DiscoverPage.qml"},
        {id: "setup", label: qsTr("Setup"), icon: "checklist", source: "SetupPage.qml"},
        {id: "system", label: qsTr("System"), icon: "memory", source: "SystemHealthPage.qml"}
    ]

    SettingsWindow {
        id: view
        sections: win.sections
        anchors.fill: parent
        current: win.section
        attach: win.attach
        showClose: win.showClose
        appVersion: win.appVersion
        onNavigate: id => win.section = id
        onClose: win.closeRequested()
    }
}
