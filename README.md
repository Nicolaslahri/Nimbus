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

### Change journal and undo

Nimbus keeps a journal of what it changed: file moves and renames, files sent to the trash (never `rm`), the clipboard, volume, brightness and window placement (Hyprland). Say "undo that" for the last change, "undo the last task" for everything the last task did, or "what did you change" for a card with a one-click Undo on every row. Undo never overwrites a file that is there now. The journal is a private file in Nimbus's state folder and entries expire after 14 days.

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
