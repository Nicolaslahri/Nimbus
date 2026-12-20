import QtQuick
import "../../shell/arc" as Library

// Independent event fixtures for the standalone demo. Route each through the
// actual Nimbus controller. Only the input snapshot changes, never the renderer.
Item {
    id: events
    property int index: 0
    property string scene: "ready"
    readonly property var cue: cues[index]
    readonly property var cues: [
        [1.6,"How can I help?",{listening:true}],
        [3.4,"What changed in the new edit brief?",{listening:true,hearing:true,level:.35}],
        [1.6,"Finding the latest revision…",{busy:true}],
        [4.2,"Checking the edit brief…",{}, "document_scanner"],
        [5.7,"The intro is 10 seconds shorter. The client also wants warmer skin tones and a vertical cut for social.",{}, "reply"],
        [1.9,"Brief reviewed",{}, "done"],
        [2,"Ready for your next request",{}],
        [2,"Opening Premiere Pro",{}, "open_in_new"],
        [2,"Inspecting the sequence",{}, "capture"],
        [2,"Selecting the first clip",{}, "ads_click"],
        [2,"Moving down the timeline",{}, "swap_vert"],
        [3,"Looking through the remaining clips",{}, "repeat"],
        [2,"Opening the marker editor",{}, "keyboard_command_key"],
        [2,"Naming the marker",{}, "keyboard"],
        [2,"Saving edit notes",{}, "edit_note"],
        [1.5,"Remembering your preference",{}, "memory"],
        [2,"Waiting for your approval",{confirm:true}],
        [1.7,"You have control",{}, "front_hand"],
        [2,"Using desktop controls",{}, "bolt"],
        [3,"Camera preview",{}, "camera"],
        [2,"Unlocking the vault",{}, "key"],
        [3,"Waiting for a verification code",{}, "sms"],
        [3,"Reviewing checkout",{}, "payments"],
        [3,"Downloading the project",{}, "download"],
        [2,"Running a command",{runningCommand:true}],
        [3,"Music playing",{}, "media"],
        [4,"Focus session ending",{}, "timer"],
        [2,"Time’s up",{}, "ring"],
        [2,"Microphone muted",{quiet:true}],
        [2,"Resting",{idleHidden:true}],
        [1.5,"Waking up",{status:"Listening…"}],
        [2,"Connecting to the extension",{extConnecting:true}],
        [1.7,"Establishing a secure link",{}, "link"],
        [2,"Extension connected",{bridgeUp:true}],
        [2,"Connection lost",{offline:true}],
        [2,"Restoring connection",{reconnecting:true}],
        [2,"Couldn’t reconnect",{}, "error"],
        [2,"Switching models",{}, "model"],
        [3,"Installing the update",{updating:true}],
        [2,"Loading voice recognition",{loadingModel:true}]
    ]
    Component {
        id: fixture
        Library.ArcController {
            property QtObject snapshot: QtObject {
                property bool busy: false
                property bool listening: false
                property bool hearing: false
                property bool quiet: false
                property bool confirm: false
                property bool idleHidden: false
                property bool extConnecting: false
                property bool bridgeUp: false
                property bool offline: false
                property bool reconnecting: false
                property bool updating: false
                property bool loadingModel: false
                property bool runningCommand: false
                property string status: ""
                property real level: 0
                property ListModel stepsModel: ListModel {}
            }
            ui: snapshot
        }
    }
    function play(i) {
        index = (i+cues.length)%cues.length
        const controller = fixture.createObject(events)
        Object.assign(controller.snapshot, cue[2])
        const action = cue[3]
        switch(action) {
        case "capture": controller.noteScreenshot(); break
        case "reply": controller.noteSpeech(cue[1]); break
        case "done": controller.noteComplete(); break
        case "memory": controller.noteLearned(); break
        case "media": controller.noteCard({type:"media",playing:true}); break
        case "timer": controller.noteCard({type:"timer",ends:Date.now()/1000+4,total:1500}); break
        case "ring": controller.noteCard({type:"ring"}); break
        case "link": controller.noteBridgeUp(); break
        case "error": controller.noteFault(); break
        case "model": controller.noteSwitching(); break
        default: if(action) controller.noteTool(action,cue[1])
        }
        if(controller.ui.bridgeUp) controller._tunnelUntil = 0  // settled connection after link animation
        if(controller.ui.idleHidden) controller._lastActivity -= 9000
        scene = controller.scene
        controller.destroy()
    }
}
