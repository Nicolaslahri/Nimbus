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
- **Screenshots you can use:** "screenshot this window", "screenshot this area and annotate it" (pen, arrow, box, highlight,
  hide), "copy the last screenshot", "take a full page screenshot" (scrolls the page through the browser extension), and
  "screenshot this and send it to Rahul". Sharing to a person opens a prefilled email with the picture on the clipboard; a
  webhook or command target from `config.json` (`screenshots.targets`) always asks first.
- **Quick answers as cards:** time, weather, system info, now playing, timers and reminders that dock to a corner.
- **Helps you code:** "any GitHub notifications", "PR status", "open an issue about the login bug", "run my dev server"
  (it asks before running anything), "explain the last terminal error", "open nimbus in Cursor", "docker status".
  GitHub works after `gh auth login`, or with a token in the `github-token` file in the Nimbus config folder.
- **Remembers you:** your city, your apps, how you like things done.
- **Asks before deleting** (if you want it to), and Esc twice stops anything.
- **Uses MCP servers:** add any MCP server (a command or a URL) under Settings > Tools, or import the ones Claude Desktop and
  Claude Code already use. Nimbus offers the AI only the tools that fit the request, and anything that could change
  something asks you first. Server settings are stored in `mcp_servers.json` in the Nimbus config folder, readable only by you.
- **Sticky notes:** “make a sticky note: buy milk”, “add eggs to my sticky”, “check off milk on my sticky”, “pin my sticky”, “make my sticky pink”. Edit text and checklist items in place on the card, pick a colour, pin to keep it on screen. Stored in `stickies.json` in the Nimbus config folder. Deleting always asks first.
- **Quick actions palette:** press **Ctrl+K** in the bar (or click *Quick actions*) and type: it searches instant
  commands, widgets, apps, recent files, your routines and what you ran lately as you type. Up/Down or Tab move,
  Enter runs, Esc closes. Apps, files and routines open at once; commands go through the normal path, so consent and
  "asks before deleting" still apply. Routines are listed in `routines.json` in the Nimbus config folder:
  `{"routines": [{"name": "Morning", "steps": ["volume 30", "what's the weather"]}]}`. Only instant steps run from a
  routine; a step that needs the assistant, or that powers off or forgets something, stops it.
- **Remembers what it did:** say "repeat that" or "what did you do at 3pm", or open Settings, History to search, run again, export (JSON, CSV, Markdown) or clear. Secrets are blanked before anything is saved, and you choose what is recorded (everything, requests only, off) and for how long (7, 30, 90 days, forever). It stays on your PC, in `history.db` next to `config.json`.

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

## Make it yours

Open the bar's settings and pick the **Look** tab. Changes preview live; **Save** keeps them, closing the panel without
saving puts the saved look back.

- **Accent colour:** seven presets, or any `#rrggbb`. **Theme:** dark, light or match the system (Linux gsettings,
  the Windows registry, macOS `defaults`; unknown means dark).
- **Size** (small, medium, large) and **Compact** change the bar's width. **Position:** where you put it, or bottom,
  bottom left and right (plus top, top left and right on Linux; Windows keeps its bar at the bottom).
- **Name** and **wake word shown** change what the bar says ("Ask Cumulus anything…", "just say Cumulus"). The name
  is for display: speech is still recognised for the wake word "Nimbus".
- **Persona** is a few lines about how it should talk. It only shapes the tone of quick answers and never changes the
  rules. **Picture** swaps the avatar (PNG, JPG or WebP, up to 2 MB, copied into the config folder).

Choices live in `appearance.json` in the Nimbus config folder (readable by you only).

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

## AI widgets

Say "make me a widget that shows the Bitcoin price", "a countdown to my exam", "my GitHub pull requests", "a pomodoro
timer", or anything the data sources below can feed. The AI writes a small widget spec; Nimbus checks it, shows it as
a preview card, and only places it when you say "place it" (or press Place). Change it by voice: "make it smaller and
blue", "move it to the bottom left", "refresh every 5 minutes", "rename it to Crypto". Hard edits go back to the AI.
"Show my widgets" lists them; "remove the bitcoin widget" asks before deleting.

The widget can only use what Nimbus gives it:

- **Data sources**, the only way to get data: `clock`, `until` (a date), `crypto` (CoinGecko), `github_prs`, `weather`,
  `system` (CPU and RAM), `fx` (exchange rates), `hn` (Hacker News), `now_playing`, `pomodoro`, and `http_json` for a host
  you list yourself in `widget_hosts` in `config.json`. Each has fixed settings and a fixed host; the AI never writes a URL.
  Calls go over https to public addresses only, with no redirects. A GitHub token, if you want one, goes in the file
  `github-token` in the Nimbus config folder and is only ever sent to api.github.com.
