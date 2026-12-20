// Nimbus "bloom" study: the orb is the whole interface. Whatever has to be said is drawn out of it by its own
// strands, on whichever side has room. Scripted states, simulated levels: no microphone, daemon or network.
//   click the orb: next state      drag the orb: move it (the pill picks a new side)
//   left / right: step             space: pause        [ and ]: orb size        B: backdrop        Esc: quit
import QtQuick
import "../../shell/arc" as Arc

Item {
    id: root
    width: 1280; height: 760
    focus: true

    property real orbD: 184
    property real ox: width / 2
    property real oy: height - orbD / 2 - 96
    property bool backdrop: false
    property bool hcKey: false              // H: high contrast on every state
    readonly property bool hc: hcKey || now.hc === true
    property bool widgetsHidden: false      // W, or the widgets bead in the orb's menu
    property int tabAt: -1                  // Tab walks the pill's actions, Enter presses the one in the ring
    property bool paused: false
    property bool offline: false          // offscreen rendering: software canvas, fixed time step
    property real clock: 0
    property int beat: 0
    property string typed: ""
    readonly property var beats: [
        // ---- talking
        { g: "Talking", n: "Starting up", scene: "ignition", ms: 2600, label: "Starting", text: "Getting ready…" },
        { g: "Talking", n: "Resting", scene: "ready", ms: 2400 },
        { g: "Talking", n: "Idle: the eyes", scene: "ready", ms: 16500, eyes: true },
        { g: "Talking", n: "Things still running", scene: "ready", ms: 7000, sats: true, eyes: true },
        { g: "Talking", n: "The orb’s menu", scene: "ready", ms: 6000, menu: true },
        { g: "Talking", n: "Asleep", scene: "ready", ms: 5000, eyes: true, asleep: true },
        { g: "Talking", n: "Waking", scene: "waking", ms: 1800, label: "Yes?", text: "I heard my name." },
        { g: "Talking", n: "Listening", scene: "listening", ms: 2600, label: "Listening", text: "Go ahead, I’m listening." },
        { g: "Talking", n: "Hearing you", scene: "userspeaking", ms: 3600, label: "Hearing you", say: "What is the weather in Lisbon tomorrow" },
        { g: "Talking", n: "Transcribing", scene: "loop-scroll", ms: 2200, label: "Transcribing", text: "What is the weather in Lisbon tomorrow" },
        { g: "Talking", n: "Thinking", scene: "thinking", ms: 2400, label: "Thinking", text: "Checking the forecast…" },
        { g: "Talking", n: "Reply", scene: "speaking", ms: 5200, label: "Nimbus", text: "Sunny in Lisbon tomorrow, around twenty-two degrees, with a light breeze from the west." },
        { g: "Talking", n: "Typing a request", scene: "ready", ms: 6000, input: true },
        // ---- doing things
        { g: "Working", n: "Steps of a task", scene: "click", ms: 7000, label: "Working", steps: [["Open Premiere", "applaunch"], ["Look for the two largest clips", "lens"], ["Move them to Archive", "click"], ["Scroll the bin to check", "scroll"]] },
        { g: "Working", n: "More steps", scene: "type", ms: 6000, label: "Working",
          steps: [["Type the reply", "type"], ["Press Ctrl + S", "shortcut"], ["Run the export script", "powershell"]] },
        { g: "Working", n: "Looking at the screen", scene: "lens", ms: 3400, label: "Looking", text: "Reading what’s on your screen…" },
        { g: "Working", n: "A choice", scene: "waiting", ms: 5200, label: "Which project?", text: "I found two Premiere projects.",
          rows: [{ text: "Coast · Final", note: "edited today", state: "pick" }, { text: "Coast · Draft", note: "3 weeks ago", state: "pick" }] },
        { g: "Working", n: "Permission", scene: "vault", ms: 6000, label: "Permission", text: "Delete both clips for good?", sub: "8.6 GB  ·  this cannot be undone", actions: ["Deny", "Allow once"], count: "Denies itself in" },
        { g: "Working", n: "Review pause", scene: "countdown", ms: 6000, label: "Review pause", text: "Post this to your public channel?", sub: "Say “wait” or press Esc to stop", actions: ["Cancel", "Post now"], count: "Posts in" },
        { g: "Working", n: "Password", scene: "otp", ms: 6000, label: "Administrator password", sub: "Needed once, to install the update", input: true, secret: true, hint: "Password" },
        { g: "Working", n: "Admin rights", scene: "otp", ms: 6000, label: "Needs admin rights", text: "Run this in a terminal and type your password there.", sub: "sudo pacman -S ffmpeg", actions: ["Skip", "Copy command", "Done"] },
        { g: "Working", n: "A repeating task", scene: "loop-scroll", ms: 5200, label: "Scrolling slowly", text: "1.5×  ·  4:12 left", sub: "Say stop, faster or slower", actions: ["Stop", "Pause"] },
        { g: "Working", n: "A standing goal", scene: "thinking", ms: 5200, label: "Goal  ·  cycle 12", text: "Keep the inbox at zero", sub: "Running for 14:05  ·  archived 3 newsletters", actions: ["Stop", "Pause"] },
        { g: "Working", n: "Scheduled job about to run", scene: "ready", ms: 6000, label: "Scheduled job", text: "Back up Projects", sub: "starts by itself", actions: ["Cancel", "Skip once", "Run now"], timer: 20 },
        { g: "Working", n: "A reply to check", scene: "type", ms: 6000, label: "Reply to Ana", text: "Sounds good. I’ll bring the drives on Thursday and we can go through the edit together.", actions: ["Cancel", "Edit", "Send"] },
        { g: "Working", n: "Which repo", scene: "waiting", ms: 5200, label: "Which one?", text: "3 found.",
          rows: [{ text: "immich-app/immich", note: "★ 61k", state: "pick" }, { text: "alextran/immich-go", note: "★ 4k", state: "pick" }, { text: "None of these", state: "pick" }] },
        { g: "Working", n: "Install plan", scene: "powershell", ms: 6500, label: "Set up immich?", text: "Runs in a container. Nothing is installed on your system.",
          rows: [{ text: "Download the images", note: "1.8 GB" }, { text: "Create the data folder", note: "~/Projects/immich" }, { text: "Start on port 2283" }], actions: ["Cancel", "Install"] },
        { g: "Working", n: "Bank check", scene: "otp", ms: 5200, label: "Enter your bank’s code", text: "Your bank sent a code to your phone.", sub: "Nimbus never sees it  ·  waiting for you 0:42", actions: ["Cancel", "I have finished"] },
        { g: "Working", n: "Paying", scene: "pay", ms: 5200, label: "Pay 12.90 €?", text: "Coffee beans, from the saved Visa.", sub: "ending 6411", actions: ["Not now", "Pay"] },
        { g: "Working", n: "Done", scene: "complete", ms: 3000, label: "Done", text: "Moved both clips to Archive.", actions: ["Undo", "Show in folder"] },
        { g: "Working", n: "Could not finish", scene: "fault", ms: 4600, label: "Couldn’t finish", text: "The page did not load.", actions: ["Dismiss", "Try again"] },
        { g: "Working", n: "Paused", scene: "muted", ms: 3600, label: "Paused", text: "Waiting after this step.", actions: ["Stop", "Carry on"] },
        // ---- answers: the orb turns into the thing
        { g: "Answers", n: "Timer", scene: "ready", ms: 6500, label: "Focus timer", text: "I’ll tell you when it’s up.", actions: ["Cancel", "Pause"], timer: 1500 },
        { g: "Answers", n: "Timer finished", scene: "ready", ms: 4600, label: "Time’s up", text: "Your focus timer has finished.", actions: ["Snooze 5 min", "Stop"], scene2: "alarm" },
        { g: "Answers", n: "Reminder", scene: "ready", ms: 4600, label: "Reminder", text: "Call the dentist.", sub: "set this morning", actions: ["In an hour", "Done"], glyph: "bell" },
        // ---- looking after you: the break, eye, posture and water reminders (Settings › Behaviour)
        { g: "Care", n: "Water", scene: "ready", ms: 7000, label: "Water", text: "Time for a glass of water.", cups: 5, goal: 8, actions: ["Later", "Had one"], glyph: "glass" },
        { g: "Care", n: "Eye break", scene: "ready", ms: 6000, label: "Eye break", text: "Look at something far away.", sub: "20 metres, 20 seconds", count: "back in", actions: ["Skip"], glyph: "eye" },
        { g: "Care", n: "Stretch and posture", scene: "ready", ms: 5200, label: "Stretch", text: "Stand up and roll your shoulders.", sub: "2 hours sitting", actions: ["Later", "Done"], glyph: "stretch" },
        { g: "Care", n: "Take a break", scene: "ready", ms: 5200, label: "Break", text: "50 minutes at the screen. Take five?", sub: "Your work is saved", actions: ["Not now", "Start a 5 min break"], glyph: "cup" },
        { g: "Answers", n: "Weather", scene: "ready", ms: 5200, label: "Lisbon · tomorrow", plain: true, value: "22°", sub: "Sunny spells  ·  high 24°  ·  low 15°", glyph: "partly" },
        { g: "Answers", n: "Rain", scene: "ready", ms: 4600, label: "Porto · tonight", plain: true, value: "14°", sub: "Rain until midnight  ·  wind 30 km/h", glyph: "rain" },
        { g: "Answers", n: "Now playing", scene: "eq", ms: 6500, label: "Now playing", text: "Heartless (Alex Wann Remix)", sub: "WhoMadeWho", transport: ["previous", "pause", "next"], song: [204, 345] },
        { g: "Answers", n: "A sum", scene: "ready", ms: 4600, label: "A sum", text: "18% of 240", actions: ["Copy"], figure: "43.2" },
        { g: "Answers", n: "Converting", scene: "ready", ms: 4600, label: "100 US dollars", plain: true, value: "92.40 €", sub: "at today’s rate, 0.924", actions: ["Copy"], figure: "€" },
        { g: "Answers", n: "The time", scene: "ready", ms: 4200, label: "Tokyo", plain: true, value: "Tuesday", sub: "8 hours ahead of you", figure: "02:41" },
        { g: "Answers", n: "Files", scene: "doc-scan", ms: 6000, label: "Largest clips", text: "The two largest take up 8.6 GB together.",
          rows: [{ text: "Tidepool_04.mov", note: "5.4 GB", bar: 1 }, { text: "Headland_12.mov", note: "3.2 GB", bar: 0.6 }], actions: ["Copy paths", "Show in folder"] },
        { g: "Answers", n: "Your day", scene: "notebook", ms: 6000, label: "Today", text: "Three things on your calendar.",
          rows: [{ text: "Stand-up", note: "09:30" }, { text: "Lunch with Ana", note: "13:00" }, { text: "Edit review", note: "16:00" }] },
        { g: "Answers", n: "This computer", scene: "desktop", ms: 5200, label: "This computer", plain: true,
          rows: [{ text: "Processor", note: "23%", bar: 0.23 }, { text: "Memory", note: "61%", bar: 0.61 }, { text: "Disk", note: "78%", bar: 0.78 }] },
        { g: "Answers", n: "A long job", scene: "ready", ms: 6000, label: "Rendering", text: "Coast · Final, 4K export", sub: "about 3 minutes left", actions: ["Cancel"], job: true },
        { g: "Answers", n: "Translation", scene: "speaking", ms: 5200, label: "Portuguese → English", text: "Where is the nearest pharmacy?", sub: "Onde fica a farmácia mais próxima?", actions: ["Copy", "Read aloud"] },
        { g: "Answers", n: "Alarm", scene: "alarm", ms: 4600, label: "Alarm", text: "07:30  ·  Wake up", actions: ["Snooze 10 min", "Dismiss"] },
        { g: "Answers", n: "A gesture", scene: "complete", ms: 2600, label: "Gesture", text: "Thumbs up: confirmed." },
        { g: "Answers", n: "Remembered", scene: "learn", ms: 3600, label: "Remembered", text: "You like exports in 4K.", actions: ["Forget"] },
        { g: "Answers", n: "Sent to your phone", scene: "handoff", ms: 3600, label: "On your phone", text: "The directions are on your phone now." },
        { g: "Answers", n: "Screenshot", scene: "screenshot", ms: 3600, label: "Captured", text: "Saved to Pictures.", actions: ["Copy", "Open"] },
        // ---- panels: when there is more to show than a line of text, the pill grows into a panel
        { g: "Panels", n: "An order to confirm", scene: "pay", ms: 7000, label: "Order from Blue Tokai?", panel: "order", actions: ["Review cart", "Cancel", "Pay ₹1,180"], count: "Expires in" },
        { g: "Panels", n: "A video job", scene: "doc-scan", ms: 7000, label: "Coast · Final  ·  shot 2 of 5", panel: "video", sub: "Rendering  ·  42 fps  ·  about 3 minutes left", actions: ["Cancel", "Save LUT", "Render"] },
        { g: "Panels", n: "A comparison", scene: "complete", ms: 6500, label: "Comparison  ·  3 tabs", text: "The MacBook Air lasts longest for the least money.", panel: "table", actions: ["Save as CSV", "Close the losers"] },
        { g: "Panels", n: "Colours", scene: "lens", ms: 6000, label: "Palette from the screen", panel: "palette", actions: ["Copy all"] },
        { g: "Panels", n: "Sticky notes", scene: "notebook", ms: 6000, label: "Sticky notes", panel: "sticky", actions: ["Clear done", "New"] },
        { g: "Panels", n: "Marking up a screenshot", scene: "screenshot", ms: 6500, label: "Screenshot", panel: "shot", actions: ["Cancel", "Undo", "Done"] },
        { g: "Panels", n: "Camera check", scene: "lens", ms: 6000, label: "Camera check", text: "You look good. Raise the camera a little.", panel: "camera", actions: ["Stop", "Check again"] },
        { g: "Panels", n: "A new widget", scene: "learn", ms: 6000, label: "New widget", panel: "widget", actions: ["Discard", "Place"] },
        // ---- on the screen: the small marks Nimbus draws over other windows
        { g: "Screen", n: "Subtitles", scene: "speaking", ms: 5200, over: "subtitles", label: "Interpreter", text: "Portuguese → English" },
        { g: "Screen", n: "Guiding the pointer", scene: "click", ms: 5200, over: "pointer", label: "Working", text: "Pressing Export…" },
        { g: "Screen", n: "Circle to ask", scene: "lens", ms: 5200, over: "region", label: "Circle to ask", text: "Drag around what you want to ask about." },
        { g: "Screen", n: "Click by voice", scene: "listening", ms: 5200, over: "badges", label: "Say a number", text: "“Seven” presses Export." },
        // ---- the system
        { g: "System", n: "Offline", scene: "offline", ms: 4600, label: "Offline", text: "The model server can’t be reached.", sub: "2 requests are waiting", actions: ["Choose model", "Reconnect"] },
        { g: "System", n: "No network", scene: "wifi", ms: 3600, label: "No network", text: "This computer is not connected.", actions: ["Open network settings"] },
        { g: "System", n: "Remote link", scene: "tunnel", ms: 3600, label: "Connecting", text: "Opening the link to your phone…" },
        { g: "System", n: "Copying a voice", scene: "clone", ms: 3600, label: "Voice", text: "Learning the new voice…", sub: "about a minute" },
        { g: "System", n: "Reconnecting", scene: "reconnecting", ms: 3000, label: "Reconnecting", text: "Checking the model server…" },
        { g: "System", n: "Microphone off", scene: "muted", ms: 3600, label: "Microphone off", text: "I’m not listening.", actions: ["Resume listening"] },
        { g: "System", n: "Updating", scene: "ota", ms: 5200, label: "Updating", text: "Installing Nimbus 2.4", sub: "it restarts by itself", job: true },
        { g: "System", n: "Pairing: scan the code", scene: "ready", ms: 7000, label: "Pair a phone", text: "Point your phone’s camera at the code.", sub: "192.168.0.24:8477  ·  key 7F3A 91C2", actions: ["Cancel"], qr: true, count: "Expires in" },
        { g: "System", n: "Pairing: approve", scene: "vault", ms: 6000, label: "Approve this phone?", text: "Pixel 9  ·  check the key matches", sub: "Device key 4C1E 88B0", actions: ["Deny", "Approve"], count: "Declines itself in" },
        { g: "System", n: "Pairing: done", scene: "paired", ms: 3600, label: "Phone paired", text: "Pixel 9 can now reach Nimbus.", sub: "Revoke it any time from Phone settings", actions: ["Done"] },
        { g: "System", n: "Phone is watching", scene: "handoff", ms: 4200, label: "Screen shared", text: "Pixel 9 can see your screen.", sub: "for 2:14", actions: ["Stop"] },
        { g: "System", n: "Pay by UPI code", scene: "ready", ms: 6000, label: "Scan with your UPI app", text: "Coffee beans  ·  ₹1,180", sub: "Waiting for you  ·  screenshots paused", actions: ["Cancel", "I have finished"], qr: true },
        { g: "System", n: "Camera on", scene: "lens", ms: 4200, label: "Camera is on", text: "Frames stay on this computer.", sub: "Posture check  ·  Presence", actions: ["Camera off"] },
        { g: "System", n: "Away", scene: "muted", ms: 4200, label: "Paused while you were away", text: "Media is paused and speech is muted.", actions: ["Stop watching", "Resume"] },
        { g: "System", n: "Microphone setup", scene: "userspeaking", ms: 5200, label: "Set up your microphone", text: "Say a sentence in your normal voice…",
          rows: [{ text: "Level", note: "good", bar: 0.62 }, { text: "Room noise", note: "−52 dB", bar: 0.18 }], actions: ["Record and transcribe"] },
        { g: "System", n: "First setup", scene: "ignition", ms: 5200, label: "Finish setting up", text: "2 of 3",
          rows: [{ text: "A brain", note: "Sonnet 5.5", state: "done" }, { text: "Voice", note: "say “Nimbus, …”", state: "done" }, { text: "Web pages", note: "browser extension", state: "now" }], actions: ["Later", "Set up for me"] },
        { g: "System", n: "Wallet locked", scene: "vault", ms: 5200, label: "Wallet locked", sub: "Unlocks saved logins and cards", input: true, secret: true, hint: "Master password" },
        { g: "System", n: "Usage", scene: "desktop", ms: 4600, label: "Usage today", plain: true, value: "$1.24", sub: "312k tokens  ·  $18.60 this month" },
        { g: "System", n: "Sound output", scene: "eq", ms: 5200, label: "Audio output",
          rows: [{ text: "Speakers", note: "70%", state: "done" }, { text: "Headphones", note: "Bluetooth", state: "pick" }, { text: "Monitor", note: "HDMI", state: "pick" }] },
        { g: "System", n: "My apps", scene: "applaunch", ms: 5200, label: "My apps", text: "2 apps from GitHub.",
          rows: [{ text: "immich", note: "running", state: "done" }, { text: "paperless", note: "stopped", state: "todo" }], actions: ["Close"] },
        { g: "System", n: "Quick actions", scene: "ready", ms: 6500, label: "Quick actions", input: true, hint: "Search commands, apps and files",
          rows: [{ text: "Focus timer", note: "25 min", state: "pick" }, { text: "Screenshot a region", state: "pick" }, { text: "Now playing", state: "pick" }, { text: "Open Downloads", note: "folder", state: "pick" }] },
        { g: "System", n: "Choosing a model", scene: "switching", ms: 5200, label: "Model",
          rows: [{ text: "Sonnet 5.5", note: "in use", state: "done" }, { text: "Opus 5.5", state: "pick" }, { text: "Haiku 5.5", state: "pick" }, { text: "Local · Qwen", note: "offline", state: "pick" }] },
        { g: "System", n: "Scheduled", scene: "notebook", ms: 5200, label: "Scheduled", text: "Two jobs coming up.",
          rows: [{ text: "Back up Projects", note: "tonight 23:00" }, { text: "Morning brief", note: "tomorrow 08:00" }], actions: ["New job"] },
        // ---- first run: the setup wizard, one step per pill (shell/ui/OnboardingWizard). What it finds by itself:
        // Claude Code and its sign-in, an Anthropic key in the environment, and local servers (llama.cpp, Ollama,
        // LM Studio, KoboldCpp). Other providers need a pasted key.
        { g: "Setup", n: "Welcome", scene: "ignition", ms: 5600, label: "Welcome to Nimbus", text: "Say or type what you want done.", sub: "Found: Claude Code, Ollama  ·  about two minutes  ·  skip any step", actions: ["Skip setup", "Get started"] },
        { g: "Setup", n: "What stays private", scene: "vault", ms: 5600, label: "Before we start",
          rows: [{ text: "Your voice becomes text on this PC", state: "done" }, { text: "Only your words go to the model", state: "done" }, { text: "I ask before I delete or send anything", state: "done" }], actions: ["Continue"] },
        { g: "Setup", n: "Brain", scene: "thinking", ms: 6000, label: "Setup  ·  1 of 7  ·  Brain", text: "Pick a brain. I found two already.",
          rows: [{ text: "Your Claude plan", note: "found  ·  signed in", state: "pick" }, { text: "A local model", note: "found Ollama", state: "pick" }, { text: "An API key", note: "any provider", state: "pick" }] },
        { g: "Setup", n: "Brain: signing in", scene: "waiting", ms: 4600, label: "Setup  ·  1 of 7  ·  Brain", text: "Finish signing in using the window that opened.", sub: "I will notice when you are done", actions: ["Cancel"] },
        { g: "Setup", n: "Brain: no local server", scene: "offline", ms: 5200, label: "No servers found on this PC", sub: "Runs on this PC or your network. Nothing leaves your machine.", input: true, hint: "Add a server address, like 192.168.0.5:8080" },
        { g: "Setup", n: "Brain: which provider", scene: "thinking", ms: 5200, label: "Setup  ·  1 of 7  ·  Brain", text: "Whose key is it?",
          rows: [{ text: "OpenAI", state: "pick" }, { text: "Gemini", state: "pick" }, { text: "MiniMax", state: "pick" }, { text: "Other", note: "OpenAI or Anthropic style", state: "pick" }] },
        { g: "Setup", n: "Brain: the key", scene: "otp", ms: 5600, label: "Setup  ·  1 of 7  ·  Brain", sub: "Kept in your keyring and never shown again", input: true, secret: true, hint: "Paste your key" },
        { g: "Setup", n: "Brain: key refused", scene: "fault", ms: 5000, label: "That key was not accepted", text: "The provider says this key is not valid.", sub: "It may have a typo or may have been turned off", actions: ["What the provider said", "Paste a new key"] },
        { g: "Setup", n: "Brain: connected", scene: "complete", ms: 4200, label: "Setup  ·  1 of 7  ·  Brain", text: "Connected to Claude.", sub: "Replied in 0.8 s", actions: ["Continue"] },
        { g: "Setup", n: "How to talk", scene: "listening", ms: 6000, label: "Setup  ·  2 of 7  ·  Talking", text: "How do you want to talk to me?",
          rows: [{ text: "Hold a key and talk", note: "push to talk", state: "pick" }, { text: "Say “Nimbus”", note: "listens for its name", state: "pick" }, { text: "Just type", note: "no microphone", state: "pick" }] },
        { g: "Setup", n: "Talk shortcut", scene: "waiting", ms: 5200, label: "Setup  ·  2 of 7  ·  Talk shortcut", plain: true, value: "Super + Space", sub: "Free  ·  hold it in any app, talk, let go", actions: ["Change", "Keep it"] },
        { g: "Setup", n: "Talk shortcut: changing", scene: "type", scene2: "waiting", ms: 5200, label: "Press the keys you want", plain: true, value: "Ctrl + Alt + Space", sub: "Ctrl + Alt + Space is free", actions: ["Cancel", "Use this"] },
        { g: "Setup", n: "Allow the microphone", scene: "muted", ms: 5000, label: "Setup  ·  3 of 7  ·  Microphone", text: "Let Nimbus use your microphone?", sub: "I listen only while you hold the key or say my name", actions: ["Use typing only", "Allow"] },
        { g: "Setup", n: "No microphone found", scene: "muted", ms: 4800, label: "No microphone found", text: "Plug one in, or use typing only.", sub: "Typing works everywhere talking does", actions: ["Use typing only", "Check again"] },
        { g: "Setup", n: "Speech model", scene: "ota", ms: 4600, label: "Setup  ·  3 of 7  ·  Microphone", text: "Downloading the speech model", sub: "first time only  ·  142 of 480 MB", job: true },
        { g: "Setup", n: "Microphone", scene: "userspeaking", ms: 5200, label: "Setup  ·  3 of 7  ·  Microphone", text: "Say something. I can hear you.", sub: "HyperX QuadCast", actions: ["Another microphone", "Continue"] },
        { g: "Setup", n: "Spoken replies", scene: "speaking", ms: 6000, label: "Setup  ·  4 of 7  ·  Spoken replies", text: "Should I talk back?",
          rows: [{ text: "Off", note: "text only", state: "pick" }, { text: "Short", note: "one sentence for quick answers", state: "pick" }, { text: "Full", note: "reads the whole reply", state: "pick" }] },
        { g: "Setup", n: "Choosing a voice", scene: "speaking", ms: 5200, label: "Setup  ·  4 of 7  ·  Voice", text: "“This is how I sound.”", sub: "Aria  ·  3 of 8", actions: ["Previous", "Next", "Keep this one"] },
        { g: "Setup", n: "Voice could not install", scene: "fault", ms: 4800, label: "The voice could not be installed", text: "Replies stay as text for now.", sub: "You can try again in Settings › Voice", actions: ["Try again", "Keep it off"] },
        { g: "Setup", n: "Seeing the screen", scene: "lens", ms: 5000, label: "Setup  ·  5 of 7  ·  Permissions", text: "Let Nimbus see your screen?", sub: "So I can read what is on screen when you ask about it", actions: ["Not now", "Allow"] },
        { g: "Setup", n: "Clicking and typing", scene: "click", scene2: "ready", ms: 5000, label: "Setup  ·  5 of 7  ·  Permissions", text: "Let Nimbus click and type for you?", sub: "So I can click where you point", actions: ["Not now", "Allow"] },
        { g: "Setup", n: "Notifications", scene: "alarm", scene2: "ready", ms: 5000, label: "Setup  ·  5 of 7  ·  Permissions", text: "Show notifications?", sub: "So timers and finished jobs can reach you in another app", actions: ["Not now", "Allow"] },
        { g: "Setup", n: "Connections", scene: "paired", ms: 5600, label: "Setup  ·  6 of 7  ·  Connect your apps", sub: "Both are optional",
          rows: [{ text: "Browser", note: "reads your tabs", state: "now" }, { text: "Premiere Pro", note: "not installed", state: "todo" }], actions: ["Skip", "Add to Chrome"] },
        { g: "Setup", n: "Pairing the browser", scene: "handoff", ms: 5200, label: "Type this in the extension", plain: true, value: "482 913", sub: "Waiting for the browser…", actions: ["Cancel"] },
        { g: "Setup", n: "Try it", scene: "listening", ms: 5600, label: "Setup  ·  7 of 7  ·  Try something", text: "Pick one, or say your own. These run for real.",
          rows: [{ text: "What’s on my screen?", state: "pick" }, { text: "Set a timer for five minutes", state: "pick" }, { text: "Open my downloads", state: "pick" }] },
        { g: "Setup", n: "All set", scene: "complete", ms: 5200, label: "All set", text: "Hold Super + Space and talk.", sub: "Change anything later in Settings › Setup", actions: ["Open settings", "Done"] },
        { g: "Setup", n: "Finish later", scene: "ready", ms: 4600, label: "Finish later?", text: "Everything you set up so far is saved.", sub: "Nimbus will remind you once", actions: ["Keep going", "Finish later"] },
        // ---- modes: the orb is doing one thing for a while
        { g: "Modes", n: "Taking over", scene: "desktop", ms: 5200, label: "In control", text: "Nimbus is controlling your mouse and keyboard.", sub: "Esc stops it", actions: ["Stop"], hot: true },
        { g: "Modes", n: "Your turn", scene: "waiting", ms: 5600, label: "Paused. Your turn.", text: "Next action: click Export.", sub: "Enter to continue  ·  S to skip  ·  Esc to stop", actions: ["Skip", "Continue"] },
        { g: "Modes", n: "Handing back", scene: "complete", ms: 3600, label: "Done", text: "Nimbus released your mouse and keyboard." },
        { g: "Modes", n: "Dictation", scene: "userspeaking", ms: 6000, label: "Dictation  ·  typing into Notes", say: "and send the draft to Maya before lunch, comma, then book the room for three", sub: "Say “stop dictation” to end", actions: ["Stop"] },
        { g: "Modes", n: "Focus session", scene: "ready", ms: 6500, label: "Focus  ·  Deep work", text: "Notices are held until you finish.", sub: "Lo-fi playing", actions: ["Add 5 min", "End"], timer: 1500 },
        { g: "Modes", n: "Focus complete", scene: "complete", ms: 4600, label: "Focus complete  ·  25:00", text: "Three notices were held for you.", actions: ["Show them", "Another round"] },
        { g: "Modes", n: "A call started", scene: "waiting", ms: 4600, label: "You joined a call", text: "Record it?", sub: "Notes and action items when it ends", actions: ["Not now", "Record"] },
        { g: "Modes", n: "Recording a meeting", scene: "eq", ms: 5600, label: "Recording meeting", plain: true, value: "Weekly sync", sub: "2 marks  ·  everyone was told", actions: ["Mark", "Stop"], figure: "12:48" },
        { g: "Modes", n: "Meeting saved", scene: "notebook", ms: 4600, label: "Meeting saved", text: "38 minutes, 6 action items.", sub: "Notes are ready", actions: ["Open"] },
        { g: "Modes", n: "Learning your voice", scene: "userspeaking", ms: 5600, label: "Learning your voice  ·  2 of 3", text: "Read this aloud: “The harbour lights came on at dusk.”", sub: "After this I listen to you only", actions: ["Cancel"] },
        // ---- notices: said in passing, above the orb, never in the pill's place
        { g: "Notices", n: "Back online", scene: "ready", ms: 4800, eyes: true, toast: { text: "Back online", tone: "ok" } },
        { g: "Notices", n: "Something to undo", scene: "complete", scene2: "ready", ms: 4800, toast: { text: "Moved 12 files to Archive", action: "Undo" } },
        { g: "Notices", n: "Blocked an action", scene: "vault", ms: 4800, toast: { text: "Blocked an action", tone: "warn", action: "Why" } },
        { g: "Notices", n: "A notice while busy", scene: "thinking", ms: 5200, label: "Working", text: "Reading the three reports…", toast: { text: "Usage limit is close", tone: "warn", more: "+2 more waiting" } },
        { g: "Notices", n: "Updated", scene: "ota", scene2: "ready", ms: 4800, toast: { text: "Nimbus was updated", more: "to 0.9.4", action: "What’s new" } },
        { g: "Notices", n: "Notification history", scene: "notebook", ms: 6000, label: "Notifications  ·  3 unread",
          rows: [{ text: "Render finished", note: "just now", state: "now" }, { text: "Usage limit is close", note: "12 min ago", state: "now" }, { text: "Blocked an action", note: "1 h ago", state: "now" }, { text: "Nimbus was updated", note: "2 d ago", state: "done" }], actions: ["Clear all"] },
        { g: "Notices", n: "No notifications", scene: "ready", ms: 3800, label: "No notifications", text: "Things Nimbus tells you will collect here." },
        { g: "Notices", n: "A tip", scene: "learn", ms: 5200, label: "Tip", text: "After a good moment in a game, say “clip that”.", sub: "Saves the last 30 seconds", actions: ["Never show this", "Not now", "Try it"] },
        { g: "Notices", n: "Repair after an update", scene: "fault", ms: 5200, label: "After the update", text: "Something stopped working: the microphone.", sub: "One click usually fixes it", actions: ["Dismiss", "Fix"] },
        // ---- the remaining cards, one pill each
        { g: "Cards", n: "Screen timeline", scene: "notebook", ms: 6000, label: "Screen timeline  ·  yesterday afternoon",
          rows: [{ text: "Budget sheet in Excel", note: "16:20", state: "pick" }, { text: "Flight search, Lisbon", note: "16:48", state: "pick" }, { text: "Invoice from Northwind", note: "17:05", state: "pick" }], actions: ["Delete 3", "Jump"] },
        { g: "Cards", n: "Timeline: delete", scene: "vault", ms: 4600, label: "Delete 3 moments?", text: "They leave the timeline for good.", actions: ["Keep", "Delete 3"] },
        { g: "Cards", n: "What I changed", scene: "notebook", ms: 6000, label: "What I changed today", sub: "Pick one to undo it",
          rows: [{ text: "Renamed 14 photos", note: "10:12", state: "pick" }, { text: "Moved 12 files to Archive", note: "11:40", state: "pick" }, { text: "Edited hosts file", note: "13:02", state: "pick" }], actions: ["Undo all"] },
        { g: "Cards", n: "Clipped", scene: "screenshot", ms: 5200, label: "Clipped  ·  Valorant", text: "The last 30 seconds are saved.", sub: "1080p  ·  42 MB", actions: ["Delete", "Folder", "Premiere", "Open"] },
        { g: "Cards", n: "Scam check", scene: "fault", ms: 6000, label: "This looks like a scam", text: "“Your account is locked. Call this number now.”", sub: "Pressure to act fast  ·  asks for remote access", actions: ["I started it", "Tell my contact", "End session"] },
        { g: "Cards", n: "Scam guard", scene: "fault", ms: 5200, label: "Someone may be controlling this computer", text: "AnyDesk is connected from another country.", actions: ["I started it", "End session"], hot: true },
        { g: "Cards", n: "Price watch", scene: "pay", ms: 5200, label: "Wishlist  ·  Sony WH-1000XM5", plain: true, value: "₹24,990", sub: "Lowest ₹22,490  ·  highest ₹29,990  ·  down 8% this week", actions: ["Stop watching", "Open page"] },
        { g: "Cards", n: "Home", scene: "wifi", scene2: "ready", ms: 6000, label: "Home",
          rows: [{ text: "Living room lamp", note: "on  ·  60%", bar: 0.6, state: "pick" }, { text: "Desk strip", note: "off", bar: 0, state: "pick" }, { text: "Thermostat", note: "22°", bar: 0.5, state: "pick" }], actions: ["Everything off"] },
        { g: "Cards", n: "Maker helper", scene: "lens", ms: 5600, label: "Maker helper  ·  step 3 of 7", text: "Solder the red wire to pad B2.", sub: "Hold the board up when you are done", actions: ["Check with camera", "Next"] },
        { g: "Cards", n: "Reframing a video", scene: "doc-scan", ms: 5200, label: "Reframe  ·  9:16", text: "The speaker stays centred in all 14 shots.", sub: "Ready to apply", actions: ["Preview", "Save JSON", "Apply to timeline"] },
        { g: "Cards", n: "Sketch to page", scene: "doc-scan", ms: 5200, label: "Sketch to page", text: "Your sketch is a web page now.", sub: "Save to ~/Sites/landing?", actions: ["Cancel", "Open preview", "Save"] },
        { g: "Cards", n: "Premiere", scene: "paired", ms: 5600, label: "Connected to Premiere  ·  Coast · Final", sub: "3 clips selected", input: true, hint: "Ask Nimbus to edit" },
        { g: "Cards", n: "The cart changed", scene: "pay", ms: 5600, label: "The cart changed", text: "The total is not what you approved.",
          rows: [{ text: "Expected", note: "₹1,180", state: "done" }, { text: "Now", note: "₹1,640", state: "now" }], actions: ["Stop order", "Review cart"], hot: true },
        { g: "Cards", n: "Folder access", scene: "vault", ms: 5600, label: "Folder access", sub: "Working folder for this task",
          rows: [{ text: "~/Projects/coast", note: "read and write", state: "done" }, { text: "~/Downloads", note: "read", state: "done" }], actions: ["Export log", "Remove", "Add a folder"] },
        { g: "Cards", n: "Diagnose", scene: "reconnecting", ms: 5600, label: "Checking Nimbus",
          rows: [{ text: "Brain", note: "0.8 s", state: "done" }, { text: "Microphone", note: "hearing you", state: "done" }, { text: "Browser link", note: "testing…", state: "now" }, { text: "Phone", note: "", state: "todo" }], actions: ["Save debug report", "Test again"] },
        { g: "Cards", n: "Camera use", scene: "lens", ms: 5200, label: "Camera use  ·  today",
          rows: [{ text: "Posture", note: "2 h 10 min", bar: 1 }, { text: "Gestures", note: "14 min", bar: 0.11 }, { text: "Maker helper", note: "6 min", bar: 0.05 }], actions: ["Clear history"] },
        { g: "Cards", n: "Save as a skill", scene: "learn", ms: 5200, label: "Save this as a skill?", text: "“Export the weekly report”", sub: "The 6 steps I just did, ready to run again by name", actions: ["Not now", "Save"] },
        { g: "Cards", n: "Checking what it learned", scene: "learn", ms: 6000, label: "Did I get this right?",
          rows: [{ text: "Open the Reports folder", state: "done" }, { text: "Export as PDF", state: "done" }, { text: "Mail it to the team", state: "done" }], actions: ["Fix a step", "Yes, keep it"] },
        { g: "Cards", n: "A word to explain", scene: "waiting", ms: 5600, label: "What do you mean by “the usual folder”?", sub: "Tell me once and I will remember", input: true, hint: "It means…" },
        { g: "Cards", n: "Profile changed", scene: "switching", scene2: "ready", ms: 4800, toast: { text: "Profile: Editing", more: "auto, Premiere is open", action: "Change" } },
        // ---- drawn on the screen, and living on the desktop
        { g: "Screen", n: "Air draw", scene: "lens", ms: 6500, over: "airdraw", label: "Air draw", text: "Draw with your fingertip. Hold still to finish." },
        { g: "Screen", n: "Marking up the screen", scene: "ready", ms: 6500, over: "annotate", label: "Marking up", text: "Spotlight, callouts, a measure, a highlight and a blur." },
        { g: "Screen", n: "Widgets on the desktop", scene: "ready", ms: 7000, over: "widgets", eyes: true },
        // ---- access: the same pills in high contrast, and where the keyboard is
        { g: "Access", n: "High contrast", scene: "vault", ms: 5600, hc: true, label: "Permission", text: "Delete both clips for good?", sub: "8.6 GB  ·  this cannot be undone", actions: ["Deny", "Allow once"] },
        { g: "Access", n: "High contrast: a list", scene: "thinking", ms: 5600, hc: true, label: "Which one?", rows: [{ text: "Coast · Final", note: "edited today", state: "pick" }, { text: "Coast · Draft", note: "3 weeks ago", state: "pick" }], actions: ["Cancel"] },
        { g: "Access", n: "Keyboard focus", scene: "waiting", ms: 5600, focusAt: 1, label: "Reminder", text: "Call the dentist.", sub: "Tab moves the ring  ·  Enter presses it", actions: ["In an hour", "Done"] },
        { g: "Access", n: "Keyboard focus, high contrast", scene: "waiting", ms: 5600, hc: true, focusAt: 0, label: "Reminder", text: "Call the dentist.", sub: "Tab moves the ring  ·  Enter presses it", actions: ["In an hour", "Done"] },
        { g: "Access", n: "High contrast: a notice and running things", scene: "thinking", ms: 5600, hc: true, sats: true, label: "Working", text: "Reading the three reports…", toast: { text: "Usage limit is close", tone: "warn", action: "Why" } },
        { g: "Access", n: "High contrast: the menu", scene: "ready", ms: 5200, hc: true, menu: true },
        { g: "Access", n: "High contrast: widgets", scene: "ready", ms: 5600, hc: true, over: "widgets" }
    ]
    readonly property var qrSample: ["11111110010000101010101111111","10000010110101011000101000001","10111010010100101001101011101","10111010010001010101001011101","10111010111111111110001011101","10000010001010111001001000001","11111110101010101010101111111","00000000001000001111000000000","10101010000100001000100010010","10101101101111010000011001001","10001010001010100111010110111","01001100111101100011111101010","10101010000100111010010110011","10001001010000111111110111001","11010010001101010010111110111","01001100111100010111000101110","11010011000110000011110100011","01101001100011000010000110101","10011111001110100110100101011","01010101001101111111100010110","10110011111000100001111110000","00000000101010111011100010011","11111110011111010011101011011","10000010010000010010100010110","10111010100110001100111111011","10111010010100010000010001010","10111010110110100010101110001","10000010011110010011000111010","11111110111001010110110110111"]
    readonly property var now: beats[beat]
    readonly property int stepAt: now.steps ? Math.min(now.steps.length - 1, Math.floor(beatT / (now.ms / 1000) * now.steps.length)) : 0
    property real beatT: 0                // seconds into this beat
    function go(i) { beat = (i + beats.length) % beats.length; beatT = 0; fN = 0; fSum = 0; fMax = 0; fSlow = 0 }
    function env(t) { return Math.max(0, 0.42 + 0.3 * Math.sin(t * 7.3) * Math.sin(t * 2.1) + 0.18 * Math.sin(t * 13)) }

    // frame timing per state, for finding the ones that stutter (launch.py --bench FILE)
    // water: the glass shows today's count against the goal; half way through the beat one more is logged ("Had one")
    readonly property int cupsNow: now.goal ? now.cups + (beatT > now.ms / 2000 ? 1 : 0) : 0
    property int fN: 0
    property real fSum: 0
    property real fMax: 0
    property int fSlow: 0                 // frames longer than 25 ms
    FrameAnimation {
        running: !root.offline
        onTriggered: {
            if (root.beatT > 0.5) { root.fN++; root.fSum += frameTime; root.fMax = Math.max(root.fMax, frameTime); if (frameTime > 0.025) root.fSlow++ }
            root.step(Math.min(0.05, frameTime))
        }
    }
    function step(dt) {
        clock += dt
        if (!paused && !(menuOpen && !now.menu)) { beatT += dt; if (beatT * 1000 >= now.ms && !(now.input && bubble.inputBusy)) go(beat + 1) }
        bubble.paint()
        beads.step(dt)
    }

    Keys.onPressed: e => {
        if (e.key === Qt.Key_Escape) { if (menuOpen) menuOpen = false; else Qt.quit() }
        else if (e.key === Qt.Key_Comma && (e.modifiers & Qt.ControlModifier)) { paused = true; settingsOpen = true }
        else if (e.key === Qt.Key_Right) go(beat + 1)
        else if (e.key === Qt.Key_Left) go(beat - 1)
        else if (e.key === Qt.Key_Space && !now.input) paused = !paused
        else if (e.key === Qt.Key_B && !now.input) backdrop = !backdrop
        else if (e.key === Qt.Key_H && !now.input) hcKey = !hcKey
        else if (e.key === Qt.Key_W && !now.input) widgetsHidden = !widgetsHidden
        else if (e.key === Qt.Key_Tab && (now.actions || []).length) tabAt = (tabAt + 1) % now.actions.length
        else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && tabAt >= 0 && !now.input) go(beat + 1)
        else if (e.key === Qt.Key_BracketRight) orbD = Math.min(280, orbD + 16)
        else if (e.key === Qt.Key_BracketLeft) orbD = Math.max(96, orbD - 16)
        else return
        e.accepted = true
    }

    // left / right work wherever the keyboard focus is inside the window (a pill's text field used to swallow them)
    Shortcut { sequences: ["Right", "PgDown"]; enabled: !root.settingsOpen; context: Qt.WindowShortcut; onActivated: root.go(root.beat + 1) }
    Shortcut { sequences: ["Left", "PgUp"]; enabled: !root.settingsOpen; context: Qt.WindowShortcut; onActivated: root.go(root.beat - 1) }
    Rectangle { anchors.fill: parent; visible: root.backdrop || root.hc; color: root.hc ? "#000000" : "#06070b" }
    // and two arrows to click, for when the window does not have the keyboard
    Row {
        z: 10; anchors.right: parent.right; anchors.rightMargin: 24; anchors.bottom: parent.bottom; anchors.bottomMargin: 14; spacing: 6
        visible: !root.settingsOpen
        Repeater {
            model: [["‹", -1], ["›", 1]]
            Rectangle {
                required property var modelData
                width: 40; height: 32; radius: 16; color: am.containsMouse ? "#2affffff" : "#12ffffff"
                Text { anchors.centerIn: parent; text: parent.modelData[0]; color: "#ffffff"; font.pixelSize: 20 }
                MouseArea { id: am; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: { root.go(root.beat + parent.modelData[1]); root.forceActiveFocus() } }
            }
        }
    }
    // the shell's own typeface, when this machine has it
    FontLoader { id: face; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }

    StrandPill {
        id: bubble
        cx: root.ox; cy: root.oy
        r: root.orbD / 2 * (code.on ? 1.22 : beads.text.length > 4 ? 1.12 : beads.active ? 1.02 : 1)      // the strands start at the figure's edge
        Behavior on r { NumberAnimation { duration: 400; easing.type: Easing.OutCubic } }
        clock: root.clock
        tint: orb.accent
        readonly property bool inputBusy: false
        readonly property string spoken: {
            if (!root.now.say) return ""
            const w = root.now.say.split(" ")
            return w.slice(0, Math.max(1, Math.min(w.length, Math.floor(root.beatT / 0.36) + 1))).join(" ")
        }
        label: root.now.label || (root.now.input ? "Ask" : "")
        text: root.now.say ? spoken : (root.now.text || "")
        secret: root.now.secret === true
        panel: root.now.panel || ""
        placeholder: root.now.hint || "Ask Nimbus anything…"
        countdown: root.now.count ? Math.max(0, 1 - root.beatT * 1000 / root.now.ms) : -1
        rows: {
            const st = root.now.steps
            if (!st) return root.now.rows || []
            return st.map((t, i) => ({ text: t[0], state: i < root.stepAt ? "done" : i === root.stepAt ? "now" : "todo" }))
        }
        onPicked: i => root.go(root.beat + 1)
        actions: root.now.actions || []
        caps: root.now.plain !== true
        family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
        value: root.now.value || ""
        sub: (root.now.goal ? root.cupsNow + " of " + root.now.goal + " glasses today" : root.now.sub || "") + (root.now.count ? (root.now.sub ? "  ·  " : "") + root.now.count + " " + Math.ceil((root.now.ms / 1000) - root.beatT) + " s" : "")
        transport: root.now.transport || []
        progress: root.now.song ? (root.now.song[0] + root.beatT) / root.now.song[1] : -1
        input: root.now.input === true
        hc: root.hc
        focusAt: root.now.focusAt !== undefined ? root.now.focusAt : root.tabAt
        shown: root.now.input === true || text !== "" || value !== "" || rows.length > 0 || panel !== ""
        onAction: root.go(root.beat + 1)
        onSubmitted: s => root.go(root.now.secret || root.now.rows ? root.beat + 1 : 4)
    }

    Arc.ArcView {
        id: orb
        x: root.ox - width / 2; y: root.oy - height / 2
        // the orb is not always a globe: while it is a figure (numerals, the sky) the globe is gone, its beads are the figure
        opacity: beads.active || code.on || eyes.active ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: beads.active ? 420 : 620; easing.type: Easing.InOutSine } }
        hero: true
        idleFps: 60                           // the resting scenes too: at this size 30 a second reads as stutter
        orbD: root.orbD
        showTitle: false
        shade: 0
        glow: 0.55
        forceImage: root.offline
        fixedDt: root.offline ? 1 / 30 : 0
        // every step has its own animation. The short ones (a click, a note saved) play once and hand back to the
        // state they interrupted, exactly as in the real bar.
        scene: {
            if (root.now.steps) {
                const per = root.now.ms / 1000 / root.now.steps.length
                return root.beatT - root.stepAt * per < 1.0 ? root.now.steps[root.stepAt][1] : "thinking"
            }
            const sc = root.now.scene2 || root.now.scene
            const once = ({ "notebook": 1.46, "learn": 1.6, "screenshot": 1.45 })[sc]
            return once && root.beatT > once ? "ready" : sc
        }
        micLevel: scene === "userspeaking" || scene === "listening" ? root.env(root.clock) : 0
        speakLevel: scene === "speaking" || scene === "eq" ? root.env(root.clock * 0.9) : 0
        progress: Math.min(1, root.beatT * 1000 / root.now.ms)
        extra: root.now.timer ? ({ cdLeft: root.now.timer - root.beatT, cdTotal: root.now.timer, fraction: root.beatT / root.now.timer })
                              : ({ cdLeft: Math.ceil(5 * (1 - progress)), cdTotal: 5, fraction: progress, filled: Math.floor(6 * progress) })
    }
    Overlays {
        anchors.fill: parent
        kind: root.now.over || ""; t: root.beatT; ox: root.ox; oy: root.oy; hc: root.hc; widgetsHidden: root.widgetsHidden; clock: root.clock; tint: orb.accent
        family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
    }
    // take-over: an amber ring of beads turns round the orb for as long as Nimbus holds the mouse and keyboard
    Canvas {
        anchors.fill: parent
        property real k: root.now.hot ? 1 : 0
        Behavior on k { NumberAnimation { duration: 400 } }
        property real c: root.clock
        visible: k > 0.01
        onCChanged: if (visible) requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset(); g.fillStyle = "#ffb26b"
            const R = bubble.r + 13, n = 54
            for (let i = 0; i < n; i++) {
                const a = i / n * 2 * Math.PI + c * 0.5, crest = Math.pow(Math.max(0, Math.cos(a * 2 - c * 3)), 6)
                g.globalAlpha = (0.3 + 0.7 * crest) * k
                g.beginPath(); g.arc(root.ox + Math.cos(a) * R, root.oy + Math.sin(a) * R, 1.1 + 1.2 * crest, 0, 2 * Math.PI); g.fill()
            }
        }
    }
    Toast {
        anchors.fill: parent; z: 5
        cx: root.ox; cy: root.oy; r: bubble.r; tint: orb.accent; clock: root.clock
        family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
        hc: root.hc
        note: root.now.toast || null; t: Math.max(0, root.beatT - 0.5)
        onAction: root.go(root.beat + 1)
    }
    // idle: two small eyes instead of the globe. Move the pointer over the window and they follow it.
    BeadEyes {
        id: eyes
        active: root.now.eyes === true
        x: root.ox - width / 2; y: root.oy - height / 2
        orbD: root.orbD; clock: root.clock; tint: orb.accent
        asleep: root.now.asleep === true
        following: !asleep && hov.hovered && root.clock - root.lastMove < 2.5        // only while the pointer is moving about
        lookX: Math.max(-1, Math.min(1, (hov.point.position.x - root.ox) / 260))
        lookY: Math.max(-1, Math.min(1, (hov.point.position.y - root.oy) / 200))
    }
    property real lastMove: -10
    property point lastAt: Qt.point(-1, -1)
    HoverHandler {
        id: hov
        onPointChanged: {
            const p = point.position
            if (root.lastAt.x >= 0 && Math.abs(p.x - root.lastAt.x) + Math.abs(p.y - root.lastAt.y) > 2) root.lastMove = root.clock
            root.lastAt = Qt.point(p.x, p.y)
        }
    }
    // a code to scan: the orb's beads fly out into the squares of the code and settle on a pale tile, so a phone
    // camera reads it like any printed code (dark on light, with a quiet margin).
    Item {
        id: code
        readonly property bool on: root.now.qr === true
        readonly property real side: Math.round(root.orbD * 1.18)
        property real grow: on ? 1 : 0
        Behavior on grow { NumberAnimation { duration: code.on ? 1100 : 380; easing.type: Easing.InOutSine } }
        x: root.ox - side / 2; y: root.oy - side / 2; width: side; height: side
        visible: grow > 0.01
        Rectangle {
            anchors.fill: parent; radius: 22; color: "#f3f4ff"
            opacity: Math.max(0, code.grow * 2.2 - 1.2)
            scale: 0.86 + 0.14 * code.grow
        }
        Canvas {
            anchors.fill: parent
            property real g: code.grow
            onGChanged: requestPaint()
            property color glow: orb.accent
            onPaint: {
                const c = getContext("2d"); c.reset()
                const m = root.qrSample, n = m.length, pad = 16, cell = (width - 2 * pad) / n, mid = width / 2
                const settled = Math.max(0, g * 2.2 - 1.2)             // 0: loose glowing beads, 1: crisp dark squares
                c.fillStyle = settled > 0.5 ? "#0b1020" : String(glow)
                for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
                    if (m[y][x] !== "1") continue
                    const tx = pad + (x + 0.5) * cell, ty = pad + (y + 0.5) * cell
                    const far = Math.hypot(tx - mid, ty - mid) / (width * 0.7)
                    let k = Math.max(0, Math.min(1, g * 1.9 - far * 0.9)); k = 1 - Math.pow(1 - k, 3)
                    if (k <= 0) continue
                    const px = mid + (tx - mid) * k, py = mid + (ty - mid) * k
                    const half = cell / 2 * (0.45 + 0.57 * settled), rr = half * (1 - settled) + 0.6 * settled
                    c.globalAlpha = 0.35 + 0.65 * k
                    c.beginPath(); c.roundedRect(px - half, py - half, 2 * half, 2 * half, rr, rr); c.fill()
                }
            }
        }
    }
    // the player: the cover sits inside the sound ring and turns slowly, like a record. A stand-in cover is painted
    // here; the real bar would show the track's own artwork, cut to the same circle.
    Canvas {
        id: cover
        readonly property bool on: root.now.song !== undefined
        width: Math.round(root.orbD * 0.66); height: width
        x: root.ox - width / 2; y: root.oy - height / 2
        opacity: on ? 1 : 0
        scale: 0.7 + 0.3 * opacity
        visible: opacity > 0.01
        rotation: (root.clock * 9) % 360
        Behavior on opacity { NumberAnimation { duration: 520; easing.type: Easing.InOutSine } }
        onWidthChanged: requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset()
            const w = width, c = w / 2
            g.beginPath(); g.arc(c, c, c - 1, 0, 2 * Math.PI); g.clip()
            g.fillStyle = "#b3202a"; g.fillRect(0, 0, w, w)
            const blobs = [[0.3, 0.35, 0.6, "#ff7a1a"], [0.72, 0.62, 0.55, "#ffc22e"], [0.25, 0.8, 0.45, "#e0265f"], [0.8, 0.2, 0.4, "#7a1fd1"], [0.5, 0.5, 0.25, "#fff1c9"]]
            for (const b of blobs) {
                const gr = g.createRadialGradient(b[0] * w, b[1] * w, 0, b[0] * w, b[1] * w, b[2] * w)
                gr.addColorStop(0, b[3]); gr.addColorStop(1, "rgba(0,0,0,0)")
                g.fillStyle = gr; g.fillRect(0, 0, w, w)
            }
            g.fillStyle = "#0a0b10"; g.beginPath(); g.arc(c, c, w * 0.045, 0, 2 * Math.PI); g.fill()      // the spindle hole
        }
    }
    BeadForm {
        id: beads
        x: root.ox - width / 2; y: root.oy - height / 2
        orbD: root.orbD
        clock: root.clock
        tint: orb.accent
        text: {
            if (root.now.figure) return root.now.figure
            if (root.now.job) return Math.min(99, 61 + Math.floor(root.beatT / 1.2)) + "%"
            if (!root.now.timer) return ""
            const left = Math.max(0, Math.ceil(root.now.timer - root.beatT))
            return Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0")
        }
        glyph: root.now.glyph || ""
        level: root.now.goal ? root.cupsNow / root.now.goal : -1
        fraction: root.now.timer ? 1 - root.beatT / 20            // drains fast here so the track can be seen moving
                 : root.now.job ? Math.min(0.99, 0.61 + Math.floor(root.beatT / 1.2) / 100) : -1
    }
    // ---- what keeps running: satellites. The one the orb is showing right now is not doubled as a satellite.
    readonly property var running: [
        { id: "timer", kind: "timer", label: "Focus timer", total: 1500, left0: 1438, beat: "Timer" },
        { id: "music", kind: "music", label: "Heartless · WhoMadeWho", beat: "Now playing" },
        { id: "job", kind: "job", label: "Rendering Coast · Final", pct0: 0.41, beat: "A long job" },
        { id: "failed", kind: "failed", label: "Back up Projects", beat: "Could not finish" }
    ]
    Satellites {
        anchors.fill: parent
        cx: root.ox; cy: root.oy; r: root.orbD / 2 * (bubble.r / (root.orbD / 2)); tint: orb.accent; clock: root.clock
        family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
        hc: root.hc
        mirrored: bubble.side === "left"
        shown: root.now.sats !== false && !root.menuOpen && !root.settingsOpen && (root.now.sats === true || ["Working", "Answers", "Panels", "Care"].indexOf(root.now.g) >= 0)
        items: root.running.filter(x => x.beat !== root.now.n && (root.now.sats === true || x.id !== "failed"))
        onChosen: id => root.go(root.beats.findIndex(b => b.n === root.running.find(x => x.id === id).beat))
    }
    // ---- the orb's menu, and the settings window that grows out of the orb
    property bool menuOpen: now.menu === true
    property bool settingsOpen: false
    onBeatChanged: { tabAt = -1; menuOpen = Qt.binding(() => now.menu === true) }
    MouseArea { anchors.fill: parent; enabled: root.menuOpen; z: -1; onClicked: root.menuOpen = false }     // click away
    OrbMenu {
        id: orbMenu
        hc: root.hc; widgetsHidden: root.widgetsHidden
        anchors.fill: parent
        cx: root.ox; cy: root.oy; r: root.orbD / 2; tint: orb.accent; clock: root.clock
        family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
        open: root.menuOpen && !root.settingsOpen
        onChosen: id => {
            root.menuOpen = false
            if (id === "settings") { root.paused = true; root.settingsOpen = true }
            else if (id === "widgets") { root.widgetsHidden = !root.widgetsHidden; root.go(root.beats.findIndex(b => b.n === "Widgets on the desktop")) }
            else root.go(root.beats.findIndex(b => b.n === ({ quick: "Quick actions", model: "Choosing a model", jobs: "Scheduled", cost: "Usage" })[id]))
        }
    }
    Loader {
        id: settingsWin
        active: root.settingsOpen || grown > 0.01
        property real grown: root.settingsOpen ? 1 : 0
        Behavior on grown { NumberAnimation { duration: 520; easing.type: Easing.InOutCubic } }
        source: "SettingsStudy.qml"
        z: 20
        // it opens from where the orb is, and folds back into it
        x: root.ox + ((root.width - 1180) / 2 + 590 - root.ox) * grown - 590
        y: root.oy + (380 - root.oy) * grown - 380
        scale: 0.08 + 0.92 * grown; opacity: Math.min(1, grown * 1.8)
        onLoaded: { item.embedded = true; item.hc = Qt.binding(() => root.hc); item.offline = root.offline; item.closed.connect(() => { root.settingsOpen = false; root.paused = false; root.forceActiveFocus() }); item.forceActiveFocus() }
    }
    MouseArea {
        x: root.ox - root.orbD / 2; y: root.oy - root.orbD / 2; width: root.orbD; height: root.orbD
        cursorShape: drag ? Qt.ClosedHandCursor : Qt.PointingHandCursor
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        enabled: !root.settingsOpen
        property bool drag: false
        property point at
        onPressAndHold: if (!drag) { root.menuOpen = true; drag = true }
        onPressed: m => { at = mapToItem(root, m.x, m.y); drag = false; if (m.button === Qt.RightButton) { root.menuOpen = !root.menuOpen; drag = true } }
        onPositionChanged: m => {
            const p = mapToItem(root, m.x, m.y)
            if (root.menuOpen || !drag && Math.abs(p.x - at.x) + Math.abs(p.y - at.y) < 6) return
            drag = true
            root.ox = Math.max(root.orbD / 2, Math.min(root.width - root.orbD / 2, root.ox + p.x - at.x))
            root.oy = Math.max(root.orbD / 2, Math.min(root.height - root.orbD / 2, root.oy + p.y - at.y))
            at = p
        }
        onReleased: { if (!drag) { if (root.menuOpen) root.menuOpen = false; else root.go(root.beat + 1) } drag = false }
    }
    Text {
        x: 18; y: root.height - height - 14
        text: (root.beat + 1) + " / " + root.beats.length + "   " + root.now.g + ": " + root.now.n + "        click orb: next   ·   right-click or hold: menu   ·   drag orb: move   ·   ← →: step   ·   space: pause   ·   [ ]: size   ·   B: backdrop   ·   Esc: quit"
        color: "#8a90a8"; font.pixelSize: 12; opacity: 0.75
    }
}
