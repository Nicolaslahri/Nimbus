.pragma library
// The cards on the "What Nimbus can do" screen (StepTour.qml): one line each, the settings section "Set up" opens
// (an id of SettingsAppBody.sections; an id the build does not have yet is ignored by the host), and a phrase for
// "Try it". The phrases only ask or read, so a click never spends money or sends a message.
var CARDS = [
    { id: "camera",    icon: "videocam",              title: "Camera",
      body: "Show Nimbus what you mean. It looks only when you ask.",
      section: "camera",    say: "What do you see on my camera?" },
    { id: "wallet",    icon: "account_balance_wallet", title: "Wallet",
      body: "Fill payment forms safely. Nimbus asks before it pays.",
      section: "wallet",    say: "Which cards are saved in my wallet?" },
    { id: "phone",     icon: "smartphone",            title: "Phone",
      body: "Pair your phone to send links and tasks to this PC.",
      section: "phone",     say: "Is my phone connected?" },
    { id: "meetings",  icon: "event_note",            title: "Meetings",
      body: "Notes, summaries and action items from your calls.",
      section: "meetings",  say: "Do I have any meetings today?" },
    { id: "widgets",   icon: "widgets",               title: "Widgets",
      body: "Small live panels next to the bar: clock, timer, weather.",
      section: "widgets",   say: "Show the clock widget" },
    { id: "routines",  icon: "schedule",              title: "Routines",
      body: "Run a task every morning, on a schedule or when something happens.",
      section: "routines",  say: "What routines do I have?" },
    { id: "gamemode",  icon: "sports_esports",        title: "Game mode",
      body: "Stays quiet while you play or present, then catches you up.",
      section: "behaviour", say: "Turn on game mode" },
    { id: "selection", icon: "select_all",            title: "Selection actions",
      body: "Select text anywhere, then ask Nimbus to explain, rewrite or translate it.",
      section: "behaviour", say: "Explain the text I selected" },
    { id: "accounts",  icon: "mail",                  title: "Accounts",
      body: "Connect mail, calendar and messaging so Nimbus can use them.",
      section: "accounts",  say: "Which accounts are connected?" }
]
