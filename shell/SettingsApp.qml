// The Nimbus settings app: one real window (Super+, or `qs ipc call nimbus settingsApp`), built from shell/ui.
// It maps the daemon's data (models, keys, mode, dock ...) onto the pages and sends their changes back through the
// bar's own functions, so the old in-bar settings and this window always agree.
import Quickshell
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

    // Page wiring: called once per page right after it loads.
    function attach(id, p) {
        if (id === "general") {
            p.mode = Qt.binding(() => ui.mode === "dry-run" ? "dry" : "drive")
            p.dock = Qt.binding(() => ui.dockPos)
            p.alwaysOn = Qt.binding(() => ui.alwaysOn)
            p.driveConsent = Qt.binding(() => ui.driveConsent)
            p.error = Qt.binding(() => ui.errorText)
            p.setValue.connect(function (key, value) {
                if (key === "mode") ui.setMode(value === "dry" ? "dry-run" : "drive")
                else if (key === "alwaysOn") ui.setAlwaysOn(value === true)
                else if (key === "dock") { ui.dockPos = value; ui.saveSettings() }
                else if (key === "driveConsent") { ui.driveConsent = value === true; ui.saveSettings() }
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
        } else if (id === "look") {
            // the orb-look keys live on the shell root (shell.qml); a shell without them gets the defaults
            p.heroOrb = Qt.binding(() => ui.heroOrb !== false)
            p.alwaysShowBar = Qt.binding(() => ui.alwaysShowBar === true)
            p.orbSize = Qt.binding(() => p.snapOrbSize(ui.orbSize))
            p.orbAdaptiveShade = Qt.binding(() => ui.orbAdaptiveShade !== false)
            p.setValue.connect(function (key, value) {
                if (!(key in ui)) return        // this shell does not have the orb look (yet)
                if (key === "orbSize") ui.orbSize = p.snapOrbSize(value)
                else if (key === "heroOrb" || key === "alwaysShowBar" || key === "orbAdaptiveShade") ui[key] = value === true
                else return
                ui.saveSettings()
            })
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
        {id: "look", label: qsTr("Look"), icon: "blur_circular", source: "LookPage.qml"},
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