- **Blocks** to show them: text, a big value with a trend, a list, a live countdown, a pomodoro with Start/Skip/Reset,
  progress bars and a sparkline.
- **Optional QML** for anything blocks cannot do. It is parsed before Qt sees it: one `Item` root, only Rectangle, Text,
  Row/Column/Grid/Flow, layouts, Repeater and gradients; no Process, file, network or image types, no imports, no signal
  handlers, no JavaScript blocks, and no `Qt.` call except colour helpers. It can read only `values`, `now` and `ui`.

Widgets are stored one JSON file each in `~/.config/nimbus/widgets/` (`%APPDATA%\nimbus\widgets` on Windows), readable
by you only, and checked again every time they load. Ten ready-made specs are in `widget_examples/` (Bitcoin, exam
countdown, GitHub PRs, pomodoro, weather, system monitor, USD to INR, Hacker News, a clock with custom QML, now
playing); copy one into the widgets folder to use it. The code is `widget_ai.py` (spec, sources, edits),
`widget_qml.py` (the QML sandbox) and `shell/WidgetCard.qml` (the card, shared by the Linux and Windows bars).

## Instant commands

Everyday requests skip the model and finish in well under a second, with a card in the bar:

- **Time and date**; **timers** ("set a 5 minute timer for pasta"), **reminders** ("remind me at 6 pm to call mom", "remind me in 20 minutes to stretch"), "cancel the timer", "how much time is left". Timers survive a restart.
- **Weather** ("what's the weather", "weather in Mumbai tomorrow", "is it going to rain"), from Open-Meteo, no key needed. Set `"weather_place"` in the config to skip IP location.
- **Maths and conversions**: "15% of 240", "twelve times seven", "5 miles in km", "70 fahrenheit in celsius", "100 dollars to rupees" (live rates from frankfurter.app).
- **Screenshots** of the screen, a window or an area, saved to ~/Pictures/Screenshots and copied.
- **Devices**: brightness, Wi-Fi, Bluetooth on/off, "connect my headphones", "switch audio to headphones", mute the mic, do not disturb, night light, lock; sleep, restart and shut down wait 5 s (say "stop" or press Esc twice to cancel).
- **Status**: battery (including wireless mice, keyboards and headsets), CPU, RAM, disk, IP address.
- **Media**: "what song is this", skip forward/back N seconds, restart the song, shuffle, repeat.
- **Notifications** ("what did I miss", "any notifications", "what did I miss in the last hour"). Nimbus keeps a private log
  of your desktop notifications (Linux: a read-only `dbus-monitor`; Windows: the notification listener, once Windows allows
  notification access; macOS: not available), ranks them urgent / important / normal / low, and groups them per app.
  "do not disturb for 2 hours", "quiet hours 10pm to 7am", "mute notifications from Discord", "always allow Signal" hold
  them quietly and show a summary when the quiet period ends (urgent ones still come through). This is Nimbus's own hold;
  it does not hide your desktop banners. The log (message text) is stored owner-only, kept 7 days, and "clear
  notifications" asks you to confirm. "stop capturing notifications" turns it off. Nimbus only reads notifications: it never
  replies or presses their buttons.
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

## Home Assistant

Say "connect Home Assistant", then give Nimbus the address of your Home Assistant (for example
`http://homeassistant.local:8123`) and a long-lived access token (Home Assistant: your profile, Security, Long-lived
access tokens). Both are kept only on your PC, in `homeassistant.json` next to `config.json`, readable only by you.

Then the home answers like any other instant command, in milliseconds and without an AI call:

- "turn off the bedroom light", "toggle the desk strip", "turn off the kitchen lights"
- "set AC to 24", "set the AC to cool", "dim the desk strip to 30%", "close the blinds"
- "activate movie night", "run the goodnight routine"
- "is the front door locked", "what's the AC set to", "what's the temperature in the bedroom", "which lights are on"

