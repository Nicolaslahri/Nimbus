pragma Singleton
import QtQuick

// Every word the onboarding error, empty and Setup surfaces say. Keyed by the codes in nimbus_onboarding/errors.py
// (tests/test_onboarding_errors.py keeps the two lists in step and lints the strings).
//
// Voice: calm, second person, sentence case, no exclamation marks, no emoji. `body` is one plain sentence about
// what happened. `fixCommand` is what the one fix button does, as "verb" or "verb:argument":
//   retry                 ask the step to run again
//   signin                existing daemon command
//   setup_fix:<check id>  ui.send("setup_fix", {id})
//   wizard:<step id>      open the wizard in single mode at that step
//   perm_open_settings:<id>  ui.send("perm_open_settings", {id})
//   rescan:<id>           ui.send("rescan", {ids: [id]})
//   open_url:<url>        open in the default browser
//   local_scan  pair_rotate  restart_daemon  tts_set:off  tips_set:on  dismiss  skip
// ErrorPanel and EmptyHint only emit the string; the step or page that owns it decides how to send it.
QtObject {
    // tone: danger = something failed, caution = amber (denied, conflicts, slower, still works)
    readonly property var errors: ({
        "no_claude": {
            icon: "download", tone: "danger",
            title: qsTr("Claude Code is not installed"),
            body: qsTr("Nimbus could not find Claude Code on this computer."),
            fixLabel: qsTr("Get Claude Code"), fixCommand: "open_url:https://claude.com/product/claude-code",
            detailsHint: qsTr("Where Nimbus looked")
        },
        "signin_failed": {
            icon: "login", tone: "danger",
            title: qsTr("Sign-in did not finish"),
            body: qsTr("Claude did not accept the sign-in, so Nimbus cannot use your plan yet."),
            fixLabel: qsTr("Sign in again"), fixCommand: "signin",
            detailsHint: qsTr("What Claude said")
        },
        "signin_timeout": {
            icon: "hourglass_empty", tone: "danger",
            title: qsTr("Sign-in took too long"),
            body: qsTr("Nimbus did not see you finish signing in, so it stopped waiting."),
            fixLabel: qsTr("Sign in again"), fixCommand: "signin",
            detailsHint: qsTr("What happened")
        },
        "key_invalid": {
            icon: "key_off", tone: "danger",
            title: qsTr("That key was not accepted"),
            body: qsTr("The provider says this key is not valid, so it may have a typo or may have been turned off."),
            fixLabel: qsTr("Paste a new key"), fixCommand: "wizard:brain",
            detailsHint: qsTr("What the provider said")
        },
        "key_forbidden": {
            icon: "lock", tone: "danger",
            title: qsTr("This key cannot use that model"),
            body: qsTr("The key is real, but its account does not have access to the model you picked."),
            fixLabel: qsTr("Choose another model"), fixCommand: "wizard:brain",
            detailsHint: qsTr("What the provider said")
        },
        "no_network": {
            icon: "cloud_off", tone: "danger",
            title: qsTr("No internet connection"),
            body: qsTr("Nimbus could not reach the internet, so it cannot ask your provider anything."),
            fixLabel: qsTr("Check again"), fixCommand: "retry",
            detailsHint: qsTr("What the system said")
        },
        "rate_limited": {
            icon: "speed", tone: "caution",
            title: qsTr("Too many requests"),
            body: qsTr("Your provider is limiting requests right now, so Nimbus has to wait a little."),
            fixLabel: qsTr("Try again"), fixCommand: "retry",
            detailsHint: qsTr("What the provider said")
        },
        "server_unreachable": {
            icon: "dns", tone: "danger",
            title: qsTr("The model server is not answering"),
            body: qsTr("Nimbus could not reach a server at that address."),
            fixLabel: qsTr("Scan again"), fixCommand: "local_scan",
            detailsHint: qsTr("What the system said")
        },
        "model_missing": {
            icon: "psychology_alt", tone: "danger",
            title: qsTr("That model is not on the server"),
            body: qsTr("The server answered, but it does not have the model you picked."),
            fixLabel: qsTr("Choose a model"), fixCommand: "wizard:brain",
            detailsHint: qsTr("What the server said")
        },
        "mic_denied": {
            icon: "mic_off", tone: "caution",
            title: qsTr("Microphone is off for Nimbus"),
            body: qsTr("Your system is blocking Nimbus from the microphone, but typing still works."),
            fixLabel: qsTr("Open settings"), fixCommand: "perm_open_settings:mic",
            detailsHint: qsTr("What the system said")
        },
        "mic_none": {
            icon: "mic_off", tone: "caution",
            title: qsTr("No microphone found"),
            body: qsTr("Nimbus cannot see a microphone, so plug one in or use typing only."),
            fixLabel: qsTr("Check again"), fixCommand: "rescan:mic",
            detailsHint: qsTr("What the system said")
        },
        "mic_busy": {
            icon: "mic_off", tone: "caution",
            title: qsTr("Microphone is in use"),
            body: qsTr("Another app has the microphone, so Nimbus cannot listen yet."),
            fixLabel: qsTr("Check again"), fixCommand: "rescan:mic",
            detailsHint: qsTr("What the system said")
        },
        "voice_engine_failed": {
            icon: "graphic_eq", tone: "danger",
            title: qsTr("The voice engine stopped"),
            body: qsTr("The speech engine stopped unexpectedly, but typing still works."),
            fixLabel: qsTr("Restart voice"), fixCommand: "setup_fix:voice_engine",
            detailsHint: qsTr("What the engine said")
        },
        "model_download_failed": {
            icon: "download", tone: "danger",
            title: qsTr("The speech model did not download"),
            body: qsTr("The download stopped before it finished, so voice is not ready yet."),
            fixLabel: qsTr("Retry download"), fixCommand: "setup_fix:voice_engine",
            detailsHint: qsTr("What happened")
        },
        "no_gpu_cpu_fallback": {
            icon: "memory", tone: "caution",
            title: qsTr("Using your processor for voice"),
            body: qsTr("Nimbus did not find a usable graphics card, so replies take a little longer."),
            fixLabel: qsTr("Continue"), fixCommand: "dismiss",
            detailsHint: qsTr("What Nimbus found")
        },
        "hotkey_conflict": {
            icon: "keyboard", tone: "caution",
            title: qsTr("That shortcut is already taken"),
            body: qsTr("Another app already uses this key combination."),
            fixLabel: qsTr("Pick another"), fixCommand: "wizard:hotkey",
            detailsHint: qsTr("What the system said")
        },
        "hotkey_register_failed": {
            icon: "keyboard", tone: "danger",
            title: qsTr("The shortcut did not register"),
            body: qsTr("Your system refused this shortcut, so Nimbus cannot listen for it."),
            fixLabel: qsTr("Choose a shortcut"), fixCommand: "wizard:hotkey",
            detailsHint: qsTr("What the system said")
        },
        "uinput_missing": {
            icon: "ads_click", tone: "danger",
            title: qsTr("Nimbus cannot type or click yet"),
            body: qsTr("Nimbus does not have permission to send keys and clicks on this system."),
            fixLabel: qsTr("Fix permission"), fixCommand: "setup_fix:input_control",
            detailsHint: qsTr("What the system said")
        },
        "ydotool_missing": {
            icon: "ads_click", tone: "danger",
            title: qsTr("The typing helper is missing"),
            body: qsTr("Nimbus needs a small helper called ydotool to type and click here, and it is not installed."),
            fixLabel: qsTr("Install helper"), fixCommand: "setup_fix:input_control",
            detailsHint: qsTr("What Nimbus found")
        },
        "screen_denied": {
            icon: "screen_share", tone: "danger",
            title: qsTr("Screen access was declined"),
            body: qsTr("Nimbus cannot see your screen until you allow it when your system asks."),
            fixLabel: qsTr("Ask again"), fixCommand: "setup_fix:screen_capture",
            detailsHint: qsTr("What the system said")
        },
        "bridge_port_busy": {
            icon: "lan", tone: "danger",
            title: qsTr("The browser link is blocked"),
            body: qsTr("Another program is using the port Nimbus needs to talk to your browser."),
            fixLabel: qsTr("Try again"), fixCommand: "setup_fix:browser",
            detailsHint: qsTr("What the system said")
        },
        "pair_expired": {
            icon: "timer_off", tone: "caution",
            title: qsTr("The pairing code ran out"),
            body: qsTr("That code is too old to use, so Nimbus needs to make a new one."),
            fixLabel: qsTr("Get a new code"), fixCommand: "pair_rotate",
            detailsHint: qsTr("What happened")
        },
        "ext_not_connected": {
            icon: "extension_off", tone: "danger",
            title: qsTr("The extension is not connected"),
            body: qsTr("Nimbus cannot see the browser extension, so it cannot use your tabs yet."),
            fixLabel: qsTr("Pair again"), fixCommand: "wizard:connect",
            detailsHint: qsTr("What Nimbus found")
        },
        "premiere_missing": {
            icon: "movie", tone: "danger",
            title: qsTr("Premiere Pro was not found"),
            body: qsTr("Nimbus could not find Premiere Pro on this computer."),
            fixLabel: qsTr("Check again"), fixCommand: "rescan:premiere",
            detailsHint: qsTr("Where Nimbus looked")
        },
        "premiere_install_failed": {
            icon: "movie", tone: "danger",
            title: qsTr("The Premiere panel did not install"),
            body: qsTr("Nimbus could not add its panel to Premiere Pro."),
            fixLabel: qsTr("Try again"), fixCommand: "setup_fix:premiere",
            detailsHint: qsTr("What the installer said")
        },
        "tts_unavailable": {
            icon: "volume_off", tone: "caution",
            title: qsTr("Spoken replies are not available"),
            body: qsTr("This computer has no voice engine for Nimbus yet, so replies stay as text."),
            fixLabel: qsTr("Keep text only"), fixCommand: "tts_set:off",
            detailsHint: qsTr("What Nimbus found")
        },
        "daemon_down": {
            icon: "power_off", tone: "danger",
            title: qsTr("Nimbus stopped responding"),
            body: qsTr("The background part of Nimbus is not answering."),
            fixLabel: qsTr("Restart Nimbus"), fixCommand: "restart_daemon",
            detailsHint: qsTr("What happened")
        },
        "unknown": {
            icon: "error", tone: "danger",
            title: qsTr("Something went wrong"),
            body: qsTr("Nimbus hit a problem it does not recognise."),
            fixLabel: qsTr("Try again"), fixCommand: "retry",
            detailsHint: qsTr("What happened")
        }
    })

    // Empty states. `command` uses the same vocabulary as fixCommand.
    readonly property var empty: ({
        "no_servers": {
            icon: "dns",
            title: qsTr("No servers found"),
            help: qsTr("Nimbus looked on this computer for Ollama, LM Studio and llama.cpp and found none."),
            action: qsTr("Add a server address"), command: "wizard:brain"
        },
        "no_mic": {
            icon: "mic_off",
            title: qsTr("No microphone found"),
            help: qsTr("Plug one in, or use typing only."),
            action: qsTr("Use typing only"), command: "skip"
        },
        "no_browser": {
            icon: "language",
            title: qsTr("No browser found"),
            help: qsTr("Nimbus works with Chrome, Edge and Brave, and lists them here once they are installed."),
            action: qsTr("Check again"), command: "rescan:browser"
        },
        "no_voices": {
            icon: "record_voice_over",
            title: qsTr("No voices installed"),
            help: qsTr("Spoken replies need a voice, and this computer has none yet."),
            action: qsTr("Keep it off"), command: "tts_set:off"
        },
        "no_history": {
            icon: "history",
            title: qsTr("Nothing here yet"),
            help: qsTr("Your commands show up here after you run a few."),
            action: qsTr("Try a command"), command: "wizard:try"
        },
        "tips_off": {
            icon: "lightbulb",
            title: qsTr("Tips are off"),
            help: qsTr("Nimbus will not suggest features while this is off."),
            action: qsTr("Turn on tips"), command: "tips_set:on"
        }
    })

    // Rows on Settings > Setup. `short` is the name used in sentences ("... stopped working: the microphone").
    readonly property var steps: ({
        "welcome":    { icon: "waving_hand",       title: qsTr("Welcome"),         short: qsTr("the welcome"),
                        reason: qsTr("A short tour of what Nimbus does and what stays on this computer.") },
        "brain":      { icon: "neurology",         title: qsTr("Brain"),           short: qsTr("the brain"),
                        reason: qsTr("The model Nimbus thinks with. Nimbus needs this one to answer.") },
        "mic":        { icon: "mic",               title: qsTr("Microphone"),      short: qsTr("the microphone"),
                        reason: qsTr("Lets you talk to Nimbus instead of typing.") },
        "hotkey":     { icon: "keyboard",          title: qsTr("Shortcut"),        short: qsTr("the shortcut"),
                        reason: qsTr("The keys that wake Nimbus from any app.") },
        "voicereply": { icon: "record_voice_over", title: qsTr("Spoken replies"),  short: qsTr("spoken replies"),
                        reason: qsTr("Lets Nimbus read its answers out loud.") },
        "connect":    { icon: "extension",         title: qsTr("Connections"),     short: qsTr("the connections"),
                        reason: qsTr("Your browser and Premiere Pro.") },
        "browser":    { icon: "language",          title: qsTr("Browser"),         short: qsTr("the browser link"),
                        reason: qsTr("Lets Nimbus read and click in your tabs when you ask.") },
        "premiere":   { icon: "movie",             title: qsTr("Premiere Pro"),    short: qsTr("the Premiere panel"),
                        reason: qsTr("Lets Nimbus edit your timeline by voice.") },
        "try":        { icon: "play_circle",       title: qsTr("Try it"),          short: qsTr("the first commands"),
                        reason: qsTr("A few real commands to run once.") }
    })

    readonly property var setup: ({
        title: qsTr("Setup"),
        lead: qsTr("Everything Nimbus needs, and what is still open. Only the brain is required."),
        banner: qsTr("Nimbus can't answer yet. Fix the brain."),
        bannerAction: qsTr("Fix the brain"),
        statusReady: qsTr("Ready"),
        statusNeeds: qsTr("Needs attention"),
        statusSkipped: qsTr("Skipped"),
        statusNa: qsTr("Not applicable"),
        statusChecking: qsTr("Checking"),
        statusNew: qsTr("New"),
        fix: qsTr("Fix"),
        setUp: qsTr("Set up"),
        rerun: qsTr("Re-run"),
        runFull: qsTr("Run full setup again"),
        copyDiagnostics: qsTr("Copy diagnostics"),
        copied: qsTr("Copied"),
        diagnosticsNote: qsTr("Diagnostics leave out keys and pairing codes."),
        privacyTitle: qsTr("What leaves this computer"),
        privacyVoice: qsTr("Voice"),
        privacyVoiceValue: qsTr("Turned into text on this computer"),
        privacyRequests: qsTr("Requests"),
        privacyRequestsNone: qsTr("Nothing is sent until you ask"),
        privacyCloud: qsTr("Cloud"),
        privacyCloudNone: qsTr("None"),
        repairAction: qsTr("Fix"),
        repairDismiss: qsTr("Dismiss"),
        details: qsTr("Details"),
        hideDetails: qsTr("Hide details"),
        retry: qsTr("Retry")
    })

    function requestsValue(provider) {
        return provider && provider !== "" ? qsTr("Sent to %1").arg(provider) : setup.privacyRequestsNone
    }

    function repairText(names) {
        var n = (names || []).filter(function (s) { return s && s !== "" })
        if (n.length === 0) return ""
        var list = n.length === 1 ? n[0] : n.slice(0, -1).join(", ") + qsTr(" and ") + n[n.length - 1]
        return qsTr("Something stopped working since the update: %1.").arg(list)
    }

    function error(code) {
        var e = errors[code]
        return e !== undefined ? e : errors["unknown"]
    }
    function emptyState(id) { return empty[id] !== undefined ? empty[id] : empty["no_history"] }
    function step(id) {
        var s = steps[id]
        return s !== undefined ? s : { icon: "settings", title: id, short: id, reason: "" }
    }

    // Last line of defence for text shown under "Details": the daemon already sanitises, this catches a key that
    // slipped into a message built on this side. Keep in step with errors.sanitize().
    function redact(text) {
        var s = String(text === undefined || text === null ? "" : text)
        s = s.replace(/((?:x-api-key|api[_\- ]?key|authorization|token|secret|password|pairing[_\-]?code)["']?\s*[:=]\s*["']?)(?:bearer\s+)?[^\s"',;&}\]]+/gi, "$1***")
        s = s.replace(/\b(bearer|basic)\s+[A-Za-z0-9._~+\/=\-]{8,}/gi, "$1 ***")
        s = s.replace(/\bsk-[A-Za-z0-9_\-]{8,}/g, "***")
        s = s.replace(/\bAIza[0-9A-Za-z_\-]{20,}/g, "***")
        s = s.replace(/\b(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9]{4}-[A-Za-z0-9]{4}-[A-Za-z0-9]{4}\b/g, "***")
        s = s.replace(/([?&](?:key|api_key|token|secret|password|code)=)[^&\s#]+/gi, "$1***")
        s = s.replace(/\s+/g, " ").trim()
        return s.length > 300 ? s.substring(0, 299) + "…" : s
    }
}
