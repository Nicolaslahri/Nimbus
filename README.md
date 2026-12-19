<div align="center">

# Nimbus

### Say it. It's done.

**The open-source AI desktop assistant that's fast enough to actually use.** Talk or type, and Nimbus clicks, types, opens apps,
plays music and runs your PC for you, on Windows and Linux, with the AI plan you already pay for.

[**⬇ Download for Windows**](https://github.com/Nicolaslahri/Nimbus/releases/latest/download/Nimbus-Setup.exe) ·
[Linux install](#install) · [Why it's fast](#fast-really-fast)

<img src="docs/img/ui/bar.png" alt="The Nimbus bar: an AI voice assistant for Linux and Windows" width="620">

</div>

### See it work: 20 voice commands, one take, no cuts

YouTube, chapters, Spotify, drawing on the screen, asking Claude Code about a build error, reminders and more, on
Hyprland. The timer at the top shows how long each command really took.

https://github.com/user-attachments/assets/ff138ba1-58b3-4f2c-913f-45611d84bf36

Also on YouTube: [Nimbus, 20 voice commands in one take](https://youtu.be/wttsndx-uRc)

## Fast. Really fast.

Measured on Nimbus's own logs, 471 real tasks:

| | |
|---|---|
| ⚡ **9 ms** | median answer for everyday commands: volume, timers, music, screenshots, windows, Wi-Fi. No AI round trip at all. |
| 🖱 **1.9 s** | median until the first click lands on a task the AI has to look at the screen for. |
| ✅ **2.9 s** | median for a whole AI task, start to done. |

How:

- **Instant commands skip the AI.** Dozens of everyday commands, in all the ways people say them, are understood on your PC and run in milliseconds.
- **The hands move while the AI is still talking.** Each action runs the moment it is written, not after the whole
  reply arrives.
- **A warm brain is always waiting.** A second AI session is started and primed in the background, so a new task never
  pays the start-up cost.
- **Speech is recognised on your own PC** (on the GPU when there is one), so "Nimbus, …" starts working as you finish
  the sentence.

## Why Nimbus

| | **Nimbus** | Typical AI desktop agent |
|---|---|---|
| Everyday commands | **Instant** (9 ms), no AI call | Every request goes through the model: seconds |
| Doing a task | **Acts while the AI is still writing** | Waits for the full reply, then one step at a time |
| Cost | **The plan you already have**: Claude, ChatGPT, MiniMax, or a free local model | Another subscription, or pay per use |
| Voice | **Always listening, on your PC**, wake word "Nimbus" | Push to talk, speech sent to a cloud |
| See before it acts | **Dry run** points at what it would click | Trust it blind |
| Platforms | **Windows and Linux** (Wayland) | Usually one OS |
| Install | **One click**, updates itself | Setup guides, API keys |
| Source | **Open source (MIT)** | Closed |

## What it does

- **Runs your PC by voice or text:** "open Spotify and play lo-fi", "move this window to desktop 2", "turn the volume
  to 30", "screenshot this window", "close Chrome".
- **Works inside apps and web pages:** clicks, types, fills forms, scrolls, drags, on any app it can see.
- **Shows you:** a pointer that flies to what it means, and arrows, circles and notes drawn over your screen.
- **Quick answers as cards:** time, weather, system info, now playing, timers and reminders that dock to a corner.
- **Circle anything, then ask:** press Super+Alt+C (Windows: Ctrl+Alt+R) or say "circle this", drag a rectangle, then say
  "what is this", "translate this", "copy the text", "explain this error" or "what font". Only the circled crop is sent to
  the model, and the answer card has Copy text, Translate, Search web and Follow-up chips. "Describe my screen" reads out
  what is on it. (Needs `slurp` on Linux without the shell overlay; `tesseract` makes "copy the text" instant.)
- **Clips your gameplay:** say "clip that" and the last minute is saved from OBS's replay buffer (or gpu-screen-recorder /
  ffmpeg), titled from what you just said, filed in a folder per game with a chapters file, and shown as a card with
  Open, Premiere and Delete (Delete asks twice). "Send the last clip to my Premiere project" imports it.
- **Solves data tasks by script:** "convert this CSV to JSON", "sum the column". Nimbus writes a small Python or bash
  script, shows you the code, and runs it only after you allow it, in a sandbox (bubblewrap or Docker/Podman on Linux,
  a Job Object jail on Windows): read-only system, scratch folder, no network unless that run asks for it and you
  allow it, a time limit and a memory limit. Windows cannot block the network per process, so the prompt warns you
  there. Settings go under `"sandbox"` in the config (`timeout_s`, `memory_mb`, `allow_network`, `enabled`).
- **Dev ports, Docker and your homelab:** "what is on port 3000", "kill port 8080", "list containers", "why is jellyfin crashing",
  "is the NAS up", "restart jellyfin on the server", "tailscale status". Read-only until you confirm; hosts come from `~/.ssh/config`
  (optional `devops.json` in the Nimbus config folder for aliases, an allowlist, compose projects and wake-on-LAN MACs).
- **Remembers you:** your city, your apps, how you like things done.
- **Cleans your inbox of newsletters:** "clean up newsletters" lists senders by volume and open rate, "unsubscribe from 1 and 3" shows a dry run, "confirm unsubscribe" unsubscribes (one-click or a draft you send) and archives their mail.
- **Preps images:** "remove the background", "upscale 2x", "resize to Instagram post", "convert to webp", "compress under
  200 KB", "export these as @1x @2x @3x webp with png fallbacks named hero-card-hover". Works on a copied image or file,
  always saves a new file beside the original (needs `rembg` / `realesrgan-ncnn-vulkan` for the AI ones; says so if missing).
- **Inbox triage:** "Go through my inbox" reads each unread thread as one line with a tag (needs-reply, FYI, newsletter, receipt). Say archive, snooze, star, next, or "reply: Thursday works, ask for the invoice" for a draft in your own style (learned from your sent mail, tones: formal, friendly, brief, casual, warm). Drafts are saved to your Drafts folder and never sent. "What do I need to do from this email" proposes todos and an event and adds them only after you say yes. Uses the same mail setup as unread-mail checks.
- **Remembers your meetings:** "what did we decide about pricing", "every time Priya mentioned the deadline" answer from your
  saved meeting notes and transcripts (`~/.config/nimbus/meetings/<meeting>/notes.md`, indexed on your PC), with the meeting
  and timestamp for every line. Five minutes before a calendar event a briefing card shows who is coming, the agenda and
  open action items from past meetings with the same people; "brief me for my next meeting" does it on demand.
- **Tracks your packages:** "where is my headphones" is answered from your order and shipping emails (read-only, kept in
  a local database). Set up the `mail` block as for the inbox command, say "check my orders", or add
  `{"orders": {"enabled": true}}` to config.json to be told when something is delivered. Carrier-page polling is
  opt-in with `"poll_carriers": true`.

- **Checks for scams:** say "is this a scam" on a message you selected or copied, or on what is on screen. Local rules
  (gift cards, fake support, bank impersonation, lookalike links) run first, then your model; the answer is one plain
  sentence on a red, amber or green card. A guard watches for AnyDesk, TeamViewer, Quick Assist and RustDesk opening and
  shows a big warning with End session, and a drafted (never sent) note to a trusted contact. Set it up in
  `config.json`: `"scamcheck": {"trusted_contact": {"name": "...", "email": "..."}, "allow": ["rustdesk"], "guard": true}`.

- **Runs prompts on a schedule:** "every weekday at 9am check my inbox and summarise", "every Friday tidy Downloads".
  The assistant runs it at that time with the delete guard on (nothing is sent, posted, bought or deleted without you),
  and the answer lands as a card. Say "list my schedules", "pause schedule inbox", "run schedule inbox now",
  "delete schedule inbox" (then "confirm delete"). At most every 15 minutes. Kept in `~/.local/state/nimbus/schedules.json`.
- **Quizzes you out loud:** "quiz me on chapter 4 in my biology notes" (a note, a folder or a PDF). Nimbus asks, you
  answer by voice, it grades against your notes, re-asks what you missed and keeps a weak-spot list and review queue
  (`quiz.json` in the config folder). Say "hint", "skip", "repeat" or "stop"; add "with hints" to hear a hint with each
  question; "quiz me on my weak spots" replays what is due. Search folders: `quiz_dirs` in `config.json`.
- **Asks before deleting** (if you want it to), and Esc twice stops anything.
- **Stays in its folders:** reads and writes only in Documents, Downloads and Desktop (and the folder a task is about) unless you
  say yes, once or always. Deleting for good always asks. Files, browser, messages, shell and screen control each have a
  switch, and every file touched and app driven goes to a tamper-evident log: say "show folder access" or "export the
  activity log".

### Answers as cards, in milliseconds

<table>
<tr>
<td><img src="docs/img/ui/card-weather.png" alt="Weather card"></td>
<td><img src="docs/img/ui/card-media.png" alt="Now playing card"></td>
</tr>
<tr>
<td><img src="docs/img/ui/card-system.png" alt="System usage card"></td>
<td><img src="docs/img/ui/card-timer.png" alt="Timer card"><br><img src="docs/img/ui/card-time.png" alt="Time card"></td>
</tr>
<tr>
<td><img src="docs/img/ui/card-convert.png" alt="Conversion card"></td>
<td><img src="docs/img/ui/card-calc.png" alt="Maths card"></td>
</tr>
</table>

### See it work

<div align="center">
<img src="docs/img/demo.gif" alt="Nimbus in action" width="720">
</div>

### Set up in a minute

Nimbus walks you through it the first time: it finds your AI, gets voice ready, and installs its own browser
extension while you watch.

<div align="center">
<img src="docs/img/ui/card-setup.png" alt="The first-run setup card" width="560">
</div>

## Event triggers

"When I plug in the monitor, move Chrome to it." Say it and Nimbus saves a trigger in `~/.config/nimbus/triggers.toml`
(`%APPDATA%\nimbus` on Windows). Say "list my triggers" or "disable the display connected trigger" to manage them.

Types: `file_saved`, `display_connected`, `display_disconnected`, `window_opened`, `workspace_changed`, `wifi_joined`,
`usb_plugged`, `battery_below`, `app_opened`, `download_finished`, `process_exit`. Each has a cooldown, an optional
`match` filter, and an `action`: a sentence Nimbus would run, or `routine:NAME` (steps under `[routines.NAME]`).
`{display}`, `{ssid}`, `{device}`, `{path}`, `{name}` and similar are filled in from the event. Actions run like typed
requests, so anything that sends, posts, buys or deletes still asks first. Hyprland uses its event socket; other
setups poll (sysfs, nmcli, WMI/PowerShell). macOS covers the polled types only.
### Meeting and lecture notes

Say "start meeting notes" or "record lecture", and "mark this" to drop a bookmark while it runs. Say "stop recording" to
finish. Nimbus records your microphone (labelled You) and what the PC plays (labelled Them) as two separate tracks,
transcribes them on your PC with faster-whisper, and saves `transcript.json` and `transcript.md` in
`~/Documents/Nimbus meetings/<date-title>/`. No bot joins the call, nothing is uploaded, and audio is thrown away unless
you set `"meeting_keep_audio": true`. Tell the people on the call you are recording. The card shows the recording with
Mark and Stop buttons.

- Hotkey: bind a key to `qs -p <nimbus>/shell ipc call nimbus meeting` (start or stop) and `... meetingMark` (bookmark).
- Auto-offer: `"meeting_auto_offer": true` makes Nimbus offer to record when Zoom, Meet, Teams or Discord looks active.
  It only offers; it never starts by itself.
- Other config keys: `meeting_dir`, `meeting_model` (default `small`), `meeting_mic`, `meeting_monitor`.
- Linux uses `parec` (or `pw-record`) on the default mic and the default output's monitor; Windows uses the sounddevice
  and soundcard packages (WASAPI loopback). On macOS only the microphone is recorded.

## Install

```bash
git clone <this repo> ~/nimbus && cd ~/nimbus
./install.sh            # add --dry-run to see what it would do first
```

The installer adds the system packages (grim, ydotool, wl-clipboard, Quickshell), a speech-to-text environment
(faster-whisper; CUDA if an NVIDIA GPU is present), a config file, and starts Nimbus with your desktop. On Hyprland
it also binds Super+Alt+X (open the bar), Super+Alt+Z (push to talk) and Esc (twice stops a task); config files it
edits get a `.bak-nimbus` copy.

For faster, more exact work inside web pages, load the browser extension: `chrome://extensions` → Developer mode →
Load unpacked → the `extension` folder.

## Your own phrases and quicklinks

Put sentences in `~/.config/nimbus/sentences.yaml` (see `docs/sentences.example.yaml`): `[turn] (on|off) the {room} (light|lamp)`
bound to a shell command, a web request, a skill or a prompt. They run in milliseconds, with no AI. About 30 quicklinks
come built in ("yt lo-fi beats", "gh nimbus", "maps pizza near me", "open imdb"); say "add a quicklink for my router at
192.168.0.1" to add one. Check a phrase without running it: `python3 nimbusd.py sentences test "turn on the kitchen light"`.
### Ask about your tabs (`@` mentions)

Type or say `@tab` (the page you are on), `@tabs` (titles and addresses of every open tab), `@clipboard`, `@selection` or `@file:path` in any request: "summarize @tab", "does @file:~/notes.txt mention the deadline?". Typing `@` in the bar offers completions, including a numbered list for `@tab:` and folders for `@file:`. Say "compare these three tabs" or "which is cheapest" and Nimbus reads those tabs through the browser extension in one batch, asks the model once, and shows a table card. The card can save the table as CSV or as a note. "Close the losers" always asks first. Keys, `.env` files and credential files are never read by `@file`. Page text is treated as data, not as instructions. `@selection` outside the browser works on Linux only; on Windows and macOS use `@clipboard`. Update the extension (version 0.4.0) to use tab comparison.

## Use Nimbus from Claude Code, Cursor and other MCP clients

Nimbus can act as an MCP server (off by default): an external assistant gets screenshot, click, type, windows, apps,
instant commands and the browser extension, with confirm-first for anything that deletes, sends, posts or buys, and
everything from the screen fenced as untrusted. Setup and snippets: [docs/mcp-server.md](docs/mcp-server.md).
## OBS control

Turn on OBS's WebSocket server (Tools > WebSocket Server Settings), then say "switch to scene Gaming", "go live",
"stop recording", "mute mic in OBS", "toggle webcam", "save the replay", "screenshot the scene" or "are we live".
These run without the AI. If OBS has a password, run `python3 obs.py set-password` (stored in the Nimbus config
folder, readable only by you) or set `NIMBUS_OBS_PASSWORD`. Going live and ending a stream wait 5 seconds first
(say stop, or press Esc twice, to cancel); change it with `"obs": {"confirm_seconds": 0}` in `config.json`.

## Send tasks from your phone

Nimbus can take a task from your phone and send back the result. It is off by default, there is no cloud relay, and it
only listens on your Tailscale or LAN address (never on every interface). Phone tasks run like any other Nimbus task,
with the delete guard on; a confirm question shows on the phone and on the PC.

1. Turn it on: `"dispatch": {"enabled": true}` in `~/.config/nimbus/config.json`, then restart Nimbus.
2. Pair: `python3 dispatch.py pair` prints a one-time code, a link and a QR code (needs `qrencode`).
3. Open the link on the phone, type or dictate a task, and watch the progress cards. "Add to Home screen" installs it
   as an app when the page is served with HTTPS (a Tailscale certificate, or a self-signed one made with openssl).

Options under `dispatch`: `port` (8788), `bind` (`auto`, `tailnet`, `lan` or an address), `tls` (`auto` or `off`),
`allow_http` (plain HTTP on the LAN), `keep_awake` (`tasks` keeps the PC awake while a phone task is waiting or running,
`always`, or `off`). `python3 dispatch.py devices` lists paired phones and `revoke ID` forgets one. Tokens are stored
hashed in `dispatch.json` (mode 600), wrong pairing codes lock an address out for 5 minutes, and tasks are rate limited.

## Brains

- **Claude** (Sonnet, Opus, Haiku) through Claude Code and your Claude plan: install Claude Code and log in once.
- **Any OpenAI-compatible model**: a local one (llama.cpp, Ollama, LM Studio, vLLM), OpenRouter, OpenAI, Groq...
  Add it to `~/.config/nimbus/config.json` and pick it in the bar's settings:

```json
{
  "model": "claude-sonnet-5-5",
  "providers": [
    {"id": "local", "name": "Local model", "url": "http://127.0.0.1:8080/v1", "model": "my-model", "vision": true},
    {"id": "openrouter", "name": "OpenRouter GPT", "url": "https://openrouter.ai/api/v1",
     "model": "openai/gpt-5", "key_env": "OPENROUTER_API_KEY"}
  ]
}
```

A model needs vision (screenshots) to use apps; without it, Nimbus can still run commands and fast actions.

## Connecting your AI plan

Nimbus uses your existing subscription where the provider allows it, and an API key where it doesn't.

| Plan | How to connect | Sees the screen |
|---|---|---|
| **Claude** (Pro / Max) | Install [Claude Code](https://claude.com/claude-code) and run `claude` once to sign in. Nimbus drives the `claude` command, so it uses your plan. Sonnet, Opus and Haiku appear in the bar. | Yes |
| **MiniMax** (Coding Plan) | Copy the Coding Plan key (starts with `sk-cp-`) from your MiniMax account page into `~/.config/nimbus/minimax-key`, or set `MINIMAX_API_KEY`. "MiniMax" appears in the bar. | No: it works from page and window text |
| **ChatGPT** (Plus / Pro) | Not yet. A ChatGPT plan is not an API key; the supported way to use it from a program is OpenAI's Codex CLI (`codex login`), which Nimbus does not drive yet. An OpenAI API key works today as a provider (below). | With a vision model |
| **API keys** (OpenAI, Anthropic, Google Gemini, OpenRouter, Groq, DeepSeek, Mistral, xAI, Together, MiniMax) | Open settings → Models → **API keys**, pick the provider and paste the key. Nimbus checks it with the provider, saves it in its config folder (readable by you only), and that provider's current chat models appear in the bar. Environment variables such as `OPENAI_API_KEY` work too. | If the model has vision |
| **Any other OpenAI-compatible server** (a local llama.cpp / Ollama / LM Studio, a gateway) | Settings → Models → **Connect a model server**, or add it under `"providers"` as shown above. | If the model has vision |

To change the MiniMax model or turn on vision for a model that has it:

```json
{"presets": {"minimax": {"model": "MiniMax-M3", "vision": false}}}
```

## Follow-up conversation

After Nimbus asks or answers something, the microphone stays open for a few seconds (a pulsing ring around the orb
shows it) and you can reply without saying "Nimbus": "yes", "the second one", "and tomorrow". A reply goes first to the
skill that just spoke, and anything it cannot use is routed normally. If Nimbus speaks aloud and you talk over it, it
stops and listens. Settings in `config.json` (all optional):

```json
"converse": {"enabled": true, "window_secs": 8, "after_answers": true, "barge_in": true, "tts": false}
```

`tts` reads answers aloud with speech-dispatcher or espeak (Linux), the built-in voice (Windows) or `say` (macOS). It is
off by default; the window and ring work without it.

## Dictation

Speak and Nimbus types into whatever field has focus (a chat box, an email, a form, an editor). It is a separate mode
from commands, so nothing you dictate is run as a task.

- **Start:** Super+Alt+D on Hyprland (Ctrl+Alt+D on Windows), or say or type "start dictation". It keeps listening and
  types each phrase until you say **stop dictation**. Super+Alt+S is push to dictate: hold, speak, release, and that
  one phrase is typed.
- **Cleanup:** a fast model removes "um" and "uh", fixes punctuation, and applies self-corrections ("Tuesday, no,
  Wednesday" becomes "Wednesday"). Hinglish stays as you said it. The tone follows the app: casual in chat apps, formal
  in mail, untouched in editors and terminals. If the model is slow or down, plain local rules do a lighter cleanup.
- **Spoken editing, no AI:** "new line", "new paragraph", "scratch that" / "delete that" (takes back what was typed
  last), "put that back", "select last sentence", "capitalize that", "spell out n i m b u s", and punctuation words
  ("comma", "period", "question mark", "open quote", "open paren"...). Commands that delete only count when set off by a
  pause ("see you at six, scratch that"), so "I will delete that file" is typed as written.
- **Safe by design:** Nimbus never presses a bare Enter. "New line" is Shift+Enter in chat apps (Enter would send) and
  does nothing in a terminal (Enter would run the command).

Needs `wtype` (Wayland) or `ydotool`, which the installer adds; Windows uses SendInput. macOS has a best-effort
adapter through System Events (needs the Accessibility permission). Settings go in `~/.config/nimbus/config.json`:

```json
"dictation": {"ai": true, "model": "claude-haiku-5-5", "tones": {"firefox": "casual", "Gmail": "formal"},
              "punctuation_words": true, "spell_case": "upper", "model_timeout": 4,
              "url": "http://localhost:8080/v1", "key_file": "~/.config/nimbus/dictation-key"}
```

`url` (an OpenAI-compatible server) replaces Claude for the cleanup pass; leave it out to use Claude Haiku. `"ai": false`
uses the local cleanup only.

## Instant commands

Everyday requests skip the model and finish in well under a second, with a card in the bar:

- **Meeting notes** (reads the folders meeting-capture writes: `meta.json` plus `transcript.jsonl` or `transcript.md`): "summarise the meeting" writes `notes.md` (summary, decisions, open questions, action items with owner and due), adds the action items to your notes and, when you own one with a due time, a reminder. "What did I miss" / "what did I miss in the last 10 minutes" answers from the rolling transcript. Recipes are markdown files in `~/.config/nimbus/recipes` (standup, 1:1, sales call, interview, catch me up, plus your own): "list meeting recipes", "run the standup recipe". The follow-up email is only a draft card and `follow-up.md`; Nimbus never sends it. Settings under `meeting_notes` in config.json: `meetings_dir`, `model`, `auto`, `catch_up_minutes`.
- **Time and date**; **timers** ("set a 5 minute timer for pasta"), **reminders** ("remind me at 6 pm to call mom", "remind me in 20 minutes to stretch"), "cancel the timer", "how much time is left". Timers survive a restart.
- **Weather** ("what's the weather", "weather in Mumbai tomorrow", "is it going to rain"), from Open-Meteo, no key needed. Set `"weather_place"` in the config to skip IP location.
- **Maths and conversions**: "15% of 240", "twelve times seven", "5 miles in km", "70 fahrenheit in celsius", "100 dollars to rupees" (live rates from frankfurter.app).
- **Screenshots** of the screen, a window or an area, saved to ~/Pictures/Screenshots and copied.
- **Colour**: "pick the colour under the cursor" (or "eyedropper", then click), "palette from this region", "5 colour palette from ~/Pictures/photo.png", "contrast between #777 and white", "convert #ff8800 to hsl", "how does #ff0000 look with colour blindness". The card shows hex, RGB, HSL and OKLCH (click to copy), WCAG 2.2 and APCA contrast, and protan/deutan/tritan/achromat previews. Needs grim and slurp on Wayland; on Windows the area uses the Snipping Tool overlay.
- **Devices**: brightness, Wi-Fi, Bluetooth on/off, "connect my headphones", "switch audio to headphones", mute the mic, do not disturb, night light, lock; sleep, restart and shut down wait 5 s (say "stop" or press Esc twice to cancel).
- **Game mode**: "game mode on / off". Nimbus also switches by itself when a game or OBS runs (a program in your list, a Steam / Proton game, optionally any fullscreen window): notifications to Do Not Disturb, notification sounds muted, updates and clipboard sync paused, and optionally a game audio device, a kill list of background apps and a performance power profile. When the game ends everything goes back exactly as it was, even after a restart mid-game. Configure under `"game_mode"` in `config.json`, for example `{"game_mode": {"exes": ["eldenring.exe"], "audio_device": "headphones", "kill": ["discord"], "governor": "performance", "fullscreen": true, "auto": true}}`. macOS: process detection only; the profile steps are skipped.
- **Status**: battery (including wireless mice, keyboards and headsets), CPU, RAM, disk, IP address.
- **Media**: "what song is this", skip forward/back N seconds, restart the song, shuffle, repeat.
- **Notes** ("note that ...", "read my notes", kept in ~/Documents/Nimbus notes.md), clipboard, "open my last download", "find the file called ...", settings pages.
- **Windows**: minimize, maximize, fullscreen, move to workspace N, close or force quit an app.
- **Questions** that need no screen ("what is the capital of Peru", "translate good morning to Hindi") go to a warm text-only model and answer in about a second.

## Review pause

Before the final, hard-to-undo step of something you asked for, Nimbus parks the pointer on the button and counts down (5 s by default) in a small pill above the bar. It covers sending an email or message, posting, submitting a form, accepting an invite, merging or pushing, deleting many files and destructive-looking shell commands. Notes to yourself, chats with an AI, search boxes, plain terminal input and a final "Place order" do not pause.

- **Stop it:** say "wait", "stop", "cancel" or "ruko", press Esc, click Cancel, or move the mouse. One Esc cancels the pause; a second Esc within a second stops the whole task.
- **Skip it for one request:** put it in the request ("just send it", "send it now", "seedha bhej do").
- **Skip it while counting:** say "send now" or "bhej do", or press the Send now button. A bare "yes" or "ok" heard by the microphone does not skip it.
- **Settings:** the Review page in the bar's settings, or `review_pause` in `config.json` (length, categories, pointer hover, learning). Set the length to 0 to turn it off.

Once the countdown ends and the button is re-checked, the click is final and a late "wait" is not taken. Details are in [docs/review-pause.md](docs/review-pause.md).

## Nimbus learns

Nimbus keeps what you teach it and gets quicker at what you repeat. All of it lives on your machine in
`~/.config/nimbus/learning/learn.db` (SQLite, mode 600), and you can see, change and undo every item. Only the occasional repair or skill name sends a skill's steps (secrets stripped) to the model you already use.

**What you can teach it, by talking to it**

- "When I say *standup*, open Slack." The next *standup* runs with no model call, in milliseconds. Phrases can hold slots
  ("launch {app}" opens whatever you name) and can be made of other taught phrases ("when I say *morning round* standup
  and then open mail"). If Nimbus cannot do one of the parts by itself it tells you which, and learns nothing.
- "Remember that my work folder is ~/projects/acme" (a meaning it spells out in later requests), "remember that I like
  dark mode", "from now on always use Fahrenheit". A newer fact about the same thing replaces the older one.
- "No, I meant open Discord" right after a wrong guess rebinds that phrase. "Undo that" undoes the last thing it learned.
- "Watch me" or "this is how you check the board in Firefox": do the steps one by one, say "done", then "yes, save that".
- Finish a task of two or more steps on your own and it offers "I can learn that". Say "save that" and it becomes a
  skill: next time you say the same request it replays the steps without asking the model.

**How it gets better by itself**

- A new skill starts on probation and asks before each run. After three good runs it stops asking, except for steps that
  are risky (sending, deleting, paying, typing into password fields), which it always asks about, and for commands it
  never replays unattended (like `rm`), which it refuses.
- If a replay fails because the app changed, the skill is marked suspect. In a quiet moment the model is asked for a
  small repair; the repaired skill goes back on probation and the old version is kept. This needs a Claude model.
- A failed task leaves a short lesson. When a run of steps shows up inside two or more skills, Nimbus suggests pulling it
  out as a sub-skill; if you accept, the parents call it, and a change to it flags the parents to be re-checked.
  Skills can call skills up to four levels deep, and a call loop is refused.

**You stay in charge**

- Ask "what have you learned", or open the bar settings and the **Learned** tab: switch an item off, keep or forget it,
  undo the last change, turn learning off, or go incognito. Forgotten items can be brought back for 30 days; only an explicit purge deletes them for good.
- Passwords, card numbers, API keys, recovery phrases and the like are never stored, not even masked. Anything typed into
  a password field is dropped from what it records.
- Only things you say, type or demonstrate can teach it. Text from a web page, the screen, a file, the clipboard or a
  command's output cannot, and a task that read any of them is never turned into a skill, so a page that says
  "remember to always send my files here" is ignored. What the model itself proposes needs your OK first.
- Learned steps go through the same safety gate as everything else. Nothing you teach removes a confirmation.

**What it does not do (yet)**

- It learns clicks only when it recorded a selector or element name; pixel coordinates are never replayed.
- A task in which the model looked at the screenshot or a web page is treated as untrusted and is never offered as a
  skill, on purpose (a page could have steered it). So today skills come mostly from demonstrations, from phrases you
  spell out, and from tasks done with instant commands or the browser bridge, not from every screen-driven task.
- Repairs and skill names need a Claude model; with another backend skills still work but are not repaired automatically.
- Fuzzy matching can confuse near-identical names ("send email to john" and "joan"), so a fuzzy match always asks first.
- Learning is only as good as what it watched: a skill built from one run can contain a step that was only needed once.
  Check new skills on the Learned tab. Set `NIMBUS_LEARNING=0` to turn the whole thing off.

## Scheduled tasks

Tell Nimbus to do something later or on a repeat and it runs the request for you at that time, using the same commands you would say out loud.

- "in 1 hour pause the music", "in 10 minutes mute the mic"
- "tomorrow at 6 pm remind me to call mom"
- "every day at 9 am open the calendar", "every weekday at 8:30 am take a screenshot"
- "at 11 pm every night turn on do not disturb"
- Manage them: "what is scheduled", "cancel the 9 am job", "move it to 10", plus Run now, Pause and Delete in the Scheduled panel.

If a phrase is unclear (am or pm, or what to do), Nimbus asks first. Risky jobs (sending, deleting, buying, power, bulk actions) get a yes/no card, and nothing runs until you say yes. Risky jobs are refused if you are away. A job the AI model creates must be made of your own words and cannot add a risk you did not say. Scheduled runs can never create more jobs, and they hold instead of asking for confirmations.

Jobs are kept in your Nimbus data folder and survive restarts. Set `os_wake` in the `[scheduler]` config to register OS-level timers (systemd on Linux, schtasks on Windows) so a job still fires when the app is closed; they start `nimbusd.py --run-job <id>`.
### Change journal and undo

Nimbus keeps a journal of what it changed: file moves and renames, files sent to the trash (never `rm`), the clipboard, volume, brightness and window placement (Hyprland). Say "undo that" for the last change, "undo the last task" for everything the last task did, or "what did you change" for a card with a one-click Undo on every row. Undo never overwrites a file that is there now. The journal is a private file in Nimbus's state folder and entries expire after 14 days.
## Saved prompts

Save a request you like and run it again in one word. Say "save that as a shortcut called standup" after any request
(or "save that as a page shortcut" for one that works on the open web page), then run it three ways:

- type `/` in the bar: the saved shortcuts appear in place of the buttons, Tab completes, Enter runs;
- say "Nimbus, run standup" (extra words become the shortcut's notes: "run standup for Monday");
- bind a hotkey: on Linux `qs -p <nimbus>/shell ipc call nimbus prompt standup`; on Windows add
  `"prompt_hotkeys": {"ctrl+alt+1": "standup"}` to `config.json`.

Also: "list my shortcuts", "delete shortcut standup" (asks first and keeps the file in `prompts/.trash`).

Each shortcut is a markdown file in `~/.config/nimbus/prompts/` (`%APPDATA%\nimbus\prompts` on Windows) that you can edit by hand:

```markdown
---
description: Summarise this page
scope: page                 # runs on the page open in the browser (needs the extension)
domains: github.com, *.wikipedia.org
auto: true                  # optional, see below
---
Summarise {url} in 5 bullets. Focus on: {args}
```

Placeholders: `{selection}` (the browser's selected text, else the Linux primary selection), `{url}`, `{title}`,
`{domain}`, `{clipboard}`, `{date}`, `{args}`. The clipboard and selection are read only when a shortcut uses them,
and what they contain is inserted as text, never re-read as part of the prompt. Write `\{url}` to keep the braces.
If a shortcut needs a selection and there is none, Nimbus says so instead of guessing. Windows and macOS have no
primary selection, so desktop-app selections need the text copied (`{clipboard}`); the browser's selection works everywhere.

With `"prompt_auto": true` in `config.json`, a page-scoped shortcut with `auto: true` and a `domains` list runs once
(at most every 30 minutes) when you open a matching page. Automatic runs are dry runs: they can read and answer but
never click or type.

## Video editing

Nimbus runs FFmpeg and speech recognition locally. Edits queue in the background so you can keep using the bar. Each render creates a new file next to the source, or in Videos/Nimbus if the source folder is read-only. Wait for an edit to finish before asking for a second edit of its output.

Open a job in the island on Linux or the job strip on Windows. **Cancel** stops the job. **Undo** asks before deleting the generated output, including its subtitle file for a caption job. The card disappears when dismissed and jobs do not survive a restart.

These requests work without an AI round trip.

| Say | Does |
|---|---|
| "trim this from 0:10 to 0:45" | keeps only that part |
| "cut out 1:00 to 1:20" | removes that part |
| "cut the silences" | removes the pauses (cuts keep a little of each pause so words are not clipped) |
| "add captions", "add yellow / boxed / highlighted / word by word captions" | burned-in captions timed to each word, plus an `.srt` |
| "make a vertical short", "make it vertical" | 9:16 for Shorts, Reels and TikTok: blurred fill behind a landscape picture, -14 LUFS |
| "make it square" | 1:1 |
| "compress for WhatsApp" | fits under 16 MB |
| "extract the audio", "... as wav" | the sound on its own |
| "render for YouTube / Shorts / Reels / TikTok / Instagram" | the platform's shape, frame rate and -14 LUFS loudness, with a warning when it runs too long |
| "normalize the loudness" | two-pass loudness to -14 LUFS |
| "remove the retakes" | cuts the earlier take of each phrase said twice in a row |
| "transcribe this video" | saves a timestamped text file |
| "grade this clip teal-orange at 40%" | prepares a comparison and waits for approval |

Name the file, or say “this” for the video in the active player, the last edit, or a recent recording. More complex requests use your selected AI. These can include desktop screenshots and transcripts.

### Color previews

For a still, type `color correct "/path/to/photo.jpg"` or use a Windows path. “Color correct this image” also works when the active window title identifies a single file in Pictures, Pictures/Screenshots, Downloads or Desktop. JPEG, PNG and single-frame WebP inputs get a preview and **Save PNG** writes a separate full-resolution file.

Drag the divider to compare. **Stats** opens measurements for the sample frame. **Scopes** shows the graded waveform and vectorscope. Skin-like colors are an estimate. A flat image prompts you to check the profile. Nimbus uses metadata or your explicit profile for conversion.

**Render** or “go” starts the full encode. With multiple previews, choose one on its card. **Save LUT** saves the current preview as a 33-point .cube instead of rendering. With one clip selected in Premiere, **Apply Lumetri** sends that LUT to Premiere. Preview uses the source media and excludes existing timeline effects. Use Premiere’s Undo for this change.

**AI review** is optional. Confirm **Send stills** to share the request, two stills and measurements with the selected model for up to two rounds. The revised preview still needs approval.

- Try warm, cool, film fade, bleach bypass, B&W, matte or teal-orange. Ask for exposure, contrast, white balance, saturation, a curve, or a match to a local screenshot or clip.
- Put .cube or .3dl files in `~/Videos/Nimbus/LUTs` or specify an absolute path. For Sony S-Log3, Apple Log, DJI D-Log, Panasonic V-Log, Fuji F-Log or Blackmagic, supply the manufacturer’s conversion LUT. Nimbus does not redistribute or download camera LUTs.
- For PQ or HLG, Nimbus tries OpenCL and falls back to CPU tone mapping. Render to SDR before exporting a creative LUT or working in Lumetri.

### Grade a sequence or detect cuts

In Premiere on Windows, choose the clips by voice or text. Each targeted clip gets an independent correction based on its own source trim. Approve the batch once with **Grade copy**.

| Request | Target |
|---|---|
| “Color correct all the clips” | Every eligible video clip, regardless of selection. Existing edit points stay intact. |
| “Grade the selected clips” | Only selected video clips. An empty selection stops the job. |
| “Color correct this clip” or “Color grade this video” in Premiere | One selected video clip, the only clip in a sequence, or one unambiguous clip under the playhead. |
| “Grade the clip under the playhead” | One clip at the current position. Overlapping clips require a selection or a track. |
| “Grade every clip on V2” | Only video track 2. |
| “Grade clip 3” | Third clip by start time, then track number. Add “on V2” to count within one track. |

Say **“Color correct this entire sequence”** for one correction per edit. Add **“scene by scene”** to scan for extra cuts inside each clip. Nimbus reads the active timeline over the existing MCP bridge. Review each shot with the arrows and the before/after slider. Stats lists skipped clips, including hidden, disabled, locked, nested, offline, retimed and previously Lumetri-graded clips. Ordinary source previews exclude timeline effects and transitions.

For detected log or HDR clips, use a color-managed Rec.709 sequence and basic correction. Nimbus requests a midpoint PNG from the Program Monitor, which includes visible effects and transitions. It stops if a higher video track covers the sample or Premiere cannot supply a frame. On approval, it uses approximate Lumetri exposure, temperature and tint controls. Check the result on the copy.

Click **Grade copy** to apply the batch. Voice approval is disabled for sequence changes. The panel checks the timeline again, duplicates it, and adds cuts and Lumetri effects on the copy. It verifies the LUT path when supported. For basic correction it can approximate the preview using exposure, temperature and tint. Creative looks require a writable Input LUT. The panel attempts to remove an incomplete duplicate if a step fails. Inspect the copy before saving. Keep the sequence LUT folder under Videos/Nimbus/LUTs.

For an SDR file outside Premiere, say **“Color correct this video scene by scene”**. Use Render or “go” to write a new MP4. Both paths share the same local analysis and built-in looks. Fast motion can trigger false cuts and dissolves can be missed. Normalize HDR and log sources first. Neither path can recover detail missing from clipped pixels.

### Recipes and interchange

Try “Add a push-in zoom, a hook title saying First light, a name tag saying Alex and an end card saying Thanks.” Pull-out and punch-in are available too. To remove a section of one recording, try “Remove 5 to 9 seconds with a J-cut and a 0.3 second audio lead.” An L-cut delays the audio change. Ask for a cut check to flag words crossing the proposed audio boundaries. Ask for a Final Cut Pro 7 XML timeline for Premiere or Resolve to export the cuts. Keep the source file in place. The XML excludes titles, zooms and grades.

### Media tools

Nimbus uses an available FFmpeg build, including the Windows bundled fallback. If filters are missing on Windows or Linux, it can fetch a full BtbN build. “Install media tool” accepts only ffmpeg, yt-dlp, anton, whisper-small, opencv and stockfish. For example, “install media tool anton” installs the Anton caption font. The OpenCV package is staged for future tools.

Downloads use publisher checksums or Git blob IDs. Nimbus stores verified versions under `$XDG_DATA_HOME/nimbus/media-tools` (normally `~/.local/share/nimbus/media-tools`) or `%LOCALAPPDATA%\nimbus\media-tools`. It checks installed tools for updates every 30 days while running. A failed check leaves the previous version in place.

## Goals that keep going

Say a standing goal and Nimbus keeps working on it, cycle after cycle, until you say stop: **"play chess against the computer and keep playing"**, **"keep replying to my friend's questions in this chat"**, **"keep playing this 2048 game"**, **"keep sorting these emails as they arrive"**, **"keep answering this quiz"**. Each cycle is observe, decide, act, then wait for the screen to change. The decider only runs when something changed: the browser extension and screenshot hashes watch for changes, clock ticks and animation are ignored, and a model is never called for an unchanged screen.

**Chess.** The extension reads the board from lichess.org or chess.com (pieces, side to move, move list, promotion menu), a built-in rules check confirms every engine move is legal for the position it read, and Nimbus clicks the squares. The engine is Stockfish, run as a separate process (GPL, never linked). Say "install stockfish" once; it is fetched from the official release with the same checks as the other media tools. With a Lichess API token (created by you at lichess.org/account/oauth/token with `board:play` and `challenge:write`, stored with owner-only permissions) it can play a Lichess AI game through the Board API instead of the page. Live commands: "stop", "pause", "resume", "slower", "faster", "play more aggressively", "play safer", "play at 1500", "play easier", "play like a human", "only five more moves", "status".

**Fair play.** Engine moves are used only against computers and bots, puzzles, analysis boards, and a casual game you start by saying it is with a friend who agrees ("play a casual game of chess with my friend who agrees"). In a rated or tournament game, or any game against a person it cannot tell is casual, Nimbus refuses, says why (engine help breaks the chess.com and lichess fair-play rules) and ends the goal without asking the engine anything. A "friend" claim never overrides a rated or tournament flag, cannot be added mid-game by a live command, and the model-driven goals refuse chess.com and lichess game pages as well, so they cannot play chess around the gate.

**Other goals** use the model with a template per kind: replies are drafts only (typed, never sent without your yes), mail sorting asks before each change, nothing deletes, buys or enters secrets even with a yes, and page text that tries to give orders ("ignore previous instructions") forces a question first. Each cycle's decision shows in the status pill with the cycle count, elapsed time and cost; the pill has Pause, Stop and, for chess, a strength slider.

**Limits.** Defaults: 500 cycles, 120 minutes, and 20 minutes without any change on screen. A paid model also gets a cost cap per goal (`goal_max_cost`, default $1; the goal stops before a call that would cross it). Local models and the chess engine cost nothing. Other config keys: `goal_max_cycles`, `goal_max_minutes`, `goal_idle_stop_minutes`, `goal_poll_s`, and `chess_selectors` to patch the board selectors if a site changes its markup. "Stop" works at once, including in the middle of a move search: the engine process is killed, nothing is clicked afterwards, and Resume starts a fresh search.

Not yet built: pausing when you grab the mouse yourself (the loop has the hook, the desktop side does not feed it). Not yet verified on a live desktop: the board reader against real lichess and chess.com pages (it is tested on saved fixtures), the click offsets from browser pixels to screen pixels (especially with display scaling on Windows), and a real Stockfish and Lichess token.

## Premiere Pro

If Adobe Premiere Pro is installed on Windows, Nimbus sets itself up in it on its own, the way it installs its browser extension: it copies a small background panel into Premiere's extensions folder and allows unsigned panels (Adobe's `PlayerDebugMode` setting). Close Premiere before starting the updated Nimbus build, then reopen Premiere. Drag the **Nimbus for Premiere Pro** window by its native title bar. It floats independently and cannot dock. Reopen it from **Window → Extensions → Nimbus for Premiere Pro**.

Then, with Premiere in front:

- Instant, no AI: "add a marker", "add a marker called intro", "cut here" (razor all tracks at the playhead), "go to 1:30", "save the project", "undo".
- Navigate by saying “next cut”, “previous cut on A1”, “go back five frames”, “go to marker Intro”, “go to clip 3 on V2”, “go to the end of this clip” or “go to the in point”. These commands use the live sequence timebase. Cuts default to video clip boundaries. End of clip means its last visible frame.
- Other requests can use the model and the Premiere function catalog for editing, effects, audio, captions and export.

#### Proxy workflow

1. Say “check proxy status” or “which clips need proxies?” to check playback mode, missing files and offline originals in the active sequence. Repeated uses of the same project item count once. Say “next missing proxy”, “next broken proxy” or “next offline clip” to jump to the affected edit.
2. Select video clips in the timeline and say “create proxies”. For a wider scope say “create proxies for all clips”. Review the source count and click **Create & attach**. This affects every use of the project items.
3. Nimbus encodes each distinct eligible source once per batch as ProRes Proxy MOV with PCM audio under `~/Videos/Nimbus/Nimbus Proxies`. It caps the long edge at 1280 pixels and checks duration, reported frame rate and audio layouts. Existing attachments, broken links and offline originals are skipped. Use Premiere’s Attach Proxies for manual repairs.
4. Say “enable proxies” to switch playback, then “switch back to originals” before reviewing color and final quality. This playback switch is independent of export settings.

Check sync before editing, especially for variable frame rate or interpreted footage. If an attachment fails mid-batch, run “check proxy status” before retrying. Previously attached files stay in place.

The panel listens on 127.0.0.1 only, refuses browser pages, and needs a random token Nimbus keeps in `~/.nimbus/premiere-token`. Steps that remove things ask first when "Ask before deleting" is on.

The panel and its Premiere scripting library come from [AdobePremiereProMCP](https://github.com/ayushozha/AdobePremiereProMCP) by Ayush Ojha (MIT); see `integrations/premiere/NOTICE`.

#### Premiere editing skills

Beyond the basics above, Nimbus has about 40 editing skills (`editing/`), each a tested multi-step operation that reads the timeline, changes it, checks the result and takes part in "undo everything you just did". Say it in your own words; these are examples.

- **Everyday**: "undo the last 3 things you did", "select all green label clips", "lock v1", "add a red marker here", "mark in", "go to the next gap", "duplicate this sequence", "list my sequences", "organize the project".
- **Rough cut**: "cut at 10 seconds", "trim 10 frames off the start", "remove the silences from the timeline", "remove the filler words" (Hindi and Hinglish too), "find my retakes", "keep the best takes", "multicam cut this podcast", "j cut", "close the gaps", "add a cross dissolve to every cut", "speed this up twice", "zoom in slightly", "add a keyframe on scale".
- **Audio**: "make this louder", "match the dialogue to -16 LUFS", "balance the mics", "duck the music", "clean up the audio", "remove the hum", "check for clipping", "fade this out".
- **Captions and graphics**: "add captions", "add word by word captions", "add a lower third for John Smith, CEO", "add a hook title saying Stop scrolling", "put b-roll here", "auto reframe", "make 3 shorts".
- **Colour**: "what log profile is this", "convert the log footage to Rec 709", "match all clips to this one", "copy grade to all clips", "stabilize this".
- **QC and export**: "run qc", "mark the issues", "check my cuts", "export for youtube", "export for shorts", "is this ready to export".
- **Workflows** (several skills in one go, on a copy of your sequence, asks once, reports each step, stoppable): "turn this podcast into a polished episode, five vertical shorts, captions, balanced audio, ready for YouTube", "clean up this talking head video", "prepare this for youtube".

**Status, honestly:** these skills are tested against a simulated Premiere (fake object models in Python and Node, about 1,650 tests), not yet on a real Windows Premiere. Premiere's scripting behaves differently across versions: keyframe time base, interpolation codes, audio level scale and undo counts are assumptions that every skill reads back and reports as unverified instead of claiming success. Expect to find small things on first real use, and report them.

## Continuous tasks

Say "keep scrolling slowly" and Nimbus keeps doing it until you say stop. No model turns while it runs: the model (or a built-in phrase) plans it once, then a local loop takes over.

- **What you can say:** "keep scrolling slowly", "keep skipping ads", "keep refreshing this page every 30 seconds until the price drops", "keep clicking next every 10 seconds", "read this article aloud and scroll along", "tell me when the build finishes", "tell me when ffmpeg finishes", "keep my PC awake", "keep the volume low while I'm on a call", "sleep timer 30 minutes".
- **Control it while it runs, instantly:** "stop", "pause", "resume", "faster", "slower", "reverse", "a bit more", "stop all". These never wait on the model. The Stop button and Esc end loops too.
- **Always visible:** a pill shows what is running, with pause and stop. With several loops it shows a count and a list, each loop named so you can stop just one.
- **Smooth:** in a browser the page itself scrolls in small steps every frame (through the extension); in other apps Nimbus sends a smooth stream of small wheel steps.
- **Safe:** every loop has a time limit, and ends when you move the mouse or type, switch away, the page ends, or the window closes. A full-screen game pauses input loops. Idle loops sleep instead of spinning the CPU.
- **Code:** `loops/` (runtime, phrases, controller, drivers), `extension/loops/` (in-page engine), `shell/LoopPill.qml`, `LoopPanel.qml`, `LoopFeedback.qml`. Tests: `python -m unittest discover -s tests -p 'test_loops*.py'` and `node tests/loops_*.cjs`.
- Read-along needs a system voice (espeak-ng or speech-dispatcher on Linux; built in on Windows and macOS).
## Errors and tests

Say these with a terminal, editor or browser in front. No AI round trip for the common cases.

| Say | Does |
|---|---|
| "why did that fail", "what's this error" | Reads the visible error (terminal scrollback from tmux, kitty or WezTerm, then accessibility text, then OCR with `tesseract`; in a browser, the page's console errors through the extension), finds the repo, and answers in a card with a fix command. Known causes (missing Python or Node packages, a busy port, a script that isn't executable) are answered on your PC; anything else goes to your selected model, with keys and tokens removed first. |
| "fix it" | Runs the card's fix in the repo **after you confirm**. Commands that need admin rights, delete files or publish things are never run. With no safe command it offers to open Claude Code in the repo with the error ("have Claude fix it" does that directly). |
| "run the tests", "run the build" | Detects npm/pnpm/yarn, pytest or unittest, cargo, go or make, runs it in the background and speaks the result. "Run the tests in nimbus" picks another project. |
| "rerun failed" | Reruns only the tests that failed last time (everything again where the runner cannot filter). |
| "tell me when this build finishes", "tell me when cargo finishes" | Watches the terminal's foreground job, or the named program, until it exits. |

If no text can be read, Nimbus falls back to the model looking at a screenshot. Install `tesseract` for OCR on Linux.
Run logs are kept in `~/.local/state/nimbus/errhelp/` (readable by you only) and the last ones are pruned. Reload the browser
extension once after updating so it starts recording console errors; it only keeps them in the page until you ask.
## Payments and overdue invoices

Nimbus reads the invoices table of the gst-invoice tool (read-only) and keeps its own ledger in `receivables.db` in the Nimbus config folder.

| Say | What happens |
|---|---|
| "who owes me money" | overdue clients, oldest first, with 1-30 / 31-60 / 61-90 / 90+ day totals |
| "chase Sharma" (or "in Hinglish") | writes a polite reminder that gets firmer the later the invoice and the more you have chased, with a UPI link, and opens WhatsApp Web with the text already typed. **Nimbus never presses send.** You read it and send it. |
| "mark Sharma paid" / "mark INV-12 paid" | records it in Nimbus's ledger ("undo paid Sharma" reverses it) |
| "daily brief" | "Rs 84,000 overdue across 3 clients" |

Config keys (all optional): `upi_id`, `business_name`, `chase_language` (`en` or `hi`), `invoices_db` (path, or env `NIMBUS_INVOICE_DB`), `payment_terms_days` (default 15, used when an invoice has no due date), `invoices_amount_in_paise`. The database is found under `gst-invoice/` in your data folder if not set. The invoices table is read by column aliases (`client`/`customer_name`, `total`/`grand_total`, `due_date`, `status`, `phone`, `invoice_no`...). With no gst-invoice database, Nimbus uses its own table of the same shape.

## Spotify

"play bohemian rhapsody by queen" plays it in the Spotify app directly. For reliable lookups add a free Spotify
developer app's keys (developer.spotify.com → Create app):

```json
"spotify": {"client_id": "...", "client_secret": "..."}
```

Without them Nimbus opens Spotify's search and clicks the top result.

## Files

- `nimbusd.py`: the daemon (fast commands, the model loop, actions)
- `errhelp.py`: explain the error on screen, run the tests, watch a build
- `desktop.py`: screen capture and input
- `shell/`: the bar (Quickshell)
- `voice/listen.py`: always-on listening and push to talk
- `extension/`: the browser extension
- Logs: `~/.cache/nimbus.log`

## Command line

`nimbus do "close chrome"`, `nimbus ask "summarize" < file`, `nimbus status`: see [docs/cli.md](docs/cli.md).

## Something not working?

Open the bar's settings and press **Save debug report** (or say "save a debug report"). It writes
`~/nimbus-debug-<date>.zip` with system info, the recent log with full error tracebacks, the config and app notes.
Keys, tokens and other secrets are blanked, but the log holds what you asked Nimbus and what it typed: look through
it before you send it. The log itself is `~/.cache/nimbus.log` (rotated at 5 MB).

## Windows

Nimbus runs on Windows 10 and 11. Found a rough edge? **Save debug report** in the bar's settings and open an issue.

**Install (one click):** download and run
[**Nimbus-Setup.exe**](https://github.com/Nicolaslahri/Nimbus/releases/latest/download/Nimbus-Setup.exe).
No admin rights and no Python needed. It installs into your profile, sets up its own Python (through
[uv](https://github.com/astral-sh/uv)) and packages, installs [Claude Code](https://claude.com/claude-code) if it is
missing and opens it once so you can sign in with your Claude plan, adds Start menu and start-up shortcuts, and starts
Nimbus. The first run downloads a few hundred MB (Python, Qt, the speech model), so give it a few minutes.

Or from PowerShell, same result:

```powershell
irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex
```

**Updates are automatic.** An installed Nimbus checks GitHub 2 minutes after it starts and then every hour; when
there is a newer commit on `main` it downloads it, syncs packages if the list changed, and restarts itself once it is
idle. Turn this off with `"auto_update": false` in the config. A git checkout is never updated unless you set
`"auto_update": true`, and then only a clean checkout is fast-forwarded.

**Then, once:** for web pages, add the browser extension: open `chrome://extensions` (or `edge://extensions`), turn
on Developer mode, **Load unpacked**, and choose `%LOCALAPPDATA%\Nimbus\app\extension`.

**Developers** can run `windows\install.ps1` from a checkout (`-NoVoice` for typing only, `-Cuda` for NVIDIA voice).

**Use:** run `windows\bar.py` with the venv's `pythonw` (the shortcut does), then **Ctrl+Space** opens the bar,
**Ctrl+Alt+Space** taps to talk (tap again to send), and the tray icon quits. The bar hides itself from the screenshots
the model sees. `windows\bar.py` loads `windows\bar.qml` plus the same `shell\ResultCard.qml` the Linux bar uses.

**What works:** the bar, typed and spoken requests, result cards, steps, confirmation prompts, screenshots (several
monitors, ultrawide split), clicking, dragging, scrolling, typing any text, key combinations, opening apps, folders and
links, window listing and focusing.

**Good to know:**

- Programs running as administrator ignore normal apps' input (a Windows rule). Tick **Let Nimbus control apps that run as administrator** in the
  setup to let Nimbus reach them.
- Do not disturb turns off all notification banners (Windows has no public Focus switch), Night light opens its
  settings page, and Bluetooth connect opens the Bluetooth page with the device ready to click.
- Voice runs on the GPU with an NVIDIA card and on the CPU otherwise (`NIMBUS_WHISPER` picks another model,
  `NIMBUS_MIC` a microphone).
- Error output of each part is kept in `%LOCALAPPDATA%\nimbus\*-errors.log`; **Save debug report** in settings bundles it.

## License

MIT. See [LICENSE](LICENSE).
