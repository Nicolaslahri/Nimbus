# Nimbus

A voice and typed desktop assistant for Linux (Wayland). Ask it to do something and it does it on your screen:
clicks, types, scrolls, opens apps, runs commands, plays music, and writes or draws over everything.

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
| **Any OpenAI-compatible API** (OpenAI, OpenRouter, Groq, Gemini, a local llama.cpp / Ollama / LM Studio) | Add it under `"providers"` as shown above. | If the model has vision |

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

## Credits

The result cards are styled after [PixelPerch](https://github.com/Rover1218/PixelPerch) by Rover1218 (MIT license), whose Dynamic Island widgets and weather source (Open-Meteo) were the reference.

## Windows

Nimbus also runs on Windows 10/11. This port was written without a Windows machine to test on, so expect rough edges and
please report them (**Save debug report** in the bar's settings).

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

**Updates are automatic.** An installed Nimbus checks GitHub an hour after it starts and then every 6 hours; when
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

**Known limits:**

- No on-screen drawing (arrows, circles, text) and no flying pointer yet: those events are ignored.
- Switching to virtual desktop N goes to desktop 1 with Win+Ctrl+Left and steps right; the desktops must already exist
  and it takes a moment.
- Windows of programs running as administrator ignore Nimbus (Windows blocks input into them); run Nimbus elevated if
  you need that.
- Media control, volume, brightness, timers' notifications, clipboard and screenshots in `nimbusd.py` and `quick.py`
  still call Linux tools (MPRIS, wpctl, brightnessctl, notify-send, wl-copy); on Windows those requests fail until
  they are ported.
- Voice uses the GPU if CUDA is available (`-Cuda`), otherwise a smaller model on the CPU (set `NIMBUS_WHISPER` to
  change it, `NIMBUS_MIC` to pick a microphone).
