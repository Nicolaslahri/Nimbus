// The real controls of every Nimbus settings page, read from shell/ui/*Page.qml and their sub-files on 2026-12-20
// (labels verbatim; dynamic lists and values are samples). One entry per page: { id, n, d, rows }.
// Row kinds: h, switch, slider, choice, multi, button, value, input.
.pragma library
var pages = [
 {
  "id": "general",
  "n": "General",
  "d": "Startup, dock position, language and quitting Nimbus.",
  "rows": [
   {
    "h": "Startup and listening"
   },
   {
    "t": "Launch at login",
    "d": "Start Nimbus when you sign in to this computer.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Always listening",
    "d": "Keep the mic open so you can talk without pressing the talk key.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Hide when idle",
    "d": "Tuck the bar away after quiet seconds. It returns when you speak.",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Where things appear"
   },
   {
    "t": "Dock position",
    "d": "Running tasks, timers and cards sit here.",
    "k": "choice",
    "o": [
     "Top centre",
     "Top right",
     "Bottom right"
    ],
    "v": 0
   },
   {
    "t": "Keep timers in the dock",
    "d": "Show running timers and reminders in the dock, not as cards.",
    "k": "switch",
    "v": 1
   },
   {
    "h": "Language"
   },
   {
    "t": "Speech and replies",
    "d": "The language Nimbus listens for and answers in.",
    "k": "choice",
    "o": [
     "English"
    ],
    "v": 0
   },
   {
    "t": "Nimbus",
    "d": "App version",
    "k": "value",
    "v": "Version unknown"
   },
   {
    "t": "Quit Nimbus",
    "d": "Stops Nimbus completely, including listening",
    "k": "button",
    "b": "Quit Nimbus",
    "danger": true
   }
  ]
 },
 {
  "id": "models",
  "n": "Models and keys",
  "d": "Default model, fast routing, providers and API keys",
  "rows": [
   {
    "h": "Models and keys"
   },
   {
    "t": "Find local models",
    "d": "Looks for Ollama, LM Studio and llama.cpp on this PC",
    "k": "button",
    "b": "Find local models"
   },
   {
    "t": "Add provider",
    "d": "Opens the add form. Shown once at least one provider exists",
    "k": "button",
    "b": "Add provider"
   },
   {
    "h": "Default and fast models"
   },
   {
    "t": "Default model",
    "d": "Used for everything unless fast routing picks the lighter one",
    "k": "choice",
    "o": [
     "claude-sonnet-4-5",
     "gpt-4o-mini",
     "llama3.1:8b"
    ],
    "v": 0
   },
   {
    "t": "Fast routing",
    "d": "Simple one-step requests go to the fast model first",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Fast model",
    "d": "Used while fast routing is on. Pick one, or turn routing off",
    "k": "choice",
    "o": [
     "gpt-4o-mini",
     "llama3.1:8b"
    ],
    "v": 0
   },
   {
    "h": "Providers"
   },
   {
    "t": "Anthropic",
    "d": "2 models · key saved",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "API key",
    "d": "Saved on this PC. Nimbus never shows it again",
    "k": "button",
    "b": "Replace",
    "b2": "Remove saved key",
    "danger": true
   },
   {
    "t": "claude-sonnet-4-5",
    "d": "Vision, Tools · default model",
    "k": "button",
    "b": "Use"
   },
   {
    "t": "claude-haiku-4-5",
    "d": "Tools, Fast · fast model",
    "k": "button",
    "b": "Use"
   },
   {
    "t": "Ollama",
    "d": "1 model · running on this PC · no key needed",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "llama3.1:8b",
    "d": "Tools",
    "k": "button",
    "b": "Use"
   },
   {
    "h": "Add a provider"
   },
   {
    "t": "API format",
    "d": "Any service with an OpenAI, Anthropic or Gemini style API",
    "k": "choice",
    "o": [
     "OpenAI-compatible",
     "Anthropic-compatible",
     "Gemini"
    ],
    "v": 0
   },
   {
    "t": "Name",
    "d": "Shown on the provider card",
    "k": "input",
    "v": "My gateway"
   },
   {
    "t": "Base URL",
    "d": "Include the version path, usually ending in /v1 (Gemini: optional)",
    "k": "input",
    "v": "https://host/v1"
   },
   {
    "t": "API key",
    "d": "Write-only. It is hidden once saved. Leave empty for a local server",
    "k": "input",
    "v": "Leave empty for a local server"
   },
   {
    "t": "Model names",
    "d": "Only needed if the service has no model list",
    "k": "input",
    "v": "model-a, model-b"
   },
   {
    "t": "Form actions",
    "d": "Enabled once a name and a base URL are filled in",
    "k": "button",
    "b": "Check and add",
    "b2": "Cancel"
   }
  ]
 },
 {
  "id": "voice",
  "n": "Voice",
  "d": "Speaking voice, reading aloud and sound cues.",
  "rows": [
   {
    "h": "Speaking voice"
   },
   {
    "t": "Engine",
    "d": "Automatic picks the first one that works on this computer.",
    "k": "choice",
    "o": [
     "Automatic",
     "Piper",
     "eSpeak NG"
    ],
    "v": 0
   },
   {
    "t": "Voice",
    "d": "Try a voice before you keep it.",
    "k": "choice",
    "o": [
     "Engine default",
     "Amy (calm)",
     "Ryan (clear)"
    ],
    "v": 0
   },
   {
    "t": "Preview voice",
    "d": "Plays a sample with the chosen voice.",
    "k": "button",
    "b": "Preview"
   },
   {
    "t": "Download voices",
    "d": "Shown only when the voices are not on this PC yet.",
    "k": "button",
    "b": "Download voices (~350 MB)"
   },
   {
    "t": "Speed",
    "d": "1x is the engine's normal pace.",
    "k": "slider",
    "v": 0.33,
    "u": "1.0×"
   },
   {
    "h": "Talking back"
   },
   {
    "t": "Speak replies",
    "d": "Nimbus says its answers out loud. Off means silent replies.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Read results aloud",
    "d": "Reads cards and results as they appear. Not a screen reader.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Read selected text",
    "d": "Reads the text you have selected.",
    "k": "button",
    "b": "Read selected text"
   },
   {
    "t": "Stop",
    "d": "Stops reading aloud.",
    "k": "button",
    "b": "Stop"
   },
   {
    "h": "Sound cues"
   },
   {
    "t": "Play sound cues",
    "d": "Master switch for every cue below.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Only when listening starts and stops",
    "d": "Keeps everything else quiet. Turn off to hear all cues.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Cue volume",
    "d": "Cues stay quiet by default so they never startle you.",
    "k": "slider",
    "v": 0.3,
    "u": "30%"
   },
   {
    "h": "Test each cue"
   },
   {
    "t": "Listening starts",
    "d": "A short tick when Nimbus starts to hear you.",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Listening stops",
    "d": "A softer tick when it stops.",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Task finished",
    "d": "When a task completes.",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Needs your answer",
    "d": "When Nimbus waits for you to confirm.",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Something went wrong",
    "d": "When a task fails.",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "You took over",
    "d": "When you grab the mouse or keyboard.",
    "k": "button",
    "b": "Test"
   }
  ]
 },
 {
  "id": "audio",
  "n": "Audio",
  "d": "Microphone choice, mic test and speaker volume.",
  "rows": [
   {
    "t": "Rescan",
    "d": "Look for microphones and speakers again.",
    "k": "button",
    "b": "Rescan"
   },
   {
    "h": "Microphone"
   },
   {
    "t": "Follow the system default",
    "d": "Nimbus switches when you change your default microphone.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Microphone",
    "d": "Used when Follow the system default is off.",
    "k": "choice",
    "o": [
     "Built-in microphone  (system default)",
     "USB headset"
    ],
    "v": 0
   },
   {
    "t": "Test microphone",
    "d": "Say a sentence. The test listens for 3 seconds.",
    "k": "button",
    "b": "Test microphone"
   },
   {
    "h": "Speaker"
   },
   {
    "t": "Built-in speakers",
    "d": "Default output. Each device keeps its own volume.",
    "k": "slider",
    "v": 0.6,
    "u": "60%"
   },
   {
    "t": "USB headset",
    "d": "Each device keeps its own volume.",
    "k": "slider",
    "v": 0.4,
    "u": "40%"
   }
  ]
 },
 {
  "id": "hotkeys",
  "n": "Hotkeys",
  "d": "Global keys for the bar, push to talk and Hyprland lines",
  "rows": [
   {
    "h": "Shortcuts"
   },
   {
    "t": "Open the bar",
    "d": "Show or fold the prompt bar",
    "k": "input",
    "v": "Super+Alt+X"
   },
   {
    "t": "Push to talk",
    "d": "Tap to talk, tap again to send (or hold while speaking)",
    "k": "input",
    "v": "Super+Alt+Z"
   },
   {
    "t": "Stop the task",
    "d": "Stop what Nimbus is doing right now",
    "k": "input",
    "v": "Super+Alt+C"
   },
   {
    "t": "Repeat last request",
    "d": "Run your last request again",
    "k": "input",
    "v": "Super+Alt+R"
   },
   {
    "t": "What is this?",
    "d": "Look at the screen and explain what is on it",
    "k": "input",
    "v": "Super+Alt+A"
   },
   {
    "t": "Quick note",
    "d": "Open the bar ready to jot a note down",
    "k": "input",
    "v": "Super+Alt+N"
   },
   {
    "t": "Circle and ask",
    "d": "Drag a rectangle on the screen, then ask about it",
    "k": "input",
    "v": "Super+Alt+V"
   },
   {
    "t": "Dictation on or off",
    "d": "Type what you say into the focused field",
    "k": "input",
    "v": "Super+Alt+D"
   },
   {
    "t": "Push to dictate",
    "d": "Hold, speak, release: words are typed into the focused field",
    "k": "input",
    "v": "Super+Alt+S"
   },
   {
    "t": "Actions on the selection",
    "d": "Rewrite, translate, summarise or search the selected text",
    "k": "input",
    "v": "Super+Alt+M"
   },
   {
    "t": "Rewrite selected text",
    "d": "Proofread the selection and paste it back. Say undo that to restore",
    "k": "input",
    "v": "Super+Alt+W"
   },
   {
    "t": "Read selection aloud",
    "d": "Speak the selected text",
    "k": "input",
    "v": "Super+Alt+T"
   },
   {
    "t": "Mute or unmute listening",
    "d": "Stop Nimbus listening, or bring it back",
    "k": "input",
    "v": "Super+Alt+U"
   },
   {
    "t": "Listen to me only",
    "d": "Answer only your voice. Off until you set a key",
    "k": "input",
    "v": "Not set"
   },
   {
    "h": "Push to talk"
   },
   {
    "t": "Push to talk key",
    "d": "Turns the Push to talk key on or off",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Push to talk shortcut",
    "d": "Press Enter to record a new key combination",
    "k": "input",
    "v": "Super+Alt+Z"
   },
   {
    "t": "Push to talk mode",
    "d": "Hold to talk sends when you let go. Tap starts and stops",
    "k": "choice",
    "o": [
     "Hold to talk",
     "Tap to start and stop"
    ],
    "v": 1
   },
   {
    "t": "Key state",
    "d": "Live indicator. Shows Key down while the bound key is held",
    "k": "value",
    "v": "Key up"
   },
   {
    "t": "Hyprland lines for push to talk",
    "d": "Add these lines to hyprland.conf to keep the key after a restart",
    "k": "button",
    "b": "Copy"
   },
   {
    "h": "Hyprland config"
   },
   {
    "t": "Add to hyprland.conf",
    "d": "Nimbus writes these for you. Copy them if you keep your own config",
    "k": "button",
    "b": "Copy all"
   },
   {
    "t": "bind = SUPER ALT, x, global, nimbus:toggle",
    "d": "One line per shortcut. Copy this line",
    "k": "button",
    "b": "Copy"
   },
   {
    "t": "bind = SUPER ALT, z, global, nimbus:talk",
    "d": "One line per shortcut. Copy this line",
    "k": "button",
    "b": "Copy"
   },
   {
    "t": "bind = SUPER ALT, c, global, nimbus:stop",
    "d": "One line per shortcut. Copy this line",
    "k": "button",
    "b": "Copy"
   },
   {
    "h": "Notices"
   },
   {
    "t": "Another program already uses this combination",
    "d": "Shown when a change is refused. Offers to use the key anyway",
    "k": "button",
    "b": "Use anyway"
   },
   {
    "t": "Win-key combinations",
    "d": "Windows only. Avoided by default because Windows reserves most",
    "k": "button",
    "b": "Allow Win keys"
   }
  ]
 },
 {
  "id": "behaviour",
  "n": "Behaviour",
  "d": "How careful, chatty and nosy Nimbus is",
  "rows": [
   {
    "h": "Review pause"
   },
   {
    "t": "Hold before the final click",
    "d": "A few seconds before Nimbus sends, posts or submits",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Hold for",
    "d": "How long the pointer waits on the button",
    "k": "choice",
    "o": [
     "Off",
     "2 s",
     "3 s",
     "5 s",
     "8 s",
     "10 s"
    ],
    "v": 3
   },
   {
    "t": "Pause before",
    "d": "Which kinds of final step get the hold",
    "k": "multi",
    "o": [
     "Messages",
     "Emails",
     "Posts",
     "Forms",
     "Calendar",
     "Git",
     "Bulk deletes",
     "Commands",
     "Final order"
    ],
    "v": [
     0,
     1,
     2,
     3,
     4,
     5,
     6,
     7,
     8
    ]
   },
   {
    "t": "Move the pointer to the button",
    "d": "Rest the pointer on the button while it counts down",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Learn from my choices",
    "d": "Offer a shorter hold if you often skip it",
    "k": "switch",
    "v": 1
   },
   {
    "t": "What it learned about the hold",
    "d": "Clears the shorter-hold suggestions Nimbus worked out",
    "k": "button",
    "b": "Forget what it learned"
   },
   {
    "h": "Learning"
   },
   {
    "t": "Incognito: stop learning",
    "d": "Nimbus keeps working but remembers nothing new until you turn this off",
    "k": "switch",
    "v": 0
   },
   {
    "h": "How much Nimbus says"
   },
   {
    "t": "Feedback",
    "d": "How much Nimbus narrates; failures, questions and stops always show",
    "k": "choice",
    "o": [
     "Quiet",
     "Normal",
     "Detailed"
    ],
    "v": 1
   },
   {
    "t": "Quiet mode",
    "d": "Show Nimbus as muted while you work",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Control and safety"
   },
   {
    "t": "Step by step",
    "d": "Nimbus waits for your go-ahead before each action of a task",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Confirm before running commands",
    "d": "Off: asks only about risky commands, like installs and deletes",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Spending limits"
   },
   {
    "t": "Per order",
    "d": "Rupees; stops one order going over this amount",
    "k": "input",
    "v": "1000"
   },
   {
    "t": "Per day",
    "d": "Rupees; stops one day going over this amount",
    "k": "input",
    "v": "3000"
   },
   {
    "t": "Save limits",
    "d": "Nimbus still asks before every payment",
    "k": "button",
    "b": "Save limits"
   },
   {
    "h": "Updates and games"
   },
   {
    "t": "Update Nimbus automatically",
    "d": "Check every hour and install when idle",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Game mode",
    "d": "Mute notifications and pause background work while you play",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Switch game mode on by itself",
    "d": "Notices when a game or recorder starts and switches back when it ends",
    "k": "switch",
    "v": 1
   },
   {
    "h": "Break and water reminders"
   },
   {
    "t": "Remind me to take breaks",
    "d": "Only counts time you are actually working",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Eye breaks",
    "d": "Look at something far away for 20 seconds",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Eye breaks: how often",
    "d": "Reminder gap",
    "k": "choice",
    "o": [
     "10 minutes",
     "15 minutes",
     "20 minutes",
     "30 minutes",
     "45 minutes",
     "60 minutes"
    ],
    "v": 2
   },
   {
    "t": "Stretch and posture",
    "d": "Stand up and roll your shoulders",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Stretch and posture: how often",
    "d": "Reminder gap",
    "k": "choice",
    "o": [
     "20 minutes",
     "30 minutes",
     "45 minutes",
     "60 minutes",
     "90 minutes",
     "120 minutes"
    ],
    "v": 2
   },
   {
    "t": "Water",
    "d": "A glass of water now and then",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Water: how often",
    "d": "Reminder gap",
    "k": "choice",
    "o": [
     "30 minutes",
     "45 minutes",
     "60 minutes",
     "90 minutes",
     "120 minutes"
    ],
    "v": 2
   },
   {
    "t": "Daily water goal",
    "d": "Reminders stop for the day once this is logged",
    "k": "choice",
    "o": [
     "1 L (4 glasses)",
     "1.5 L (6 glasses)",
     "2 L (8 glasses)",
     "2.5 L (10 glasses)",
     "3 L (12 glasses)",
     "3.5 L (14 glasses)",
     "4 L (16 glasses)"
    ],
    "v": 2
   },
   {
    "t": "Quiet hours",
    "d": "No break or water reminders in this window; can run past midnight",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Quiet hours start",
    "d": "24-hour time, like 22:00",
    "k": "input",
    "v": "22:00"
   },
   {
    "t": "Quiet hours end",
    "d": "24-hour time, like 08:00",
    "k": "input",
    "v": "08:00"
   },
   {
    "t": "Also show a desktop notification",
    "d": "Not just a card in the bar",
    "k": "switch",
    "v": 1
   },
   {
    "h": "No internet"
   },
   {
    "t": "Offline fallback",
    "d": "Automatic switches to a model on this PC when the internet goes",
    "k": "choice",
    "o": [
     "Automatic",
     "Always offline",
     "Never"
    ],
    "v": 0
   }
  ]
 },
 {
  "id": "integrations",
  "n": "Integrations",
  "d": "MCP servers, REST connectors, services and the browser pairing",
  "rows": [
   {
    "h": "MCP servers"
   },
   {
    "t": "Import from Claude",
    "d": "Nimbus can use every tool below. Switch one off to hide it",
    "k": "button",
    "b": "Import from Claude"
   },
   {
    "t": "Add server",
    "d": "Opens the add form. Ctrl+N works on this tab",
    "k": "button",
    "b": "Add server"
   },
   {
    "t": "github",
    "d": "Program on this PC · 2 tools",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Secrets kept privately",
    "d": "Values are write-only and never shown again",
    "k": "value",
    "v": "GITHUB_TOKEN"
   },
   {
    "t": "Tools",
    "d": "Enable or disable all tools of github",
    "k": "button",
    "b": "Enable all",
    "b2": "Disable all"
   },
   {
    "t": "search_repositories",
    "d": "Search GitHub repositories · Read only",
    "k": "switch",
    "v": 1
   },
   {
    "t": "create_issue",
    "d": "Open a new issue · Can change things",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Test",
    "d": "Starts github and refreshes its tool list",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Remove",
    "d": "Removes github. Its saved secrets are deleted",
    "k": "button",
    "b": "Remove",
    "danger": true
   },
   {
    "t": "notes",
    "d": "Web address · 1 tool",
    "k": "switch",
    "v": 1
   },
   {
    "t": "read_note",
    "d": "Read a note by its title · Read only",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Test",
    "d": "Starts notes and refreshes its tool list",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Remove",
    "d": "Removes notes. Its saved secrets are deleted",
    "k": "button",
    "b": "Remove",
    "danger": true
   },
   {
    "h": "Add an MCP server"
   },
   {
    "t": "How does it run?",
    "d": "Nimbus starts the program and talks to it directly",
    "k": "choice",
    "o": [
     "Program on this PC",
     "Web address"
    ],
    "v": 0
   },
   {
    "t": "Name",
    "d": "Short name for its tools. Letters, numbers, dash, underscore",
    "k": "input",
    "v": "github"
   },
   {
    "t": "Command",
    "d": "Program on this PC. Required for Program on this PC",
    "k": "input",
    "v": "npx"
   },
   {
    "t": "Arguments",
    "d": "Separated by spaces",
    "k": "input",
    "v": "-y @modelcontextprotocol/server-github"
   },
   {
    "t": "Variable 1",
    "d": "Environment variable name. Values are write-only",
    "k": "input",
    "v": "GITHUB_TOKEN"
   },
   {
    "t": "Value 1",
    "d": "Masked while typing. Never shown again after saving",
    "k": "input",
    "v": ""
   },
   {
    "t": "Add variable",
    "d": "Adds another environment variable row",
    "k": "button",
    "b": "Add variable"
   },
   {
    "t": "Address",
    "d": "Web address only. Must start with http:// or https://",
    "k": "input",
    "v": "https://example.com/mcp"
   },
   {
    "t": "Header 1",
    "d": "Web address only. For keys and tokens. Values are write-only",
    "k": "input",
    "v": "Authorization"
   },
   {
    "t": "Value 2",
    "d": "Web address only. Masked while typing",
    "k": "input",
    "v": ""
   },
   {
    "t": "Add header",
    "d": "Web address only. Adds another header row",
    "k": "button",
    "b": "Add header"
   },
   {
    "t": "Server form",
    "d": "Enabled once the name and command or address are filled in",
    "k": "button",
    "b": "Add and test",
    "b2": "Cancel"
   },
   {
    "h": "REST connectors"
   },
   {
    "t": "Add connector",
    "d": "Opens the connector form. Ctrl+N works on this tab",
    "k": "button",
    "b": "Add connector"
   },
   {
    "t": "Shop API",
    "d": "https://api.example.com · API key · 2 operations, 1 can change data",
    "k": "value",
    "v": "Key saved"
   },
   {
    "t": "Send key in",
    "d": "Header or query parameter",
    "k": "choice",
    "o": [
     "Header",
     "Query"
    ],
    "v": 0
   },
   {
    "t": "Header name",
    "d": "Name of the header that carries the key",
    "k": "input",
    "v": "X-Api-Key"
   },
   {
    "t": "API key",
    "d": "Saved on this PC. Nimbus never shows it again",
    "k": "button",
    "b": "Replace",
    "b2": "Remove saved key",
    "danger": true
   },
   {
    "t": "Save credentials",
    "d": "Shown when a key is missing or being replaced",
    "k": "button",
    "b": "Save credentials"
   },
   {
    "t": "Test",
    "d": "Calls Shop API with the saved credentials",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Remove",
    "d": "Deletes Shop API and its saved credentials",
    "k": "button",
    "b": "Remove",
    "danger": true
   },
   {
    "t": "Weather API",
    "d": "https://api.example.org · 3 operations · no sign-in",
    "k": "value",
    "v": "Not tested yet"
   },
   {
    "t": "No credentials needed",
    "d": "Requests are sent as they are",
    "k": "value",
    "v": "No sign-in"
   },
   {
    "t": "Test",
    "d": "Calls Weather API to check that it works",
    "k": "button",
    "b": "Test"
   },
   {
    "t": "Remove",
    "d": "Deletes Weather API",
    "k": "button",
    "b": "Remove",
    "danger": true
   },
   {
    "h": "Add a REST connector"
   },
   {
    "t": "OpenAPI address or spec",
    "d": "Link to the spec, the spec itself (JSON/YAML), or a curl command",
    "k": "input",
    "v": "https://api.example.com/openapi.json"
   },
   {
    "t": "Name (optional)",
    "d": "Taken from the spec when empty",
    "k": "input",
    "v": "shop"
   },
   {
    "t": "Base address (optional)",
    "d": "Only if the spec does not say",
    "k": "input",
    "v": "https://api.example.com"
   },
   {
    "t": "Sign-in method",
    "d": "How Nimbus signs in to this service",
    "k": "choice",
    "o": [
     "None",
     "API key",
     "Bearer token",
     "Username and password",
     "OAuth client credentials",
     "Login form"
    ],
    "v": 1
   },
   {
    "t": "Send key in",
    "d": "Where the API key goes",
    "k": "choice",
    "o": [
     "Header",
     "Query"
    ],
    "v": 0
   },
   {
    "t": "Header name",
    "d": "Header or query parameter name for the key",
    "k": "input",
    "v": "X-Api-Key"
   },
   {
    "t": "API key",
    "d": "Write-only. Nimbus stores it privately",
    "k": "input",
    "v": ""
   },
   {
    "t": "Connector form",
    "d": "Enabled once the spec and sign-in details are filled in",
    "k": "button",
    "b": "Add connector",
    "b2": "Cancel"
   },
   {
    "h": "Services"
   },
   {
    "t": "Home Assistant",
    "d": "Control lights, switches and scenes. Create the token in your profile",
    "k": "button",
    "b": "Save",
    "b2": "Test"
   },
   {
    "t": "Server address",
    "d": "Home Assistant",
    "k": "input",
    "v": "http://homeassistant.local:8123"
   },
   {
    "t": "Long-lived access token",
    "d": "Home Assistant. Saved on this PC, never shown again",
    "k": "button",
    "b": "Replace",
    "b2": "Remove saved key",
    "danger": true
   },
   {
    "t": "Disconnect",
    "d": "Home Assistant. Forgets the address and the saved token",
    "k": "button",
    "b": "Disconnect",
    "danger": true
   },
   {
    "t": "Jellyfin",
    "d": "Search and play from your library. Create the key under API keys",
    "k": "button",
    "b": "Connect"
   },
   {
    "t": "Server address",
    "d": "Jellyfin. Enter the address before connecting",
    "k": "input",
    "v": "http://192.168.0.62:8096"
   },
   {
    "t": "API key",
    "d": "Jellyfin. Write-only, stored privately",
    "k": "input",
    "v": ""
   },
   {
    "t": "Plex",
    "d": "Search and play from your Plex server",
    "k": "button",
    "b": "Connect"
   },
   {
    "t": "Server address",
    "d": "Plex. Enter the address before connecting",
    "k": "input",
    "v": "http://192.168.0.62:32400"
   },
   {
    "t": "Plex token",
    "d": "Plex. Write-only, stored privately",
    "k": "input",
    "v": ""
   },
   {
    "h": "Browser"
   },
   {
    "t": "Browser extension",
    "d": "Pairs the Nimbus extension with this computer. The code stays here",
    "k": "value",
    "v": "Not connected"
   },
   {
    "t": "Show pairing code",
    "d": "Asked for on demand. Hidden again with Hide",
    "k": "button",
    "b": "Show pairing code"
   },
   {
    "t": "Pairing code",
    "d": "Type this code into the extension once",
    "k": "value",
    "v": "K7Q2-M9XF-4TRA"
   },
   {
    "t": "Copy code",
    "d": "Copies the pairing code to the clipboard",
    "k": "button",
    "b": "Copy",
    "b2": "Hide"
   },
   {
    "t": "Forget pairing",
    "d": "Makes a new code. Every paired browser has to pair again",
    "k": "button",
    "b": "Forget pairing",
    "danger": true
   }
  ]
 },
 {
  "id": "phone",
  "n": "Phone",
  "d": "Pair phones to Nimbus, and an optional no-app quick task page.",
  "rows": [
   {
    "h": "Nimbus on your phone"
   },
   {
    "t": "Allow phones to connect",
    "d": "Off by default. Turning it off disconnects every phone at once.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Allow phones on my home Wi-Fi",
    "d": "Otherwise only this computer and your Tailscale network can connect.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Notify my phone",
    "d": "A message when a long task finishes or Nimbus needs you.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Let a phone ask to watch my screen",
    "d": "Asks you each time, and a light shows on the bar while it runs.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Pairing request",
    "d": "Approve only if the phone shows the same letters and numbers.",
    "k": "button",
    "b": "Approve",
    "b2": "Decline"
   },
   {
    "h": "Paired phones"
   },
   {
    "t": "Paired phones (2 of 5)",
    "d": "Forget a phone first, or finish the pairing that is open",
    "k": "button",
    "b": "Pair a phone"
   },
   {
    "t": "Pixel 8",
    "d": "Connected now · Android",
    "k": "button",
    "b": "Forget",
    "danger": true
   },
   {
    "t": "iPhone 15",
    "d": "3 hours ago · iOS",
    "k": "button",
    "b": "Forget",
    "danger": true
   },
   {
    "t": "Forget all phones",
    "d": "Disconnects every paired phone and stops their keys",
    "k": "button",
    "b": "Forget all phones",
    "danger": true
   },
   {
    "h": "Quick task page"
   },
   {
    "t": "Allow the task page",
    "d": "Off by default. Listens only on your Tailscale or home network.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Pair the task page",
    "d": "Open the page on the phone and enter the one-time code",
    "k": "button",
    "b": "Pair a phone"
   },
   {
    "t": "Phones on the task page (2)",
    "d": "Phones that can send tasks",
    "k": "value",
    "v": "2"
   },
   {
    "t": "Galaxy S24",
    "d": "Last seen 2 hours ago",
    "k": "button",
    "b": "Forget",
    "danger": true
   },
   {
    "t": "Redmi Note",
    "d": "Last seen 1 day ago",
    "k": "button",
    "b": "Forget",
    "danger": true
   }
  ]
 },
 {
  "id": "wallet",
  "n": "Wallet",
  "d": "Logins, cards, UPI IDs and addresses behind your master password",
  "rows": [
   {
    "h": "Wallet"
   },
   {
    "t": "Lock now",
    "d": "Locks the wallet, same as Ctrl+Alt+L",
    "k": "button",
    "b": "Lock now"
   },
   {
    "t": "Set up",
    "d": "Shown only before the wallet exists",
    "k": "button",
    "b": "Set up"
   },
   {
    "h": "Unlock (when locked)"
   },
   {
    "t": "Master password",
    "d": "Type it to use saved logins and cards",
    "k": "input",
    "v": "Master password"
   },
   {
    "t": "Unlock",
    "d": "Unlocks the wallet with the master password",
    "k": "button",
    "b": "Unlock"
   },
   {
    "h": "Setup (first time)"
   },
   {
    "t": "Where secrets live",
    "d": "Built in, or a password manager you already use",
    "k": "choice",
    "o": [
     "Nimbus vault",
     "Bitwarden",
     "KeePassXC",
     "1Password"
    ],
    "v": 0
   },
   {
    "t": "Unlock with",
    "d": "Master password is recommended",
    "k": "choice",
    "o": [
     "Master password",
     "Unlock with this computer's login"
    ],
    "v": 0
   },
   {
    "t": "Master password",
    "d": "At least 12 characters, typed twice",
    "k": "input",
    "v": "Choose a master password, at least 12 characters"
   },
   {
    "t": "Store card CVV",
    "d": "Off is safer: Nimbus asks you each time",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Finish setup",
    "d": "Last step of the wizard",
    "k": "button",
    "b": "Finish",
    "b2": "Back"
   },
   {
    "h": "Items"
   },
   {
    "t": "Add an item",
    "d": "Opens the add form below",
    "k": "button",
    "b": "Add an item",
    "b2": "Cancel"
   },
   {
    "t": "Blinkit",
    "d": "login:blinkit  ·  https://www.blinkit.com",
    "k": "button",
    "b": "Delete",
    "danger": true
   },
   {
    "t": "HDFC card",
    "d": "card:hdfc",
    "k": "button",
    "b": "Delete",
    "danger": true
   },
   {
    "t": "Home",
    "d": "addr:home",
    "k": "button",
    "b": "Delete",
    "danger": true
   },
   {
    "t": "name@bank",
    "d": "upi:personal",
    "k": "button",
    "b": "Delete",
    "danger": true
   },
   {
    "h": "Add to the wallet"
   },
   {
    "t": "What are you adding?",
    "d": "Kind of item to save",
    "k": "choice",
    "o": [
     "Login",
     "Card",
     "UPI ID",
     "Address"
    ],
    "v": 0
   },
   {
    "t": "Name",
    "d": "Short name, like Blinkit or Home",
    "k": "input",
    "v": "Blinkit"
   },
   {
    "t": "Username or email",
    "d": "Login only",
    "k": "input",
    "v": "Username or email"
   },
   {
    "t": "Password",
    "d": "Login only; stored in the wallet, never sent to the model",
    "k": "input",
    "v": "Password"
   },
   {
    "t": "Site address (optional)",
    "d": "Login only; Nimbus fills it on this site only",
    "k": "input",
    "v": "https://www.blinkit.com"
   },
   {
    "t": "Card number",
    "d": "Card only",
    "k": "input",
    "v": "Card number"
   },
   {
    "t": "Expiry",
    "d": "Card only; looks like 08/29",
    "k": "input",
    "v": "08/29"
   },
   {
    "t": "Name on card",
    "d": "Card only",
    "k": "input",
    "v": "Name on card"
   },
   {
    "t": "CVV (stored because you turned that on under Limits)",
    "d": "Card only; shown when Store card CVV is on",
    "k": "input",
    "v": "CVV"
   },
   {
    "t": "UPI ID",
    "d": "UPI only; looks like name@bank",
    "k": "input",
    "v": "name@bank"
   },
   {
    "t": "Full name",
    "d": "Address only",
    "k": "input",
    "v": "Full name"
   },
   {
    "t": "Address line 1",
    "d": "Address only; required",
    "k": "input",
    "v": "Address line 1"
   },
   {
    "t": "Address line 2",
    "d": "Address only",
    "k": "input",
    "v": "Address line 2"
   },
   {
    "t": "City",
    "d": "Address only",
    "k": "input",
    "v": "City"
   },
   {
    "t": "State",
    "d": "Address only",
    "k": "input",
    "v": "State"
   },
   {
    "t": "PIN code",
    "d": "Address only",
    "k": "input",
    "v": "PIN code"
   },
   {
    "t": "Phone",
    "d": "Address only",
    "k": "input",
    "v": "Phone"
   },
   {
    "t": "Save to wallet",
    "d": "Clears the typed values from this page once sent",
    "k": "button",
    "b": "Save to wallet",
    "b2": "Cancel"
   },
   {
    "h": "Limits"
   },
   {
    "t": "Limit per order (₹)",
    "d": "Above this, an order needs an extra confirmation",
    "k": "input",
    "v": "1000"
   },
   {
    "t": "Limit per day (₹)",
    "d": "Counts orders that were placed today",
    "k": "input",
    "v": "3000"
   },
   {
    "t": "Lock after idle (minutes)",
    "d": "Also locks when the screen locks or the computer sleeps",
    "k": "input",
    "v": "5"
   },
   {
    "t": "Shops Nimbus may order from",
    "d": "Shop address, like https://www.blinkit.com",
    "k": "input",
    "v": "https://www.blinkit.com"
   },
   {
    "t": "Add shop",
    "d": "Adds the shop address above to the allow-list",
    "k": "button",
    "b": "Add"
   },
   {
    "t": "https://www.blinkit.com",
    "d": "Allowed shop",
    "k": "button",
    "b": "Remove"
   },
   {
    "t": "https://www.bigbasket.com",
    "d": "Allowed shop",
    "k": "button",
    "b": "Remove"
   },
   {
    "t": "Store card CVV",
    "d": "Saves the 3 or 4 digits inside the wallet",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Approve payments from my phone",
    "d": "Off means paying can only be approved on this computer",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Save limits",
    "d": "Saves limits, auto-lock and shop list",
    "k": "button",
    "b": "Save",
    "b2": "Reset"
   },
   {
    "h": "Audit"
   },
   {
    "t": "Audit log",
    "d": "Every fill and order, newest first; no secrets in it",
    "k": "value",
    "v": "Log intact, 3 entries"
   },
   {
    "t": "Refresh audit",
    "d": "Reloads the log",
    "k": "button",
    "b": "Refresh"
   },
   {
    "t": "Filled",
    "d": "login:blinkit  ·  https://www.blinkit.com  ·  ok",
    "k": "value",
    "v": "12 Dec, 10:14"
   },
   {
    "t": "Unlocked",
    "d": "Wallet unlocked",
    "k": "value",
    "v": "12 Dec, 10:12"
   },
   {
    "t": "Order result",
    "d": "Order placed",
    "k": "value",
    "v": "11 Dec, 19:40"
   },
   {
    "h": "Forget all"
   },
   {
    "t": "Forget all",
    "d": "Erases every saved login, card, UPI ID and address",
    "k": "button",
    "b": "Forget all",
    "danger": true
   },
   {
    "t": "Type FORGET ALL",
    "d": "Erase is enabled only when this reads FORGET ALL",
    "k": "input",
    "v": "Type FORGET ALL"
   },
   {
    "t": "Erase everything",
    "d": "Confirms the erase",
    "k": "button",
    "b": "Erase everything",
    "b2": "Keep my data",
    "danger": true
   }
  ]
 },
 {
  "id": "meetings",
  "n": "Meetings",
  "d": "Record and transcribe meeting notes on this computer, plus options.",
  "rows": [
   {
    "h": "Meeting notes"
   },
   {
    "t": "What is it",
    "d": "Kind of meeting, shown before you start",
    "k": "choice",
    "o": [
     "Meeting",
     "Lecture",
     "Call"
    ],
    "v": 0
   },
   {
    "t": "Title (optional)",
    "d": "Used for the folder name",
    "k": "input",
    "v": "For example: Physics 101"
   },
   {
    "t": "Start meeting notes",
    "d": "Records your microphone and this computer's sound",
    "k": "button",
    "b": "Start meeting notes",
    "b2": "Stop and save"
   },
   {
    "t": "Mark note",
    "d": "Bookmarks this moment while recording",
    "k": "input",
    "v": "Note for this mark (optional)"
   },
   {
    "t": "Add mark",
    "d": "Bookmark the current moment of the recording",
    "k": "button",
    "b": "Add mark"
   },
   {
    "h": "Last recording"
   },
   {
    "t": "12 lines · 1 mark · 0:04:10",
    "d": "Folder of the last recording",
    "k": "button",
    "b": "Open folder"
   },
   {
    "h": "Options"
   },
   {
    "t": "Folder for the notes",
    "d": "Leave empty for the default folder",
    "k": "input",
    "v": "Default folder"
   },
   {
    "t": "Microphone",
    "d": "Input device to record instead of the system default",
    "k": "input",
    "v": "System default"
   },
   {
    "t": "Keep the audio",
    "d": "Save the recorded sound next to the transcript. Off by default.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Offer to record when a call starts",
    "d": "Nimbus asks first. It never starts recording by itself.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Open meetings folder",
    "d": "Opens the folder where notes are kept",
    "k": "button",
    "b": "Open meetings folder"
   }
  ]
 },
 {
  "id": "learned",
  "n": "Learned",
  "d": "What Nimbus learned: review, edit, forget and replay macros",
  "rows": [
   {
    "h": "How Nimbus learns"
   },
   {
    "t": "How Nimbus learns",
    "d": "Every new item waits in Review for your approval",
    "k": "choice",
    "o": [
     "Learn automatically",
     "Ask before saving",
     "Observe only",
     "Off"
    ],
    "v": 1
   },
   {
    "h": "Learned"
   },
   {
    "t": "Filter by type",
    "d": "Shows only this kind of item",
    "k": "choice",
    "o": [
     "All",
     "Facts",
     "Rules",
     "Skills",
     "Lessons",
     "Concepts",
     "Notes"
    ],
    "v": 0
   },
   {
    "t": "Filter by status",
    "d": "Shows only items at this stage",
    "k": "choice",
    "o": [
     "All",
     "Quarantined",
     "Candidate",
     "On trial",
     "Active",
     "Suspect"
    ],
    "v": 0
   },
   {
    "t": "Uses Hinglish when I do",
    "d": "Rule · Active · trust 82%",
    "k": "button",
    "b": "Edit",
    "b2": "Forget"
   },
   {
    "t": "Blinkit reorder sits under the cart",
    "d": "Skill · On trial · trust 60%",
    "k": "button",
    "b": "Edit",
    "b2": "Forget"
   },
   {
    "t": "Mum's birthday is in March",
    "d": "Fact · Candidate · trust 40%",
    "k": "button",
    "b": "Edit",
    "b2": "Forget"
   },
   {
    "t": "Show more",
    "d": "Appears when there are more items than fit on the page",
    "k": "button",
    "b": "Show 30 more"
   },
   {
    "t": "Forget everything",
    "d": "Wipes all learned items; macros are kept. Cannot be undone",
    "k": "button",
    "b": "Forget all…",
    "danger": true
   },
   {
    "h": "Review"
   },
   {
    "t": "Lunch order is usually biryani",
    "d": "Candidate · confidence 64%. Edit is also on this row",
    "k": "button",
    "b": "Approve",
    "b2": "Reject"
   },
   {
    "t": "Reply to clients in Hindi",
    "d": "Quarantined · confidence 35%",
    "k": "button",
    "b": "Approve",
    "b2": "Reject"
   },
   {
    "h": "Macros"
   },
   {
    "t": "Invoice run",
    "d": "4 steps  ·  last run 14 Dec",
    "k": "button",
    "b": "Run",
    "b2": "Delete",
    "danger": true
   },
   {
    "t": "Macro name",
    "d": "Shown while renaming a macro (F2)",
    "k": "input",
    "v": "Name"
   },
   {
    "t": "Rename macro",
    "d": "Saves the new name or cancels",
    "k": "button",
    "b": "Save",
    "b2": "Cancel"
   }
  ]
 },
 {
  "id": "widgets",
  "n": "Widgets",
  "d": "Desktop widget gallery, the desktop layer and sticky notes.",
  "rows": [
   {
    "h": "On your desktop"
   },
   {
    "t": "Show widgets on the desktop",
    "d": "Widgets and pinned notes sit above your wallpaper",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Arrange with keyboard",
    "d": "Arrow keys move a widget. Alt and arrow keys resize it.",
    "k": "button",
    "b": "Arrange with keyboard"
   },
   {
    "h": "Gallery"
   },
   {
    "t": "Clock",
    "d": "Time and date at a glance.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Weather",
    "d": "Temperature and outlook.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Exchange rate",
    "d": "Dollar to rupee, updated hourly.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Focus timer",
    "d": "Work and break intervals.",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Sticky notes"
   },
   {
    "t": "New sticky note",
    "d": "Adds an empty note you can edit in place",
    "k": "button",
    "b": "New sticky note"
   },
   {
    "t": "Groceries",
    "d": "Pinned to the desktop · yellow",
    "k": "button",
    "b": "Delete",
    "danger": true
   },
   {
    "t": "Call the bank",
    "d": "Kept here, not pinned · blue",
    "k": "button",
    "b": "Delete",
    "danger": true
   }
  ]
 },
 {
  "id": "profiles",
  "n": "Profiles",
  "d": "Switch profiles and edit what each one changes",
  "rows": [
   {
    "h": "Profiles"
   },
   {
    "t": "Switch automatically",
    "d": "Changes profile when a game, streaming app or editor opens",
    "k": "switch",
    "v": 0
   },
   {
    "t": "New profile",
    "d": "Creates a profile that only lists what it changes",
    "k": "button",
    "b": "New profile"
   },
   {
    "t": "Default",
    "d": "Built in  ·  In use  ·  your normal settings",
    "k": "button",
    "b": "Use now"
   },
   {
    "t": "Gaming",
    "d": "Push to talk  ·  Do not disturb",
    "k": "button",
    "b": "Use now"
   },
   {
    "t": "Meetings",
    "d": "Always listening  ·  Same as default otherwise",
    "k": "button",
    "b": "Use now"
   },
   {
    "h": "Edit profile: Gaming"
   },
   {
    "t": "Name",
    "d": "Up to 24 characters; must be unique",
    "k": "input",
    "v": "Gaming"
   },
   {
    "t": "Duplicate profile",
    "d": "Copies this profile",
    "k": "button",
    "b": "Duplicate"
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Model",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Model",
    "d": "The model Nimbus thinks with while this profile is in use",
    "k": "choice",
    "o": [
     "Fast",
     "Balanced",
     "Thinking"
    ],
    "v": 1
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Listening",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Listening",
    "d": "When Nimbus listens for you",
    "k": "choice",
    "o": [
     "Push to talk",
     "Always listening"
    ],
    "v": 0
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Do not disturb",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Do not disturb",
    "d": "Mute system notifications while this profile is in use",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Hide widgets",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Hide widgets",
    "d": "Quiet cards of these kinds stay hidden; answers and timers always show",
    "k": "multi",
    "o": [
     "Media",
     "Weather",
     "System",
     "Reminders",
     "News"
    ],
    "v": [
     0,
     2
    ]
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Hotkeys",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Show or hide the bar",
    "d": "Hotkey, on in this profile",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Push to talk",
    "d": "Hotkey, on in this profile",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Stop",
    "d": "Hotkey, on in this profile",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Allowed actions",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Allowed actions",
    "d": "What Nimbus may do on its own; anything off always asks or is refused",
    "k": "multi",
    "o": [
     "Files",
     "Apps",
     "Browser",
     "Terminal",
     "Mouse and keyboard",
     "Messages"
    ],
    "v": [
     0,
     1,
     2,
     5
    ]
   },
   {
    "t": "Custom",
    "d": "Overrides the default for Accent",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Accent",
    "d": "A shade of your own accent, to tell profiles apart",
    "k": "choice",
    "o": [
     "Your accent",
     "Shade 2 of 6",
     "Shade 3 of 6",
     "Shade 4 of 6",
     "Shade 5 of 6",
     "Shade 6 of 6"
    ],
    "v": 0
   },
   {
    "t": "Save profile",
    "d": "Enabled only when there are unsaved changes and the name is valid",
    "k": "button",
    "b": "Save",
    "b2": "Revert"
   },
   {
    "t": "Delete profile",
    "d": "Default cannot be deleted; if in use, Nimbus goes back to default",
    "k": "button",
    "b": "Delete",
    "danger": true
   }
  ]
 },
 {
  "id": "appearance",
  "n": "Appearance",
  "d": "Orb, theme, accent, text size, motion, name and accessibility",
  "rows": [
   {
    "h": "Follow system"
   },
   {
    "t": "Follow system",
    "d": "Puts theme, accent, text size, motion and corners back to system",
    "k": "button",
    "b": "Follow system"
   },
   {
    "h": "The orb"
   },
   {
    "t": "Orb size",
    "d": "The orb on screen resizes as you drag",
    "k": "slider",
    "v": 0.4,
    "u": "112 px"
   },
   {
    "t": "Where it rests",
    "d": "Drag the orb anywhere; this is where it goes back to",
    "k": "choice",
    "o": [
     "Where I put it",
     "Bottom",
     "Bottom left",
     "Bottom right",
     "Top"
    ],
    "v": 0
   },
   {
    "t": "Where pills open",
    "d": "Auto picks the side with the most room",
    "k": "choice",
    "o": [
     "Auto",
     "Right",
     "Left",
     "Above",
     "Below"
    ],
    "v": 0
   },
   {
    "t": "Eyes when idle",
    "d": "The orb rests as two small eyes that look around",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Running things beside the orb",
    "d": "Timers, music and long jobs ride next to it",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Adapt to the wallpaper",
    "d": "A faint shade behind the orb keeps it readable on bright wallpapers",
    "k": "switch",
    "v": 1
   },
   {
    "h": "Colour scheme"
   },
   {
    "t": "Theme",
    "d": "Follows your system, which is dark right now",
    "k": "choice",
    "o": [
     "Auto",
     "Dark",
     "Light",
     "High contrast"
    ],
    "v": 0
   },
   {
    "h": "Accent colour"
   },
   {
    "t": "Accent source",
    "d": "Used only for what is selected, live or in progress",
    "k": "choice",
    "o": [
     "System",
     "theme.json",
     "Pick a colour"
    ],
    "v": 0
   },
   {
    "t": "Taken from your system",
    "d": "Shown when the accent source is System",
    "k": "value",
    "v": "#3b82f6"
   },
   {
    "t": "Theme file",
    "d": "Read-only; edit it, or let matugen or pywal write it",
    "k": "value",
    "v": "~/.config/nimbus/theme.json"
   },
   {
    "t": "Reload theme file",
    "d": "Shown when the accent source is theme.json",
    "k": "button",
    "b": "Reload",
    "b2": "Open file"
   },
   {
    "t": "Accent",
    "d": "Shown when the accent source is Pick a colour",
    "k": "choice",
    "o": [
     "Blue",
     "Teal",
     "Green",
     "Amber",
     "Coral",
     "Rose"
    ],
    "v": 0
   },
   {
    "t": "Custom hex",
    "d": "Six digits, like #3b82f6",
    "k": "input",
    "v": "#rrggbb"
   },
   {
    "t": "Contrast check",
    "d": "Measured live from the colours you have chosen",
    "k": "value",
    "v": "Passes"
   },
   {
    "h": "Shape and surfaces"
   },
   {
    "t": "Corner rounding",
    "d": "How round cards, fields and buttons are",
    "k": "choice",
    "o": [
     "Match system",
     "Square",
     "Soft",
     "Round"
    ],
    "v": 0
   },
   {
    "t": "Reduce transparency",
    "d": "Solid backgrounds and no shadows",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Text size"
   },
   {
    "t": "Size of text in Nimbus",
    "d": "Applies to the bar, cards and settings; 85% to 150%",
    "k": "slider",
    "v": 0.23,
    "u": "100%"
   },
   {
    "h": "Motion"
   },
   {
    "t": "Animations",
    "d": "Match system, reduce, or full",
    "k": "choice",
    "o": [
     "Match system",
     "Reduce",
     "Full"
    ],
    "v": 0
   },
   {
    "h": "Name and persona"
   },
   {
    "t": "Avatar",
    "d": "Picture shown instead of the first letter of the name",
    "k": "button",
    "b": "Choose image",
    "b2": "Remove"
   },
   {
    "t": "Picture file",
    "d": "Path to a PNG, JPG or WebP, max 2 MB",
    "k": "input",
    "v": "Path to a PNG, JPG or WebP (max 2 MB)"
   },
   {
    "t": "Use picture",
    "d": "Applies the path typed above",
    "k": "button",
    "b": "Use"
   },
   {
    "t": "Name",
    "d": "Shown on the bar and in replies, up to 24 characters",
    "k": "input",
    "v": "Nimbus"
   },
   {
    "t": "Wake word",
    "d": "Wake word shown (same as name)",
    "k": "input",
    "v": "Nimbus"
   },
   {
    "t": "Persona",
    "d": "Describe the tone in your own words",
    "k": "input",
    "v": "How should it talk? e.g. calm, short and a little dry."
   },
   {
    "h": "Accessibility"
   },
   {
    "t": "Spoken updates",
    "d": "What a screen reader hears while Nimbus works",
    "k": "choice",
    "o": [
     "Every change",
     "Important only",
     "Nothing"
    ],
    "v": 0
   },
   {
    "t": "Sound cues",
    "d": "A short tone when Nimbus starts and stops listening",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Captions for speech",
    "d": "Keep what Nimbus says on screen as text",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Keyboard hints",
    "d": "Show shortcut keys next to buttons and in the footer",
    "k": "switch",
    "v": 1
   }
  ]
 },
 {
  "id": "privacy",
  "n": "Privacy",
  "d": "What Nimbus remembers, what it may do unasked, and what it is allowed.",
  "rows": [
   {
    "h": "Ask before acting"
   },
   {
    "t": "Ask before",
    "d": "Only before deleting things, or also before other risky steps.",
    "k": "choice",
    "o": [
     "Deletes only",
     "More"
    ],
    "v": 0
   },
   {
    "h": "Task history"
   },
   {
    "t": "Task history",
    "d": "What Nimbus keeps on this computer after a task.",
    "k": "choice",
    "o": [
     "Full history",
     "Requests only",
     "Off"
    ],
    "v": 0
   },
   {
    "t": "Keep history for",
    "d": "Older entries are deleted automatically.",
    "k": "choice",
    "o": [
     "7 days",
     "30 days",
     "90 days",
     "1 year",
     "Until I clear it"
    ],
    "v": 2
   },
   {
    "h": "Timeline"
   },
   {
    "t": "Record a timeline",
    "d": "Off. Nothing about your activity is saved.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Never record these",
    "d": "Apps, sites or folders kept out of the timeline.",
    "k": "input",
    "v": "App, website or folder to leave out"
   },
   {
    "h": "Off-limits apps"
   },
   {
    "t": "Off-limits apps",
    "d": "Nimbus never looks at or types into these apps.",
    "k": "input",
    "v": "App name, for example a password manager"
   },
   {
    "h": "When Nimbus must ask"
   },
   {
    "t": "Delete a file",
    "d": "Ask me pauses for your OK before it runs.",
    "k": "choice",
    "o": [
     "Allow",
     "Ask me",
     "Never"
    ],
    "v": 1
   },
   {
    "t": "Send an email",
    "d": "Ask me pauses for your OK before it runs.",
    "k": "choice",
    "o": [
     "Allow",
     "Ask me",
     "Never"
    ],
    "v": 1
   },
   {
    "t": "Install an app",
    "d": "Blocked outright.",
    "k": "choice",
    "o": [
     "Allow",
     "Ask me",
     "Never"
    ],
    "v": 2
   },
   {
    "t": "Describe an action",
    "d": "New rule text, then pick what to do.",
    "k": "input",
    "v": "Describe an action, for example “Open a new website”"
   },
   {
    "t": "What to do",
    "d": "Verdict for the new rule.",
    "k": "choice",
    "o": [
     "Allow",
     "Ask me",
     "Never"
    ],
    "v": 1
   },
   {
    "t": "Add rule",
    "d": "Adds the rule above.",
    "k": "button",
    "b": "Add rule"
   },
   {
    "h": "What you've allowed"
   },
   {
    "t": "Write to Downloads",
    "d": "Allowed for Word",
    "k": "button",
    "b": "Revoke"
   },
   {
    "t": "Read Documents",
    "d": "Allowed for Notepad",
    "k": "button",
    "b": "Revoke"
   },
   {
    "h": "Clear saved data"
   },
   {
    "t": "Clear task history",
    "d": "Removes every saved request, step and answer.",
    "k": "button",
    "b": "Clear history…",
    "danger": true
   },
   {
    "t": "Clear timeline",
    "d": "Removes every recorded app and window title.",
    "k": "button",
    "b": "Clear timeline…",
    "danger": true
   }
  ]
 },
 {
  "id": "camera",
  "n": "Camera",
  "d": "One switch per camera feature, all off by default, plus a camera kill switch.",
  "rows": [
   {
    "h": "Features"
   },
   {
    "t": "Face recognition",
    "d": "Recognises your face. Frames stay on this computer.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Posture coach",
    "d": "Suggests a break when you lean or sit close for a while. Frames stay on this computer.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Posture coach: remind me at most every",
    "d": "Recommended: 30 min",
    "k": "choice",
    "o": [
     "15 min",
     "20 min",
     "30 min (recommended)",
     "45 min",
     "60 min",
     "90 min",
     "120 min"
    ],
    "v": 2
   },
   {
    "t": "Posture coach: leaning or too close for",
    "d": "Recommended: 3 min",
    "k": "choice",
    "o": [
     "1 min",
     "2 min",
     "3 min (recommended)",
     "5 min",
     "10 min",
     "15 min"
    ],
    "v": 2
   },
   {
    "t": "Posture coach: eye break",
    "d": "Recommended: every 20 min",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Posture coach: eye break every",
    "d": "Recommended: 20 min",
    "k": "choice",
    "o": [
     "15 min",
     "20 min (recommended)",
     "30 min",
     "45 min",
     "60 min",
     "90 min",
     "120 min"
    ],
    "v": 1
   },
   {
    "t": "Reset to recommended",
    "d": "Puts the posture coach timing back to 30 min, 3 min and 20 min.",
    "k": "button",
    "b": "Reset to recommended"
   },
   {
    "t": "Send frames to a cloud model",
    "d": "Frames stay on this computer",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Hand gestures",
    "d": "Reads hand signs from the camera. Off until enabled.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Stop",
    "d": "Stops the running Face recognition feature.",
    "k": "button",
    "b": "Stop"
   },
   {
    "h": "History"
   },
   {
    "t": "Keep camera history on this computer",
    "d": "A daily tally of which feature used the camera. No pictures.",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Controls"
   },
   {
    "t": "Forget my face",
    "d": "Deletes the face Nimbus has learned.",
    "k": "button",
    "b": "Forget my face"
   },
   {
    "t": "Clear history",
    "d": "Removes the camera usage tally.",
    "k": "button",
    "b": "Clear history"
   },
   {
    "t": "Camera off",
    "d": "Switches the camera off for every feature until turned back on.",
    "k": "button",
    "b": "Camera off"
   }
  ]
 },
 {
  "id": "history",
  "n": "History",
  "d": "Past tasks, what Nimbus keeps, for how long, and export or clear.",
  "rows": [
   {
    "h": "Keep"
   },
   {
    "t": "What to keep",
    "d": "Choose what gets saved for each task.",
    "k": "choice",
    "o": [
     "Keep requests and steps",
     "Keep requests only",
     "Keep nothing (privacy mode)"
    ],
    "v": 0
   },
   {
    "t": "How long to keep it",
    "d": "Older tasks are removed automatically.",
    "k": "choice",
    "o": [
     "Keep forever",
     "Keep 7 days",
     "Keep 30 days",
     "Keep 90 days",
     "Keep 1 year"
    ],
    "v": 0
   },
   {
    "t": "Export history",
    "d": "Save the list as a file.",
    "k": "choice",
    "o": [
     "JSON",
     "CSV",
     "Markdown"
    ],
    "v": 0
   },
   {
    "t": "Clear",
    "d": "Deletes every saved task and its steps.",
    "k": "button",
    "b": "Clear",
    "danger": true
   },
   {
    "h": "Tasks"
   },
   {
    "t": "Search",
    "d": "Search requests, answers and steps",
    "k": "input",
    "v": "Search requests, answers and steps"
   },
   {
    "h": "Today"
   },
   {
    "t": "Open the budget sheet",
    "d": "Done, 2 steps",
    "k": "value",
    "v": "10:42"
   },
   {
    "h": "Yesterday"
   },
   {
    "t": "Find flights to Lisbon",
    "d": "Failed",
    "k": "value",
    "v": "17:05"
   },
   {
    "h": "Selected task"
   },
   {
    "t": "Run again",
    "d": "Runs the selected task again.",
    "k": "button",
    "b": "Run again"
   }
  ]
 },
 {
  "id": "usage",
  "n": "Usage",
  "d": "What Nimbus has spent today and this month, against optional budgets.",
  "rows": [
   {
    "h": "Today and this month"
   },
   {
    "t": "Today",
    "d": "Spend today, against the daily limit",
    "k": "value",
    "v": "$4.12 of $5.00 daily limit"
   },
   {
    "t": "This month",
    "d": "Spend this month, against the monthly limit",
    "k": "value",
    "v": "$38.40 of $60.00 monthly limit"
   },
   {
    "t": "Spend trend",
    "d": "Spend per day, last 14 days",
    "k": "value",
    "v": "14-day bars"
   },
   {
    "t": "Refresh",
    "d": "Asks for fresh numbers.",
    "k": "button",
    "b": "Refresh"
   },
   {
    "h": "By model"
   },
   {
    "t": "Claude Sonnet",
    "d": "Estimated cost this month",
    "k": "value",
    "v": "$24.10"
   },
   {
    "t": "Claude Opus",
    "d": "Estimated cost this month",
    "k": "value",
    "v": "$14.30"
   },
   {
    "t": "Local models",
    "d": "Free, runs on this computer",
    "k": "value",
    "v": "Free"
   },
   {
    "h": "Budgets"
   },
   {
    "t": "Daily limit (USD)",
    "d": "Warns at 80% and 100%. 0 means no limit.",
    "k": "input",
    "v": "No limit"
   },
   {
    "t": "Monthly limit (USD)",
    "d": "Warns at 80% and 100%. 0 means no limit.",
    "k": "input",
    "v": "No limit"
   }
  ]
 },
 {
  "id": "discover",
  "n": "Discover",
  "d": "What Nimbus can do on this PC, each with an example to run.",
  "rows": [
   {
    "h": "What Nimbus can do"
   },
   {
    "t": "Organise my downloads",
    "d": "Sorts the Downloads folder by type.",
    "k": "button",
    "b": "Try it"
   },
   {
    "t": "Summarise a PDF",
    "d": "Reads a PDF and gives the key points.",
    "k": "button",
    "b": "Try it"
   },
   {
    "t": "Draft a reply",
    "d": "Writes a reply to the email you have open.",
    "k": "button",
    "b": "Try it"
   },
   {
    "h": "Tips"
   },
   {
    "t": "Organise my downloads",
    "d": "Off hides tips for this ability.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Summarise a PDF",
    "d": "Off hides tips for this ability.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Draft a reply",
    "d": "Off hides tips for this ability.",
    "k": "switch",
    "v": 0
   }
  ]
 },
 {
  "id": "setup",
  "n": "Setup",
  "d": "Setup checklist: brain, mic, shortcut, connections and privacy",
  "rows": [
   {
    "h": "Banner (shows while the brain is not ready)"
   },
   {
    "t": "Nimbus can't answer yet. Fix the brain.",
    "d": "The only required step. Opens the brain screen",
    "k": "button",
    "b": "Fix the brain"
   },
   {
    "h": "Steps"
   },
   {
    "t": "Brain",
    "d": "The model Nimbus thinks with. Nimbus needs this one to answer.",
    "k": "button",
    "b": "Fix"
   },
   {
    "t": "Microphone",
    "d": "Lets you talk to Nimbus instead of typing.",
    "k": "button",
    "b": "Re-run"
   },
   {
    "t": "Shortcut",
    "d": "The keys that wake Nimbus from any app.",
    "k": "button",
    "b": "Re-run"
   },
   {
    "t": "Spoken replies",
    "d": "Lets Nimbus read its answers out loud.",
    "k": "button",
    "b": "Set up"
   },
   {
    "t": "Connections",
    "d": "Your browser and Premiere Pro.",
    "k": "button",
    "b": "Fix"
   },
   {
    "t": "Browser",
    "d": "Lets Nimbus read and click in your tabs when you ask.",
    "k": "button",
    "b": "Set up"
   },
   {
    "t": "Premiere Pro",
    "d": "Lets Nimbus edit your timeline by voice.",
    "k": "value",
    "v": "Not applicable"
   },
   {
    "t": "Try it",
    "d": "A few real commands to run once.",
    "k": "button",
    "b": "Set up"
   },
   {
    "h": "What leaves this computer"
   },
   {
    "t": "Voice",
    "d": "Turned into text on this computer",
    "k": "value",
    "v": "Turned into text on this computer"
   },
   {
    "t": "Requests",
    "d": "Sent to the brain in use. Nothing is sent until you ask",
    "k": "value",
    "v": "Sent to Claude"
   },
   {
    "t": "Cloud",
    "d": "Shown only when the brain is a local server",
    "k": "value",
    "v": "None"
   },
   {
    "h": "Footer"
   },
   {
    "t": "Run full setup again",
    "d": "Walks through every screen from Welcome, nothing hidden",
    "k": "button",
    "b": "Run full setup again"
   },
   {
    "t": "Copy diagnostics",
    "d": "Diagnostics leave out keys and pairing codes",
    "k": "button",
    "b": "Copy diagnostics"
   }
  ]
 },
 {
  "id": "system",
  "n": "System",
  "d": "Health checks, bridge and brain status, updates with rollback, offline queue.",
  "rows": [
   {
    "h": "Health check"
   },
   {
    "t": "Save debug report",
    "d": "Writes a debug report and says where it went.",
    "k": "button",
    "b": "Save debug report"
   },
   {
    "t": "Run again",
    "d": "Runs every health check again.",
    "k": "button",
    "b": "Run again"
   },
   {
    "t": "Microphone",
    "d": "Working",
    "k": "value",
    "v": "OK"
   },
   {
    "t": "Browser bridge",
    "d": "Bridge to the browser and apps",
    "k": "value",
    "v": "OK"
   },
   {
    "t": "Hotkey",
    "d": "Another app is using the shortcut",
    "k": "button",
    "b": "Fix"
   },
   {
    "h": "Connections"
   },
   {
    "t": "Browser and app bridge",
    "d": "Connected",
    "k": "value",
    "v": "Connected"
   },
   {
    "t": "Brain",
    "d": "Answers your requests",
    "k": "value",
    "v": "Running"
   },
   {
    "h": "Updates"
   },
   {
    "t": "Nimbus is up to date",
    "d": "Installed: 2.4.1",
    "k": "value",
    "v": "Up to date"
   },
   {
    "t": "Check for updates",
    "d": "Looks for a newer version.",
    "k": "button",
    "b": "Check for updates"
   },
   {
    "t": "Roll back",
    "d": "Goes back to the previous version and restarts.",
    "k": "button",
    "b": "Roll back"
   },
   {
    "h": "Waiting for the internet"
   },
   {
    "t": "Run all",
    "d": "Runs every waiting request.",
    "k": "button",
    "b": "Run all"
   },
   {
    "t": "Drop all",
    "d": "Removes every waiting request.",
    "k": "button",
    "b": "Drop all"
   },
   {
    "t": "Summarise inbox",
    "d": "Task, waiting for the internet",
    "k": "button",
    "b": "Run"
   },
   {
    "t": "Upload the weekly notes",
    "d": "Message, waiting for the internet",
    "k": "button",
    "b": "Run"
   }
  ]
 }
]
