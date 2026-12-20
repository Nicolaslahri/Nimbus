// The real controls of every Nimbus settings page, read from shell/ui/*Page.qml on 2026-12-20 (labels verbatim;
// dynamic lists are samples). One entry per page: { id, n, d, rows }. Row kinds: h, switch, slider, choice, button, value, input.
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
  "d": "Default model, fast routing and provider keys.",
  "rows": [
   {
    "h": "Models and keys"
   },
   {
    "t": "Find local models",
    "d": "Look for Ollama and LM Studio on this PC.",
    "k": "button",
    "b": "Find local models"
   },
   {
    "t": "Add provider",
    "d": "Connect a service such as Anthropic, OpenAI or OpenRouter.",
    "k": "button",
    "b": "Add provider"
   },
   {
    "h": "Default and fast models"
   },
   {
    "t": "Default model",
    "d": "Used for everything unless fast routing picks the lighter one.",
    "k": "choice",
    "o": [
     "Claude Sonnet",
     "GPT-4o",
     "Llama 3.1 8B"
    ],
    "v": 0
   },
   {
    "t": "Fast routing",
    "d": "Simple one-step requests try the fast model first, then the default.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Fast model",
    "d": "Model used first when fast routing is on.",
    "k": "choice",
    "o": [
     "Claude Haiku",
     "GPT-4o mini",
     "Llama 3.2 3B"
    ],
    "v": 0
   },
   {
    "h": "Providers"
   },
   {
    "t": "Anthropic",
    "d": "Key saved. Test it or remove the key on the card.",
    "k": "value",
    "v": "Key saved"
   },
   {
    "t": "OpenAI",
    "d": "Key saved on this PC, never shown again.",
    "k": "value",
    "v": "Key saved"
   },
   {
    "t": "Ollama",
    "d": "Found on this PC. No key needed.",
    "k": "value",
    "v": "Detected"
   },
   {
    "t": "OpenRouter",
    "d": "No key yet. Paste one to use its models.",
    "k": "value",
    "v": "No key"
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
  "d": "Global shortcuts and the push to talk key.",
  "rows": [
   {
    "t": "Backend",
    "d": "Desktop that global keys are bound on.",
    "k": "value",
    "v": "Hyprland"
   },
   {
    "h": "Shortcuts"
   },
   {
    "t": "Talk",
    "d": "Start or stop listening.",
    "k": "input",
    "v": "Super+Space"
   },
   {
    "t": "Show or hide the bar",
    "d": "Toggles the bar in and out of view.",
    "k": "input",
    "v": "Super+B"
   },
   {
    "t": "Read selected text",
    "d": "Reads the current selection aloud.",
    "k": "input",
    "v": "Super+R"
   },
   {
    "h": "Push to talk"
   },
   {
    "t": "Push to talk key",
    "d": "Turn the push to talk key on or off.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Push to talk",
    "d": "Press the key you want to use for talking.",
    "k": "input",
    "v": "Caps Lock"
   },
   {
    "t": "Push to talk mode",
    "d": "Hold to talk sends when you let go. Tap toggles.",
    "k": "choice",
    "o": [
     "Hold to talk",
     "Tap to start and stop"
    ],
    "v": 1
   },
   {
    "t": "Key state",
    "d": "Live indicator for the push to talk key.",
    "k": "value",
    "v": "Key up"
   },
   {
    "t": "Copy",
    "d": "Add these lines to hyprland.conf to keep the key after a restart.",
    "k": "button",
    "b": "Copy"
   }
  ]
 },
 {
  "id": "behaviour",
  "n": "Behaviour",
  "d": "Review pause, breaks, spending limits and offline mode.",
  "rows": [
   {
    "h": "Review pause"
   },
   {
    "t": "Hold before the final click",
    "d": "A few seconds before Nimbus sends, posts or submits anything.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Hold for",
    "d": "How long the pointer waits on the button.",
    "k": "choice",
    "o": [
     "Off",
     "2 s",
     "5 s",
     "8 s",
     "10 s"
    ],
    "v": 2
   },
   {
    "t": "Pause before",
    "d": "Which kinds of final step get the hold.",
    "k": "value",
    "v": "All 9 kinds"
   },
   {
    "t": "Move the pointer to the button",
    "d": "Rest the pointer on the button while it counts down.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Learn from my choices",
    "d": "Offer a shorter hold if you often skip it.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "What it learned about the hold",
    "d": "Clears the shorter-hold suggestions Nimbus worked out from you.",
    "k": "button",
    "b": "Forget what it learned"
   },
   {
    "h": "Learning"
   },
   {
    "t": "Incognito: stop learning",
    "d": "Nimbus keeps working but remembers nothing new about you.",
    "k": "switch",
    "v": 0
   },
   {
    "h": "How much Nimbus says"
   },
   {
    "t": "Feedback",
    "d": "How much Nimbus narrates while it works.",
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
    "d": "Show Nimbus as muted while you work.",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Control and safety"
   },
   {
    "t": "Step by step",
    "d": "Nimbus waits for your go-ahead before each action of a task.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Confirm before running commands",
    "d": "Ask before every shell command that isn't read-only.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Per order",
    "d": "Spending limit for one order, in rupees.",
    "k": "input",
    "v": "500"
   },
   {
    "t": "Per day",
    "d": "Spending limit for one day, in rupees.",
    "k": "input",
    "v": "2000"
   },
   {
    "t": "Spending limits",
    "d": "Nimbus still asks you before every payment.",
    "k": "button",
    "b": "Save limits"
   },
   {
    "h": "Updates and games"
   },
   {
    "t": "Update Nimbus automatically",
    "d": "Check for a new version every hour and install it when idle.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Game mode",
    "d": "Mute notifications and pause background work while you play.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Switch game mode on by itself",
    "d": "Turn on when a game or recorder starts, off when it ends.",
    "k": "switch",
    "v": 1
   },
   {
    "h": "Break and water reminders"
   },
   {
    "t": "Remind me to take breaks",
    "d": "Only counts the time you are actually working.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Eye breaks",
    "d": "Look at something far away for 20 seconds.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Eye breaks: how often",
    "d": "How often the eye break reminder appears.",
    "k": "choice",
    "o": [
     "10 minutes",
     "15 minutes",
     "20 minutes",
     "30 minutes",
     "45 minutes"
    ],
    "v": 2
   },
   {
    "t": "Stretch and posture",
    "d": "Stand up and roll your shoulders.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Stretch and posture: how often",
    "d": "How often the stretch reminder appears.",
    "k": "choice",
    "o": [
     "20 minutes",
     "30 minutes",
     "45 minutes",
     "60 minutes",
     "90 minutes"
    ],
    "v": 2
   },
   {
    "t": "Water",
    "d": "A glass of water now and then.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Water: how often",
    "d": "How often the water reminder appears.",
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
    "d": "Reminders stop for the day once you have logged this much.",
    "k": "choice",
    "o": [
     "1 L (4 glasses)",
     "1.5 L (6 glasses)",
     "2 L (8 glasses)",
     "2.5 L (10 glasses)",
     "3 L (12 glasses)"
    ],
    "v": 2
   },
   {
    "t": "Quiet hours",
    "d": "No break or water reminders between these times.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Quiet hours start",
    "d": "Start of quiet time. Can run past midnight.",
    "k": "choice",
    "o": [
     "20:00",
     "21:00",
     "22:00",
     "23:00",
     "00:00"
    ],
    "v": 2
   },
   {
    "t": "Quiet hours end",
    "d": "End of quiet time.",
    "k": "choice",
    "o": [
     "06:00",
     "07:00",
     "08:00",
     "09:00",
     "10:00"
    ],
    "v": 2
   },
   {
    "t": "Also show a desktop notification",
    "d": "Not just a card in the bar.",
    "k": "switch",
    "v": 1
   },
   {
    "h": "No internet"
   },
   {
    "t": "Offline fallback",
    "d": "Automatic switches to a model on this PC when the internet goes.",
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
  "d": "MCP servers, REST connectors, services and the browser.",
  "rows": [
   {
    "h": "Integrations"
   },
   {
    "t": "Tab",
    "d": "Switches between the four tabs.",
    "k": "choice",
    "o": [
     "MCP servers",
     "REST connectors",
     "Services",
     "Browser"
    ],
    "v": 0
   },
   {
    "t": "Add server",
    "d": "Adds an MCP server. Shown on the MCP servers tab.",
    "k": "button",
    "b": "Add server"
   },
   {
    "t": "Add connector",
    "d": "Adds a REST connector. Shown on the REST connectors tab.",
    "k": "button",
    "b": "Add connector"
   },
   {
    "t": "filesystem",
    "d": "MCP server for local files.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "github",
    "d": "MCP server for issues and pull requests.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "postgres",
    "d": "MCP server for database queries. Off until set up.",
    "k": "switch",
    "v": 0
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
  "d": "Saved logins, cards and addresses, spending limits and the audit log.",
  "rows": [
   {
    "h": "Wallet status"
   },
   {
    "t": "Wallet unlocked",
    "d": "Nimbus vault · locks in 5 min",
    "k": "button",
    "b": "Lock now"
   },
   {
    "t": "Section",
    "d": "Which wallet card is shown below",
    "k": "choice",
    "o": [
     "Items",
     "Limits",
     "Audit"
    ],
    "v": 0
   },
   {
    "h": "Saved items"
   },
   {
    "t": "Blinkit login",
    "d": "login:blinkit · https://www.blinkit.com",
    "k": "button",
    "b": "Reveal",
    "b2": "Delete",
    "danger": true
   },
   {
    "t": "HDFC card",
    "d": "card:hdfc · ending 4411",
    "k": "button",
    "b": "Reveal",
    "b2": "Delete",
    "danger": true
   },
   {
    "t": "Home address",
    "d": "addr:home",
    "k": "button",
    "b": "Reveal",
    "b2": "Delete",
    "danger": true
   },
   {
    "h": "Add to the wallet"
   },
   {
    "t": "Add an item",
    "d": "Typed values go straight to your wallet and are cleared",
    "k": "button",
    "b": "Add an item"
   },
   {
    "t": "What are you adding?",
    "d": "Kind of item the form below saves",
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
    "d": "Login only, stored in the wallet",
    "k": "input",
    "v": "Password"
   },
   {
    "t": "Site address (optional)",
    "d": "Nimbus fills this login only on this site",
    "k": "input",
    "v": "https://www.blinkit.com"
   },
   {
    "t": "Save to wallet",
    "d": "Saves the item above into the wallet",
    "k": "button",
    "b": "Save to wallet"
   },
   {
    "h": "Limits"
   },
   {
    "t": "Limit per order (₹)",
    "d": "Above this, an order needs an extra confirmation.",
    "k": "input",
    "v": "1000"
   },
   {
    "t": "Limit per day (₹)",
    "d": "Counts orders that were placed today.",
    "k": "input",
    "v": "3000"
   },
   {
    "t": "Lock after idle (minutes)",
    "d": "Also locks when the screen locks or the computer sleeps.",
    "k": "input",
    "v": "5"
   },
   {
    "t": "https://www.blinkit.com",
    "d": "Shop Nimbus may order from",
    "k": "button",
    "b": "Remove"
   },
   {
    "t": "https://www.zepto.com",
    "d": "Shop Nimbus may order from",
    "k": "button",
    "b": "Remove"
   },
   {
    "t": "Add a shop",
    "d": "Type a shop address, then press Add",
    "k": "input",
    "v": "https://www.blinkit.com"
   },
   {
    "t": "Add shop",
    "d": "Adds the address typed above to the allowed list",
    "k": "button",
    "b": "Add"
   },
   {
    "h": "Weaker options (off by default)"
   },
   {
    "t": "Store card CVV",
    "d": "Saves the 3 or 4 digits inside the wallet. Safer left off.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Approve payments from my phone",
    "d": "Off means paying can only be approved on this computer.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Save limit changes",
    "d": "Applies the limits, shop list and options above",
    "k": "button",
    "b": "Save",
    "b2": "Reset"
   },
   {
    "h": "Forget all"
   },
   {
    "t": "Forget all",
    "d": "Removes every saved login, card, UPI ID and address from Nimbus",
    "k": "button",
    "b": "Forget all",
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
  "d": "What Nimbus has learned, its review queue and recorded macros.",
  "rows": [
   {
    "h": "How Nimbus learns"
   },
   {
    "t": "How Nimbus learns",
    "d": "Choose whether new items are saved automatically",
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
    "t": "Section",
    "d": "Switch between Learned, Review and Macros",
    "k": "choice",
    "o": [
     "Learned",
     "Review",
     "Macros"
    ],
    "v": 0
   },
   {
    "t": "Filter by type",
    "d": "Shows one kind of learned item",
    "k": "choice",
    "o": [
     "All",
     "Facts",
     "Rules",
     "Skills",
     "Lessons"
    ],
    "v": 0
   },
   {
    "t": "Filter by status",
    "d": "Shows items in one status",
    "k": "choice",
    "o": [
     "All",
     "Candidate",
     "Probation",
     "Active",
     "Suspect"
    ],
    "v": 0
   },
   {
    "t": "Prefers metric units",
    "d": "Fact · Active · Trust 80%",
    "k": "button",
    "b": "Forget",
    "danger": true
   },
   {
    "t": "Reply in short sentences",
    "d": "Rule · Probation · Trust 60%",
    "k": "button",
    "b": "Forget",
    "danger": true
   },
   {
    "t": "Uses Zoho Mail for work",
    "d": "Fact · Active · Trust 90%",
    "k": "button",
    "b": "Forget",
    "danger": true
   },
   {
    "t": "Undo and redo",
    "d": "Undo the last change or redo it, from the page header",
    "k": "button",
    "b": "Undo",
    "b2": "Redo"
   },
   {
    "t": "Forget everything",
    "d": "Wipes all learned items. Macros are kept. Can't be undone.",
    "k": "button",
    "b": "Forget all…",
    "danger": true
   },
   {
    "h": "Review"
   },
   {
    "t": "Replies go out after my review",
    "d": "Candidate · Waiting for approval",
    "k": "button",
    "b": "Approve",
    "b2": "Reject"
   },
   {
    "t": "Share notes with the team",
    "d": "Candidate · Waiting for approval",
    "k": "button",
    "b": "Approve",
    "b2": "Reject"
   },
   {
    "h": "Macros"
   },
   {
    "t": "invoice",
    "d": "3 steps · last run 2026-12-18",
    "k": "button",
    "b": "Run",
    "b2": "Delete",
    "danger": true
   },
   {
    "t": "email summary",
    "d": "5 steps",
    "k": "button",
    "b": "Run",
    "b2": "Delete",
    "danger": true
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
  "d": "Switch between profiles and edit what each one changes.",
  "rows": [
   {
    "h": "Profiles"
   },
   {
    "t": "New profile",
    "d": "Creates a profile that starts from the default",
    "k": "button",
    "b": "New profile"
   },
   {
    "t": "Default",
    "d": "Your normal settings · In use",
    "k": "value",
    "v": "In use"
   },
   {
    "t": "Gaming",
    "d": "Push to talk · Do not disturb",
    "k": "button",
    "b": "Use now"
   },
   {
    "t": "Editing",
    "d": "Same as default",
    "k": "button",
    "b": "Use now"
   },
   {
    "h": "Switch automatically"
   },
   {
    "t": "Switch automatically",
    "d": "Changes profile when a game, stream or editor opens",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Edit profile"
   },
   {
    "t": "Name",
    "d": "Up to 24 characters",
    "k": "input",
    "v": "Gaming"
   },
   {
    "t": "Duplicate profile",
    "d": "Makes a copy of this profile",
    "k": "button",
    "b": "Duplicate"
   },
   {
    "t": "Model",
    "d": "The model Nimbus thinks with while this profile is in use",
    "k": "value",
    "v": "Same as default"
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
    "t": "Do not disturb",
    "d": "Mute system notifications while this profile is in use",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Hide widgets",
    "d": "Quiet widget kinds stay hidden (pick any)",
    "k": "choice",
    "o": [
     "Media",
     "Weather",
     "System",
     "Reminders",
     "News"
    ],
    "v": 0
   },
   {
    "t": "Show or hide the bar",
    "d": "Hotkey on for this profile",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Push to talk",
    "d": "Hotkey on for this profile",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Stop",
    "d": "Hotkey on for this profile",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Allowed actions",
    "d": "What Nimbus may do on its own (pick any)",
    "k": "choice",
    "o": [
     "Files",
     "Apps",
     "Browser",
     "Terminal",
     "Mouse and keyboard"
    ],
    "v": 0
   },
   {
    "t": "Accent",
    "d": "A shade of your own accent, to tell profiles apart",
    "k": "value",
    "v": "Same as default"
   },
   {
    "t": "Changes",
    "d": "Save applies the edits above, Revert discards them",
    "k": "button",
    "b": "Save",
    "b2": "Revert"
   },
   {
    "t": "Delete profile",
    "d": "Not for the default profile. Can't be undone.",
    "k": "button",
    "b": "Delete",
    "danger": true
   }
  ]
 },
 {
  "id": "appearance",
  "n": "Appearance",
  "d": "Colours, orb and bar look, text size, motion, name and accessibility.",
  "rows": [
   {
    "t": "Follow system",
    "d": "Use the system theme, accent and text size again",
    "k": "button",
    "b": "Follow system"
   },
   {
    "h": "Orb and bar"
   },
   {
    "t": "Orb only",
    "d": "Idle and working show just the orb. Click it to open the bar.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Always show the bar",
    "d": "Keep the full command bar on screen.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Orb size",
    "d": "The orb on screen resizes as you drag.",
    "k": "slider",
    "v": 0.4,
    "u": "112 px"
   },
   {
    "t": "Adapt to the wallpaper",
    "d": "A faint shade behind the orb keeps it readable on bright wallpapers.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Bar size",
    "d": "How large the command bar is.",
    "k": "choice",
    "o": [
     "Small",
     "Medium",
     "Large"
    ],
    "v": 1
   },
   {
    "t": "Compact bar",
    "d": "Tighter spacing, less height.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Bar position",
    "d": "Where the bar sits on the screen (top-left and top-right hidden)",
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
    "h": "Colour scheme and accent"
   },
   {
    "t": "Theme",
    "d": "Follows your system, which is dark right now.",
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
    "t": "Accent source",
    "d": "Used only for what is selected, live or in progress.",
    "k": "choice",
    "o": [
     "System",
     "theme.json",
     "Pick a colour"
    ],
    "v": 0
   },
   {
    "t": "Swatch",
    "d": "Accent colour picked from the swatches (Rose not shown)",
    "k": "choice",
    "o": [
     "Blue",
     "Teal",
     "Green",
     "Amber",
     "Coral"
    ],
    "v": 0
   },
   {
    "h": "Shape and surfaces"
   },
   {
    "t": "Corner rounding",
    "d": "How round cards, fields and buttons are.",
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
    "d": "Solid backgrounds and no shadows. Easier to read on busy wallpapers.",
    "k": "switch",
    "v": 0
   },
   {
    "h": "Text size and motion"
   },
   {
    "t": "Size of text in Nimbus",
    "d": "Applies to the bar, cards and settings. Buttons grow with it.",
    "k": "slider",
    "v": 0.23,
    "u": "100%"
   },
   {
    "t": "Animations",
    "d": "Fades and movement are replaced by instant changes when reduced.",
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
    "d": "Picture shown on the bar. Choose one, or remove it.",
    "k": "button",
    "b": "Change image",
    "b2": "Remove"
   },
   {
    "t": "Name",
    "d": "Shown on the bar and in replies.",
    "k": "input",
    "v": "Nimbus"
   },
   {
    "t": "Wake word",
    "d": "Wake word shown (same as name)",
    "k": "input",
    "v": "Wake word shown (same as name)"
   },
   {
    "t": "Persona",
    "d": "Describe the tone in your own words.",
    "k": "input",
    "v": "For example: short, dry and friendly."
   },
   {
    "t": "Save changes",
    "d": "Saves the name, persona and appearance edits above",
    "k": "button",
    "b": "Save",
    "b2": "Reset"
   },
   {
    "h": "Accessibility"
   },
   {
    "t": "Spoken updates",
    "d": "What a screen reader hears while Nimbus works.",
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
    "d": "A short tone when Nimbus starts and stops listening.",
    "k": "switch",
    "v": 1
   },
   {
    "t": "Captions for speech",
    "d": "Keep what Nimbus says on screen as text.",
    "k": "switch",
    "v": 0
   },
   {
    "t": "Keyboard hints",
    "d": "Show shortcut keys next to buttons and in the footer.",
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
  "d": "One row per onboarding step, plus privacy summary and diagnostics.",
  "rows": [
   {
    "h": "Steps"
   },
   {
    "t": "Brain",
    "d": "The brain that answers your requests. Required.",
    "k": "button",
    "b": "Run again"
   },
   {
    "t": "Microphone",
    "d": "Hears your voice.",
    "k": "button",
    "b": "Run again"
   },
   {
    "t": "Hotkey",
    "d": "Shortcut that wakes Nimbus.",
    "k": "button",
    "b": "Set up"
   },
   {
    "t": "Voice reply",
    "d": "Lets Nimbus answer out loud.",
    "k": "button",
    "b": "Set up"
   },
   {
    "t": "Connect",
    "d": "Connects Nimbus to your apps.",
    "k": "button",
    "b": "Fix"
   },
   {
    "t": "Browser",
    "d": "Lets Nimbus use your browser.",
    "k": "button",
    "b": "Set up"
   },
   {
    "t": "Premiere",
    "d": "Not needed right now.",
    "k": "button",
    "b": "Set up"
   },
   {
    "t": "Try it",
    "d": "Runs a first task to check everything.",
    "k": "button",
    "b": "Set up"
   },
   {
    "h": "Privacy"
   },
   {
    "t": "Voice",
    "d": "Where your voice is handled",
    "k": "value",
    "v": "On this computer"
   },
   {
    "t": "Requests",
    "d": "Where your requests go",
    "k": "value",
    "v": "Stay on this computer"
   },
   {
    "t": "Cloud",
    "d": "Cloud use while the brain is local",
    "k": "value",
    "v": "None"
   },
   {
    "h": "Actions"
   },
   {
    "t": "Run full setup",
    "d": "Starts from the welcome screen, nothing hidden.",
    "k": "button",
    "b": "Run full setup"
   },
   {
    "t": "Copy diagnostics",
    "d": "Copies a redacted report for support.",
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
