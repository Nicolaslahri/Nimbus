import QtQuick
import QtQuick.Layouts

// Step 1: say what Nimbus does and what stays on this PC. One primary, one quiet Skip.
// The wizard persists `shown` for this step, which is what stamps welcomeShownAt.
FocusScope {
    id: root
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: "linux"
    property bool busy: false
    property real maxCardHeight: 460              // the wizard host sets this; the body scrolls beyond it
    signal send(string cmd, var payload)
    signal advance()
    signal skip()
    signal back()
    function onShown() { frame.focusHeading() }
    function onHidden() {}

    // Steps that "Skip setup" marks as skipped. The brain stays todo and welcome stays as it is.
    readonly property var optionalSteps: ["mic", "hotkey", "voicereply", "connect", "try"]
    readonly property var persona: (ob && ob.persona) ? ob.persona : ({})

    // "Windows 11, Claude Code". Nothing found: no line at all.
    readonly property string foundText: {
        var found = []
        var os = persona.osLabel || persona.os_label || ""
        if (os === "" && persona.os === "windows") os = qsTr("Windows")
        else if (os === "" && persona.os === "linux") os = persona.desktop === "hyprland" ? qsTr("Linux (Hyprland)") : qsTr("Linux")
        if (os !== "") found.push(os)
        if (persona.hasClaude) found.push(qsTr("Claude Code"))
        if (persona.hasPremiere) found.push(qsTr("Premiere Pro"))
        if (persona.localServers && persona.localServers.length > 0) found.push(qsTr("a local model server"))
        return found.length > 0 ? qsTr("Found: %1.").arg(found.join(", ")) : ""
    }
    // Who gets the text of a request.
    readonly property string recipient: persona.hasClaude ? qsTr("Claude")
        : (persona.localServers && persona.localServers.length > 0) ? qsTr("your local model") : qsTr("the model you pick")
    readonly property bool localOnly: !persona.hasClaude && !!persona.localServers && persona.localServers.length > 0

    function skipSetup() {
        for (var i = 0; i < optionalSteps.length; ++i) send("onboarding_set", { op: "skip", id: optionalSteps[i] })
        skip()
    }

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "welcome"
        maxCardHeight: root.maxCardHeight
        title: qsTr("Welcome to Nimbus")
        lead: qsTr("Say or type what you want done, and Nimbus does it on your computer. Setup takes about two minutes. You can skip any step.")
        primaryText: qsTr("Get started")
        skipText: qsTr("Skip setup")
        showBack: false
        showDots: false
        focus: true
        onPrimary: root.advance()
        onSkip: root.skipSetup()

        Txt { visible: root.foundText !== ""; Layout.fillWidth: true; role: "detail"; text: root.foundText }
        InfoRow {
            iconName: "mic"; sentence: true
            title: qsTr("Your voice is turned into text on this PC.")
        }
        InfoRow {
            iconName: "lock"; sentence: true
            title: root.localOnly ? qsTr("Only the text of your request goes to your local model. Nothing leaves your network.")
                : qsTr("Only the text of your request goes to %1. Nothing is sent until you ask something.").arg(root.recipient)
        }
        InfoRow {
            iconName: "shield"; sentence: true
            title: qsTr("Nimbus asks before it deletes or sends anything.")
        }
        Txt { Layout.fillWidth: true; role: "fine"; text: qsTr("You can change all of this later in Settings > Setup.") }
    }

    implicitWidth: frame.implicitWidth
    implicitHeight: frame.implicitHeight
}
