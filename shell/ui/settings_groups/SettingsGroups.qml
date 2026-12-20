import QtQuick

// The six groups of the bloom settings window, which of them holds each of the 23 real sections, the orb animation each
// section wears and a one-line blurb for the page head. Data only: the sections themselves (labels, icons, badges, pages)
// still come from the host's `sections` list, so a build without a page simply shows fewer rows.
QtObject {
    id: root
    property var sections: []                       // [{id, label, icon, badge?, badgeTone?}] in the host's order

    readonly property var spec: [
        { g: qsTr("Essentials"), d: qsTr("Start-up, looks and modes"), ids: ["general", "appearance", "profiles"] },
        { g: qsTr("Talking"), d: qsTr("Voice, microphone and keys"), ids: ["voice", "audio", "hotkeys"] },
        { g: qsTr("Thinking"), d: qsTr("Models, care and memory"), ids: ["models", "behaviour", "learned", "routines"] },
        { g: qsTr("Connections"), d: qsTr("Apps, phone, calls, desktop"), ids: ["integrations", "accounts", "phone", "meetings", "widgets"] },
        { g: qsTr("Safety"), d: qsTr("What is seen, kept and paid"), ids: ["privacy", "camera", "wallet", "history"] },
        { g: qsTr("Upkeep"), d: qsTr("Cost, health and tips"), ids: ["usage", "setup", "system", "discover"] }
    ]
    // ArcScenes ids (shell/arc): the orb at the head of the rail changes with the section
    readonly property var scenes: ({ general: "ready", appearance: "ready", profiles: "switching", voice: "speaking", audio: "userspeaking",
        hotkeys: "shortcut", models: "switching", behaviour: "thinking", learned: "learn", routines: "countdown", integrations: "tunnel",
        accounts: "vault", phone: "paired", meetings: "listening", widgets: "applaunch", privacy: "vault", camera: "lens", wallet: "vault",
        history: "loop-scroll", usage: "desktop", setup: "ignition", system: "desktop", discover: "waking" })
    // scenes that play once and then settle back to "ready" (seconds)
    readonly property var once: ({ learn: 1.6, applaunch: 0.85, shortcut: 0.85 })
    readonly property var blurbs: ({
        general: qsTr("Startup, dock position, language and quitting Nimbus."),
        models: qsTr("Default model, fast routing and provider keys."),
        voice: qsTr("Speaking voice, reading aloud and sound cues."),
        audio: qsTr("Microphone choice, mic test and speaker volume."),
        hotkeys: qsTr("Global shortcuts and the push to talk key."),
        behaviour: qsTr("Review pause, breaks, spending limits and offline mode."),
        integrations: qsTr("MCP servers, REST connectors, services and the browser."),
        accounts: qsTr("Sign-ins Nimbus may use on your behalf."),
        phone: qsTr("Pair phones to Nimbus, and an optional no-app quick task page."),
        wallet: qsTr("Saved logins, cards and addresses, spending limits and the audit log."),
        meetings: qsTr("Record and transcribe meeting notes on this computer, plus options."),
        routines: qsTr("Things Nimbus does on a schedule or when something happens."),
        learned: qsTr("What Nimbus has learned, its review queue and recorded macros."),
        widgets: qsTr("Desktop widget gallery, the desktop layer and sticky notes."),
        profiles: qsTr("Switch between profiles and edit what each one changes."),
        appearance: qsTr("Colours, orb size and look, text size, motion, name and accessibility."),
        privacy: qsTr("What Nimbus remembers, what it may do unasked, and what it is allowed."),
        camera: qsTr("One switch per camera feature, all off by default, plus a camera kill switch."),
        history: qsTr("Past tasks, what Nimbus keeps, for how long, and export or clear."),
        usage: qsTr("What Nimbus has spent today and this month, against optional budgets."),
        discover: qsTr("What Nimbus can do on this computer, each with an example to run."),
        setup: qsTr("One row per onboarding step, plus privacy summary and diagnostics."),
        system: qsTr("Health checks, bridge and brain status, updates with rollback, offline queue.")
    })

    function find(id) { for (var i = 0; i < sections.length; i++) if (sections[i].id === id) return sections[i]; return null }
    // [{g, d, items:[section...]}] in group order; a section no group names lands in the last group so no page is ever lost
    readonly property var groups: {
        var out = [], named = {}, i, k
        for (i = 0; i < spec.length; i++) {
            var items = []
            for (k = 0; k < spec[i].ids.length; k++) {
                var s = find(spec[i].ids[k])
                if (s) { items.push(s); named[s.id] = true }
            }
            if (items.length) out.push({ g: spec[i].g, d: spec[i].d, items: items })
        }
        var rest = []
        for (i = 0; i < sections.length; i++) if (!named[sections[i].id]) rest.push(sections[i])
        if (rest.length) {
            if (out.length) out[out.length - 1].items = out[out.length - 1].items.concat(rest)
            else out.push({ g: qsTr("Settings"), d: "", items: rest })
        }
        return out
    }
    function groupIndexOf(id) {
        for (var i = 0; i < groups.length; i++) for (var k = 0; k < groups[i].items.length; k++) if (groups[i].items[k].id === id) return i
        return -1
    }
    function sceneFor(id) { return scenes[id] || "ready" }
    function blurbFor(id) { return blurbs[id] || "" }
}