Names are matched loosely (rooms, typos, "lamp" for "light"). If two devices fit equally, Nimbus asks which one.
Unlocking a door or opening a garage door or gate always asks first. The answer comes as a card with a button to
flip the device. "Refresh Home Assistant devices" re-reads the home; "disconnect Home Assistant" removes the token.
## Desktop widgets
Say "add a clock widget" (or now playing, system, timers, notes, agenda) and a small card sits on your desktop, draggable and resizable. Widgets are a JSON file or a checked QML file in the config folder, with live data (timers, now playing, system stats, calendar, notes, any JSON web address) and buttons that run Nimbus commands, always asking before anything risky. Format and examples: [docs/widgets.md](docs/widgets.md).
## Modes (profiles)
A mode changes how Nimbus behaves for what you are doing. Say "gaming mode", "focus mode", "streaming mode" or "work mode" (also "turn off gaming mode", "what mode am I in", "automatic modes off"), or click one in the bar.
| Mode | Does |
|---|---|
| **Work** | Your own settings, nothing restricted. |
| **Gaming** | Do not disturb on. Push-to-talk only (the open mic is ignored). Light on resources. Ctrl+Space is freed for the game. No screen driving and no video editing. |
| **Streaming** | Do not disturb on. Push-to-talk only. Weather, notes, mail and calendar cards never show on screen, and mail, messages, notes, clipboard, lock and power commands are off. |
| **Focus** | Do not disturb on, media and weather widgets hidden, messaging off. |
**Automatic.** Nimbus looks at the running programs every few seconds. A game (a known title, an anti-cheat helper, a Steam or Proton launch, gamescope) moves it to Gaming, OBS or Streamlabs to Streaming, and it returns to your own mode a few seconds after they close. Choosing a mode yourself pins it until you say "automatic modes on". On Windows it reads the process list with `tasklist`; on Linux and macOS it reads `/proc` or `ps`. Nothing is sent anywhere.
Do not disturb is only turned off again if a mode turned it on. A mode's model is put back to your own pick when it ends.
Change or add modes in `config.json`:
```json
{"profiles": {
  "auto": true,
  "overrides": {"gaming": {"model": "claude-haiku-5-5"}},
  "custom": {"editing": {"name": "Editing", "icon": "movie", "dnd": true, "voice": "always",
                         "widgets": {"hide": ["media"]}, "hotkeys": {"toggle_bar": false},
                         "actions": {"deny": ["@messaging"]}, "resources": "low"}},
  "rules": [{"profile": "editing", "apps": ["premiere pro", "resolve"]}]
}}
```
`voice` is `"ptt"` or `"always"`; `widgets.hide` keeps proactive widgets of those card types off, `widgets.block` blocks them even when asked for; `hotkeys` can free `toggle_bar`, `push_to_talk` or `stop`; `actions` take names of actions, `quick:<name>` for instant commands, `*` wildcards, and the groups `@private`, `@messaging`, `@power`, `@heavy` and `@screen`. Set `"builtin_rules": false` to use only your own app rules. The current mode is remembered in `profile-state.json` next to `config.json`.
## Live translation
Hindi and English out of the box (any pair of 25 languages in the config), on Linux and Windows:
- **Selected text, the clipboard, or words you say**: "translate the selection to Hindi", "translate the clipboard", "translate good morning to Hindi", "how do you say thank you in Hindi". With no language named, Nimbus flips between your pair: Hindi (Devanagari or typed in Latin letters) comes out as English, English as Hindi. The result is a card with a Copy button.
- **Interpreter mode**: "start interpreter mode between Hindi and English". Every sentence you hear is translated into the other language instead of being treated as a command, until you say "stop translating". "Translate what I say to Hindi" does it for one sentence. For languages other than English and Hindi, add them to `NIMBUS_LANGS` (for example `en,hi,es`) so speech recognition listens for them.
- **Subtitles for the sound playing on the PC** (a film, a call, a stream): "show English subtitles", "translate the audio to Hindi", "stop subtitles". Speech is recognised on your PC with Whisper and drawn at the bottom of the screen. Into English it needs no model at all. Linux uses `parec`; Windows uses the `soundcard` package (in `requirements-voice.txt`); macOS needs BlackHole and `NIMBUS_LOOPBACK_DEVICE`.
The text goes to the model Nimbus already uses. To use another one, add an OpenAI-compatible endpoint to `config.json`:
`"translate": {"url": "http://localhost:8080/v1", "model": "qwen", "key_file": "~/.config/nimbus/translate-key", "pair": ["en", "hi"]}`
(the key file is a separate file, mode 600). With `argostranslate` installed and `"engine": "offline"`, nothing leaves the PC.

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

Nimbus uses an available FFmpeg build, including the Windows bundled fallback. If filters are missing on Windows or Linux, it can fetch a full BtbN build. “Install media tool” accepts only ffmpeg, yt-dlp, anton, whisper-small and opencv. For example, “install media tool anton” installs the Anton caption font. The OpenCV package is staged for future tools.

Downloads use publisher checksums or Git blob IDs. Nimbus stores verified versions under `$XDG_DATA_HOME/nimbus/media-tools` (normally `~/.local/share/nimbus/media-tools`) or `%LOCALAPPDATA%\nimbus\media-tools`. It checks installed tools for updates every 30 days while running. A failed check leaves the previous version in place.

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

