<div align="center">

# Nimbus

### Say it. It's done.

[**⬇ Download for Windows**](https://github.com/Nicolaslahri/Nimbus/releases/latest/download/Nimbus-Setup.exe) ·
[Linux install](#install) · [Guide](docs/GUIDE.md) · [Windows](docs/WINDOWS.md) · [Branches](docs/BRANCHES.md)

<img src="docs/img/ui/bar.png" alt="The Nimbus bar: an AI voice assistant for Linux and Windows" width="620">

</div>

Nimbus is an open-source (MIT) desktop assistant for Windows and Linux (Wayland). Talk or type, and it clicks, types, opens apps, plays music and runs your PC.
Everyday commands are answered on your PC in milliseconds with no AI call, and bigger jobs run on the AI plan you already pay for (Claude, MiniMax, an API key, or a free local model).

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

How: instant commands skip the AI; each action runs the moment it is written, while the AI is still talking; a second
AI session is primed in the background so a new task never pays the start-up cost; and speech is recognised on your
own PC (on the GPU when there is one).

## Features

Features marked (opt-in) are off until you turn them on. Most of the list below is being merged from the `integ/*`
branches into `main`; [docs/BRANCHES.md](docs/BRANCHES.md) shows what has landed.

**Core**
- Voice or text, wake word "Nimbus", always listening on your PC. Quick answers as cards: time, weather, maths, conversions, system info, now playing, timers and reminders.
- Clicks, types, fills forms, scrolls and drags in any app or web page it can see; a pointer flies to what it means, and arrows, circles and notes are drawn over your screen ([drawing](docs/drawing.md)).
- Review pause before the last hard-to-undo step (send, post, submit, delete): say "just send it" to skip it ([docs](docs/review-pause.md)). Esc twice stops anything.
- Remembers your city, apps and habits; folder grants, capability switches and a tamper-evident activity log; a change journal with undo.

**Voice and audio**
- Dictation mode with AI clean-up, follow-up conversation and barge-in, push-to-talk hotkeys, speech-vocabulary biasing for your own names.
- Mic and audio-device control (switch output, send one app to another device), live translation and subtitles, accessibility (large text, high contrast, read-aloud), offline mode, a token and cost meter.

**Screen and desktop**
- Voice click (numbered badges on everything clickable), circle-ask (drag a box, ask about just that part), eyedropper and contrast check, screenshot annotate and scrolling capture, show-me-how walkthroughs.
- Desktop widgets (JSON or QML), sticky notes, profiles (Work, Gaming, Focus), themes, a Ctrl+K quick palette, a notification centre and searchable task history.
- Opt-in local screen timeline you can search in plain words.

**Video and Premiere Pro**
- Local FFmpeg edits by voice (trim, silence cut, captions, vertical shorts, loudness, colour grade) and about 40 tested Premiere Pro skills. See [Video editing](#video-editing) and [Premiere Pro](#premiere-pro).
- Clip that (replay-buffer clips filed per game), OBS control, game mode, YouTube chapters and descriptions from your own transcript.

**Work and money**
- Voice inbox triage, replies in your own style, newsletter sweep and unsubscribe, follow-up tracker and snooze, order and package tracker.
- Meeting capture, notes and action items, and cited Q&A over past meetings; flashcards and spoken quizzes from your notes.
- GST invoices with a UPI QR, a payment ledger with an overdue chaser, subscriptions finder and budget alerts, local bank-statement import with "ask your money".
- Universal checkout: Nimbus can order, log in and reach the pay step on any site, but never pays by itself. Wallet secrets never reach the model ([docs](docs/checkout.md)).

**Connected apps**
- Spotify, YouTube Music, Jellyfin and Plex, Home Assistant, Google Drive, OneDrive and Dropbox, Todoist, Notion and Obsidian, IMAP/CalDAV mail and calendar, chat helpers, your phone (notifications, find my phone, send a file).
- Dev helpers: GitHub, Docker and Podman, dev ports, voice git, VS Code, an explain-the-error helper, a sandboxed code runner.
- Any MCP server as tools, any REST API as a connector, and Nimbus itself as an MCP server and a command line ([MCP](docs/mcp-server.md), [CLI](docs/cli.md)).

**Automation and learning**
- Custom sentences and quicklinks, drop-in script commands, saved prompt shortcuts, scheduled prompts, event triggers, skill packs (SKILL.md folders).
- Teach it by saying "when I say good morning, open gmail and calendar"; lessons wait for your approval before they reach any prompt.
- Continuous goals (watch, decide, act until you say stop) with built-in limits and fair-play guards.
- Universal installer: "install obs", "get the dark reader extension", "get this repo running", with undo ([docs](docs/installer.md)).
- Send Nimbus a task from your phone over your own network or Tailscale, no cloud relay.

**Camera** (opt-in, off by default, local-first)
- Air draw, gesture keys, document scan, lens translate, look-at-this, posture coach, presence pause, reframe tracking, phone as a lens. Every feature needs your grant, shows an indicator while the camera is open, and "camera off" always wins. No face recognition ([docs](docs/phone-lens-integration.md)).

**Safety**
- Asks before deleting, spend limits and plan approval, a scam and remote-access guard, secrets blanked from debug reports, and a first-run setup that finds your AI and your mic for you ([docs](docs/ONBOARDING.md)).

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

<div align="center">
<img src="docs/img/demo.gif" alt="Nimbus in action" width="720">
</div>

## Install

Nimbus walks you through setup the first time: it finds your AI, gets voice ready and installs its own browser
extension while you watch.

**Windows 10 / 11** (no admin rights, no Python needed; details in [docs/WINDOWS.md](docs/WINDOWS.md))
1. Download and run [**Nimbus-Setup.exe**](https://github.com/Nicolaslahri/Nimbus/releases/latest/download/Nimbus-Setup.exe). Or in PowerShell: `irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex`
2. Wait a few minutes for the first run to fetch Python, Qt and the speech model, and sign in to Claude Code when it opens (or add another AI under [Brains](#brains)).
3. Press **Ctrl+Space** to open the bar, **Ctrl+Alt+Space** to talk. Updates are automatic.

**Linux (Wayland, Hyprland tested)**
1. `git clone https://github.com/Nicolaslahri/Nimbus ~/nimbus && cd ~/nimbus`
2. `./install.sh` (adds grim, ydotool, wl-clipboard, Quickshell and a speech environment, with CUDA if an NVIDIA GPU is present; config files it edits get a `.bak-nimbus` copy).
3. Press **Super+Alt+X** to open the bar, **Super+Alt+Z** to talk, **Esc** twice to stop a task.

**macOS** has groundwork only and has never run on a real Mac: see [docs/MACOS.md](docs/MACOS.md).

For faster, more exact work inside web pages, load the browser extension: `chrome://extensions` → Developer mode →
Load unpacked → the `extension` folder. More in the [Guide](docs/GUIDE.md); branch map in [docs/BRANCHES.md](docs/BRANCHES.md).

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

## Instant commands

Everyday requests skip the model and finish in well under a second, with a card in the bar:

- **Time and date**; **timers** ("set a 5 minute timer for pasta"), **reminders** ("remind me at 6 pm to call mom", "remind me in 20 minutes to stretch"), "cancel the timer", "how much time is left". Timers survive a restart.
- **Weather** ("what's the weather", "weather in Mumbai tomorrow", "is it going to rain"), from Open-Meteo, no key needed. Set `"weather_place"` in the config to skip IP location.
- **Maths and conversions**: "15% of 240", "twelve times seven", "5 miles in km", "70 fahrenheit in celsius", "100 dollars to rupees" (live rates from frankfurter.app).
- **Screenshots** of the screen, a window or an area, saved to ~/Pictures/Screenshots and copied.
- **Devices**: brightness, Wi-Fi, Bluetooth on/off, "connect my headphones", "switch audio to headphones", mute the mic, do not disturb, night light, lock; sleep, restart and shut down wait 5 s (say "stop" or press Esc twice to cancel).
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

## Spotify

"play bohemian rhapsody by queen" plays it in the Spotify app directly. For reliable lookups add a free Spotify
developer app's keys (developer.spotify.com → Create app):

```json
"spotify": {"client_id": "...", "client_secret": "..."}
```

Without them Nimbus opens Spotify's search and clicks the top result.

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
