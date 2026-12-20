// The Nimbus settings app: one real window (Super+, or `qs ipc call nimbus settingsApp`), built from shell/ui.
// It maps the daemon's data (models, keys, dock ...) onto the pages and sends their changes back through the
// bar's own functions, so the old in-bar settings and this window always agree.
import Quickshell
import Quickshell.Io
import QtQuick
import "ui"

FloatingWindow {
    id: win
    required property var ui            // the ShellRoot (shell.qml)
    property string section: "general"

    title: "Nimbus settings"
    visible: false
    implicitWidth: 960
    implicitHeight: 700
    minimumSize: Qt.size(640, 480)
    color: Theme.bg

    function open(id) { if (id) section = id; visible = true }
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
    Process {
        id: avatarPicker
        stdout: SplitParser { onRead: data => { const f = String(data).trim(); if (f !== "") win.ui.toClient({ cmd: "appearance", op: "avatar", path: f }) } }
    }

    // Page wiring: called once per page right after it loads.
    function attach(id, p) {
        if (id === "general") {
            p.dock = Qt.binding(() => ui.dockPos)
            p.alwaysOn = Qt.binding(() => ui.alwaysOn)
            p.error = Qt.binding(() => ui.errorText)
            p.setValue.connect(function (key, value) {
                if (key === "alwaysOn") ui.setAlwaysOn(value === true)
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
        } else if (id === "hotkeys") {
            p.actions = Qt.binding(() => ui.hotkeys.actions || [])
            p.supported = Qt.binding(() => ui.hotkeys.supported === true)
            p.error = Qt.binding(() => ui.hotkeys.error || "")
            p.canForce = Qt.binding(() => ui.hotkeys.canForce === true)
            p.note = Qt.binding(() => ui.hotkeys.note || "")
            p.backend = Qt.binding(() => ui.hotkeys.backend || "hyprland")
            p.ptt = Qt.binding(() => ui.ptt)
            p.setHotkey.connect(function (hid, combo, force) { ui.toClient({ cmd: "hotkeys_set", action: hid, chord: combo, force: force === true }) })
            p.resetHotkey.connect(function (hid) {
                for (const a of (ui.hotkeys.actions || [])) if (a.id === hid) { ui.toClient({ cmd: "hotkeys_set", action: hid, chord: a["default"] || "", force: false }); return }
            })
            p.setPtt.connect(function (mode) { ui.setPtt({ mode: mode }) })
            p.setPttEnabled.connect(function (on) { ui.setPtt({ enabled: on }) })
            p.setPttKey.connect(function (chord) { ui.setPtt({ key: chord }) })
            p.copyText.connect(function (text) { ui.copyText(text) })
            p.copied.connect(function (text) { ui.copyText(text) })
        } else if (id === "voice") {   // voice output: tts.py in the daemon (tts / tts_set / tts_preview / tts_read / tts_stop)
            const v = () => ui.tts || ({})
            p.engine = Qt.binding(() => v().engine || "auto")
            p.voice = Qt.binding(() => v().voice || "")
            p.rate = Qt.binding(() => v().rate || 1.0)
            p.replies = Qt.binding(() => v().replies === true)
            p.active = Qt.binding(() => v().active || "")
            p.engines = Qt.binding(() => v().engines || [])
            p.voices = Qt.binding(() => v().voices || [])
            p.voicesDir = Qt.binding(() => v().voices_dir || "")
            p.hint = Qt.binding(() => v().hint || "")
            p.message = Qt.binding(() => ui.ttsMsg)
            p.loading = Qt.binding(() => !ui.tts || v().engines === undefined)
            p.readAloud = Qt.binding(() => ui.readAnswers)
            p.ttsSet.connect(function (c) {
                if (c.readAloud !== undefined) { if (c.readAloud !== ui.readAnswers) ui.a11y("autoread_toggle"); return }
                ui.ttsMsg = ""
                ui.toClient(Object.assign({ cmd: "tts_set" }, c))
            })
            p.ttsPreview.connect(function () { ui.ttsMsg = ""; ui.toClient({ cmd: "tts_preview" }) })
            p.ttsRead.connect(function () { ui.toClient({ cmd: "tts_read" }) })
            p.ttsStop.connect(function () { ui.toClient({ cmd: "tts_stop" }) })
            ui.toClient({ cmd: "tts" })   // engines and voices are listed when the page opens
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
                    else if (f.do === "settings") win.open("models")
                    else if (f.do === "extension") ui.send("install your browser extension")
                    else if (f.do === "rescan") ui.toClient({ cmd: "rescan" })
                    return
                }
            })
            p.debugReport.connect(function () { ui.toClient({ cmd: "debug" }) })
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
            p.chooseAvatar.connect(function () { avatarPicker.exec(["sh", "-c",
                "zenity --file-selection --title='Choose a picture' --file-filter='Images | *.png *.jpg *.jpeg *.webp' 2>/dev/null || kdialog --getopenfilename \"$HOME\" 'Images (*.png *.jpg *.jpeg *.webp)' 2>/dev/null"]) })
        }
        // other pages keep their own defaults until the daemon sends their data (see shell/ui/README.md)
    }

    readonly property var sections: [
        {id: "general", label: qsTr("General"), icon: "tune", source: "GeneralPage.qml"},
        {id: "models", label: qsTr("Models and keys"), icon: "key", source: "ModelsPage.qml"},
        {id: "voice", label: qsTr("Voice"), icon: "volume_up", source: "VoicePage.qml"},
        {id: "audio", label: qsTr("Audio"), icon: "mic", source: "AudioPage.qml"},
        {id: "hotkeys", label: qsTr("Hotkeys"), icon: "keyboard", source: "HotkeysPage.qml"},
        {id: "integrations", label: qsTr("Integrations"), icon: "extension", source: "IntegrationsPage.qml"},
        {id: "learned", label: qsTr("Learned"), icon: "psychology", source: "LearnedPage.qml"},
        {id: "widgets", label: qsTr("Widgets"), icon: "widgets", source: "WidgetsPage.qml"},
        {id: "profiles", label: qsTr("Profiles"), icon: "person", source: "ProfilesPage.qml"},
        {id: "appearance", label: qsTr("Appearance"), icon: "palette", source: "AppearancePage.qml"},
        {id: "privacy", label: qsTr("Privacy"), icon: "shield", source: "PrivacyPage.qml"},
        {id: "history", label: qsTr("History"), icon: "history", source: "HistoryPage.qml"},
        {id: "usage", label: qsTr("Usage"), icon: "monitoring", source: "UsagePage.qml"},
        {id: "system", label: qsTr("System"), icon: "memory", source: "SystemHealthPage.qml"}
    ]

    SettingsWindow {
        id: view
        sections: win.sections
        anchors.fill: parent
        current: win.section
        attach: win.attach
        showClose: true
        appVersion: ""
        onNavigate: id => win.section = id
        onClose: win.visible = false
    }
}