## Chats

Read, summarise and answer Telegram, Discord, Slack and WhatsApp, on Linux and Windows:

- "what did Mom say", "read my messages from Raj on Telegram", "summarize my unread messages", "check my Slack"
- "message Mom that I'm late", "tell Raj on Telegram I'll be there at 5", "reply to Sam with ok thanks"
- Ask the AI to "draft a reply to Priya": it reads the chat and proposes text; nothing is sent until you press Yes.

**Nothing is ever sent without your yes.** Every message shows a confirmation card (who, which service, the exact
text) and is dropped after 60 seconds or on No/Esc. Text read from chats is treated as data, never as instructions.

Setup: Telegram, Discord and Slack use a bot or user token (`python messaging.py setup telegram` asks for it without
echoing and saves it privately in the Nimbus config folder: `~/.config/nimbus` or `%APPDATA%\nimbus`, mode 600).
Nicknames and Discord channels go in `messaging.json`:
`{"contacts": {"boss": {"service": "telegram", "chat": 12345}, "rahul": {"service": "discord", "chat": "user:5551234"}}, "discord": {"channels": {"general": "900"}}}`.
WhatsApp needs no token: it works through the browser extension in an open, linked WhatsApp Web tab (the extension also
reads Telegram Web, Discord and Slack in the browser). Telegram and Discord bots only see chats they are part of;
Telegram has no read marks, so "unread" means new since the last time you asked.

## Spotify

"play bohemian rhapsody by queen" plays it in the Spotify app directly. For reliable lookups add a free Spotify
developer app's keys (developer.spotify.com → Create app):

```json
"spotify": {"client_id": "...", "client_secret": "..."}
```

Without them Nimbus opens Spotify's search and clicks the top result.

## Cloud files and your phone

- "find the budget in Dropbox", "open my CV from Google Drive", "search OneDrive for tax return": looks in the
  provider's sync folder on your PC (Drive for desktop, OneDrive, Dropbox; also folders listed under `cloud_folders`
  in `config.json`) and opens the best match. For files that are online only, save a token in `cloud.json` in the
  Nimbus config folder (`~/.config/nimbus` or `%APPDATA%\nimbus`); those open in your browser.
- "send this file to my phone", "send my last download to my phone", "save report.pdf to Telegram saved messages":
  uses KDE Connect (Linux, or Windows with KDE Connect installed), Telegram (a bot token and chat id in `phone.json`,
  or a Telethon login for real Saved Messages), or on Windows opens Phone Link and shows the file to drag in.
  Nimbus always asks "Send ... ? Say yes" first. Both files are kept private (chmod 600) in the config folder.

### Queue, likes and mood playlists

Say "connect Spotify" once (this needs your app's `client_id` in the `spotify` block above and the redirect address
`http://127.0.0.1:8898/callback` added to the app; no client secret is used). Then:

- "queue bohemian rhapsody" or "add hello to the queue" (needs Premium and an open Spotify player, as Spotify requires)
- "like this song" (or the heart on the now-playing card)
- "make me a focus playlist" creates a private playlist from mood searches; "play a chill playlist" starts a ready-made one

Tokens live in `media-credentials.json` in the Nimbus config folder (mode 600; `%APPDATA%\nimbus` on Windows). Nothing is
ever deleted: there is no unlike or playlist removal.

## YouTube Music, Jellyfin and Plex

- "play despacito on YouTube Music" opens the song in your browser (exact match if `pip install ytmusicapi`, otherwise
  YouTube Music's search page). Pause, skip and the now-playing card work through the browser's media controls.
- "play the next episode of Severance on the TV" asks Jellyfin or Plex for the next unwatched episode and starts it on
  the open TV app whose name matches ("on the living room TV"). Set up with `python3 media_cmd.py setup jellyfin` (address,
  API key, user) or `setup plex` (address, token); the keys are asked without echo and saved with mode 600. The TV app must
  be open and signed in to the same server. `python3 media_cmd.py status` shows what is set up without printing secrets.

Now playing and the play/pause/skip buttons read every player the same way: MPRIS on Linux, the system media controls on
Windows, and Music or Spotify through AppleScript on macOS (`mediactl.py`).

## Files

- `nimbusd.py`: the daemon (fast commands, the model loop, actions)
- `desktop.py`: screen capture and input
- `shell/`: the bar (Quickshell)
- `voice/listen.py`: always-on listening and push to talk
- `extension/`: the browser extension
- Logs: `~/.cache/nimbus.log`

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
