# Nimbus on Windows

Status: the Windows code was written and unit-tested on Linux (312 tests, Windows APIs faked). It has not yet run on a
real Windows machine. Section 4 is the checklist for that first run; report failures with **Save debug report**.

## 1. Install

Requirements: Windows 10 1809 (build 17763) or newer, 64-bit (x64 or ARM64 through emulation). No admin rights and no
preinstalled Python.

| Way | Command |
| --- | --- |
| Installer | Run `Nimbus-Setup.exe` (built by `.github/workflows/windows.yml` from `windows\nimbus.iss`). |
| PowerShell | `irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 \| iex` |
| Checkout | `powershell -ExecutionPolicy Bypass -File windows\install.ps1` |

`install.ps1` switches: `-NoVoice`, `-Cuda`, `-NoFont`, `-NoStartup`, `-Elevated` (start with admin rights through a
scheduled task), `-NoClaude`, `-NoSignIn`, `-Launch`, `-DryRun`, `-Uninstall [-Purge]`. Environment: `NIMBUS_NO_VOICE`,
`NIMBUS_NO_CLAUDE`, `NIMBUS_NO_LAUNCH`, `NIMBUS_VENV`, `NIMBUS_WHISPER` (speech model).

What it puts where (all under your profile):

- `%LOCALAPPDATA%\nimbus\uv`, `\python`, `\venv`: uv, its Python 3.12 and the virtual environment.
- `%LOCALAPPDATA%\nimbus\install.log`: transcript of the install. Read it first when setup fails.
- `%APPDATA%\nimbus`: settings and memory (kept on uninstall unless you choose otherwise).
- Start menu and Start-up shortcuts (or the `Nimbus` scheduled task with `-Elevated`).

### Running a second install beside the real one (`NIMBUS_DATA`, `NIMBUS_CONFIG`)

A test clone otherwise shares `%LOCALAPPDATA%\nimbus` and `%APPDATA%\nimbus` with your real install (settings, memory,
venv, logs, timers). Set these before running `install.ps1`, `get.ps1` or Nimbus itself; they work on Windows and Linux:

- `NIMBUS_DATA`: one folder for everything Nimbus writes: the venv, `uv`, `python`, `install.log`, `nimbus.log`, bar
  settings and position, `state\` (timers), cache (places, transcripts), `media-tools\`, and `config\`.
- `NIMBUS_CONFIG`: only the config folder (`config.json`, `memory.json`, key files). Default `%NIMBUS_DATA%\config`
  when `NIMBUS_DATA` is set, else `%APPDATA%\nimbus` (Linux `~/.config/nimbus`).
- `NIMBUS_VENV` still wins for the venv location.

```powershell
$env:NIMBUS_DATA = 'C:\nimbus-test'
.\windows\install.ps1 -Launch
```

Not moved: the Start-up shortcut (`shell:startup\Nimbus.lnk`) and the Start menu entries are per user, so a second install
that enables "Start with Windows" replaces the real one's shortcut. Leave that off in a test install.

### Dependencies

`windows\requirements.txt` is the single list used by `install.ps1` and by the updater. Lower bounds only; uv picks the
newest build for Python 3.12.

- Core: Pillow, numpy, PySide6 (the bar), psutil, packaging, send2trash, mss (screen capture), imageio-ffmpeg (bundled
  ffmpeg).
- Windows only (`sys_platform == "win32"` markers): pycaw and comtypes (volume, per-app audio, UI Automation), monitorcontrol
  (brightness), pyvda (virtual desktops), winrt-* (media session, radios, toasts, notification list).
- Voice (`requirements-voice.txt`, skipped with `-NoVoice`): sounddevice, faster-whisper. With an NVIDIA GPU the installer
  also adds `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` (about 1 GB) and uses `large-v3-turbo`; otherwise `small` on CPU.
- Optional, not installed: dxcam (`NIMBUS_CAPTURE=dxcam`). Everything else lazily imports its Windows packages, so a
  missing one disables only that feature (PowerShell fallbacks exist for toasts and radios).
- Not Python: Claude Code (installed by Anthropic's own installer unless `-NoClaude`), the Material Symbols icon font
  (downloaded to `windows\fonts`; cards show names as text without it).

## 2. What is at parity with Linux

Bar and result cards (same QML), hotkeys (Ctrl+Space, Ctrl+Alt+Space), typed and spoken requests, drawing overlay,
screenshots (multi-monitor, ultrawide split, per-window capture), mouse and keyboard control with high-DPI and
multi-monitor coordinates, UI Automation grounding, window list/focus/move/close, virtual desktops, app launch
(Start menu, UWP, aliases), volume and per-app volume, media keys and now-playing, brightness, Wi-Fi/Bluetooth,
notifications and toasts, clipboard (text and files), recycle bin, reveal/open-with, system info and top processes,
browser extension helper, video editing and media tools (ffmpeg), Premiere panel setup, auto-update with rollback,
Claude CLI on Windows (npm shims, job object, tree kill), local model discovery (Ollama, LM Studio, llama.cpp).

## 3. Known gaps

- Nothing here has run on real Windows. Expect first-run breakage, especially in `win_uia.py`, `win_notifications.py`
  and the QML overlay.
- Click-to-dismiss on drawings uses per-drawing hit windows; verify that a click on a drawing does not swallow a click
  meant for the app underneath.
- Apps running as administrator ignore input from a normal Nimbus (UIPI). Use the `-Elevated` option.
- Do not disturb turns off notification banners only; Night light opens its settings page; Bluetooth connect opens the
  Bluetooth page.
- Reading the notification list needs the user's permission in Windows (Settings > Privacy > Notifications) and may be empty.
- Brightness works on external monitors only when DDC/CI is enabled in the monitor menu.
- DXGI capture (dxcam) returns nothing for protected or exclusive-fullscreen content.
- The installer is unsigned: SmartScreen shows "unknown publisher".
- ARM64: the uv build is native but some wheels (PySide6, faster-whisper's ctranslate2) may fall back or be missing.
- macOS is a separate, smaller effort: see `docs/MACOS.md`.

## 4. Manual test checklist (real Windows PC)

Tick each; note the failing step and attach **Save debug report** (bar settings) or `%LOCALAPPDATA%\nimbus\*-errors.log`.

Install
1. [ ] Run Nimbus-Setup.exe (or the PowerShell line) on a clean user. No admin prompt appears. `install.log` ends without `!!`.
2. [ ] Start menu has Nimbus; Start-up shortcut exists; the bar starts and the tray icon shows.
3. [ ] Run the installer again: it says "already there", settings kept. Run with `-DryRun`: changes nothing.
4. [ ] Claude sign-in window opens once; after signing in, a typed question gets an answer.

Bar and input
5. [ ] Ctrl+Space opens and closes the bar; it is absent from "take a screenshot and describe it" output.
6. [ ] Move the bar to a second monitor with different scaling (125% vs 100%): it stays crisp and clickable.
7. [ ] "Open Notepad and type hello": app opens, text typed. Repeat with non-ASCII text (e.g. cafe with an accent, emoji).
8. [ ] "Click the Start button", "scroll down", a drag in Paint, a key combo (Win+D then Win+D).
9. [ ] Draw on screen ("circle the clock"): drawing appears; click it to dismiss; a click next to it reaches the app below.

Voice
10. [ ] Ctrl+Alt+Space, say "what time is it", tap again: transcript and answer appear. First use triggers the mic permission.
11. [ ] At startup the voice log has one line `Speech-to-text on GPU (<card name>, CUDA): model large-v3-turbo, compute type float16` on an NVIDIA PC, or `Speech-to-text on CPU: model small, compute type int8` on others (a `GPU speech model failed, using the CPU` line before it means the CUDA libraries did not load). `NIMBUS_MIC` picks another device.

System
12. [ ] Volume up/down/mute; "mute Chrome" mutes only Chrome; play music and "pause", "next track", "what's playing".
13. [ ] Brightness (laptop panel and, if DDC/CI is on, an external monitor); Wi-Fi and Bluetooth on/off.
14. [ ] "Show a notification saying hi" (toast appears); "what notifications do I have".
15. [ ] Windows: list, focus Notepad, maximize, move to desktop 2, close. "System info" and "what uses the most memory".
16. [ ] Clipboard: copy a file in Explorer, "what's on my clipboard"; "reveal it", "delete it" goes to the Recycle Bin.
17. [ ] A path with spaces and non-Latin characters in the user name or folder opens correctly.

Apps and web
18. [ ] "Open Spotify/Calculator/Settings" (Store app and classic app); "open example.com".
19. [ ] Load the extension unpacked in Chrome/Edge (install.ps1 puts the folder on the clipboard); "what is on this page" works.
20. [ ] As a normal-privilege Nimbus, click a window running as administrator: expect it to be ignored; with `-Elevated` it works.

Media
21. [ ] "Trim the first 5 seconds of <video>" produces a file; "color correct" a photo previews and saves a PNG.
22. [ ] With Premiere installed (closed first): start Nimbus, open Premiere, Window > Extensions > Nimbus for Premiere Pro.

Lifecycle
23. [ ] Start two Nimbus instances: the second exits. Quit from tray: no python processes left; apps Nimbus launched stay open.
24. [ ] Sleep and wake the PC: hotkey and tray still work.
25. [ ] Updater: with `auto_update` true, point at a newer commit; it backs up, updates, restarts; a forced failure rolls back.
26. [ ] Uninstall from Settings > Apps: venv and shortcuts go; settings stay if you choose No; `schtasks /Query /TN Nimbus` fails.

## 5. Premiere Pro on Windows

Nimbus controls Premiere Pro through a small panel that runs inside Premiere. By default the panel and Nimbus talk over `127.0.0.1`, so they must run on the same machine. How the bridge works, what you can say, and the known limits are in [PREMIERE.md](PREMIERE.md). This page covers only the Windows install and checks.

None of this has been run against a real Premiere yet. The smoke script in [EDITING-SMOKE.md](EDITING-SMOKE.md) is how you find out what works on your build.

## What you need

- Windows 10 or 11 and Premiere Pro 26.x (older versions may work, they are not the target).
- Adobe Media Encoder, only for batch export (deliverables and product videos).
- ffmpeg. Nimbus downloads and verifies its own copy. A copy on `PATH` also works.

### Set up

1. Install Premiere Pro (the normal installer; Nimbus finds `Adobe Premiere Pro.exe` in Program Files or the `App Paths` registry key).
2. Start Nimbus. It copies the panel to `%APPDATA%\Adobe\CEP\extensions\com.nimbus.premiere` and sets `PlayerDebugMode=1` under `HKCU\Software\Adobe\CSXS.9` to `CSXS.16`, so Premiere loads an unsigned panel. A locked-down registry policy only skips the versions it blocks.
3. Restart Premiere. Open **Window > Extensions > Nimbus for Premiere Pro**. Leave the panel open while you work.
4. Open a project and a sequence, then say "premiere connection". Nimbus tells you which host and port it uses and whether the panel answers.
5. Say "check what works on this premiere" to fill the capability table, then run the smoke script.

If Premiere is open while the panel updates, Windows may refuse the folder swap. Nimbus keeps the old panel and says so. Close Premiere and try again.

### The shared token

The panel only accepts requests that carry a random token stored in `%USERPROFILE%\.nimbus\premiere-token`. The folder is restricted to your account and SYSTEM (by account SID, before the token is written). If that step cannot be applied, the folder keeps its normal permissions.

### Premiere on one machine, Nimbus on another

Possible, but not the recommended setup. Set `NIMBUS_PREMIERE_HOST` (or `host` in `%USERPROFILE%\.nimbus\premiere.json`) on the Nimbus machine, and `bind` in the same file on the laptop, then copy the token file across. Add `paths` pairs so file paths translate. Read the security note about `bind` in [PREMIERE.md](PREMIERE.md) first: the bridge can run commands inside Premiere, so use a Tailscale address and a firewall rule, never an open network.

### Which window counts as Premiere

Nimbus checks which program owns the front window, so an Explorer window titled "Premiere projects" or a browser tab about Premiere does not trigger Premiere commands. If the owner cannot be read, only the window class is trusted, never the title.

### Check the setup

Two scripts, two jobs.

Install and connection check (does not edit anything):

```
python windows\premiere_smoke.py            # full check, Premiere running
python windows\premiere_smoke.py --offline  # skip checks that need Premiere running
python windows\premiere_smoke.py --install  # install or refresh the panel first
```

Each line is PASS, FAIL or SKIP; the exit code is 1 when any check fails. On Linux and macOS the Windows-only checks fail by design.

Feature check against the live app (edits only a scratch sequence it creates): `python tools\editing_smoke.py`. See [EDITING-SMOKE.md](EDITING-SMOKE.md).

## 6. First run and the setup wizard

SmartScreen: Windows may say it does not know this app. Choose **More info**, then **Run anyway**.


When the install ends, Nimbus is already open and shows its setup wizard above the bar. You do not have to open a terminal or sign in anywhere else.

1. The installer writes `%LOCALAPPDATA%\nimbus\first-run.json` and starts the bar with `--first-run`. The file says what the installer did (`fromInstaller`, `os`, `claudeNew`, `voice`, `elevated`, `logPath`, `installedAt`). It never holds a key or a password.
2. The bar reads it, opens the wizard once, and stamps the file with `consumedAt`, so starting Nimbus again does not reopen it.
3. Only one step is required: a brain (sign in with Claude, paste an API key, or point at a local server). Everything else can be skipped and found later.
4. The microphone stays off until you allow it in the wizard. Skipping that step ("Use typing only") keeps it off. Typing always works.
5. If another program already owns Ctrl+Space or Ctrl+Alt+Space, the wizard says so, offers a free alternative, and the small card above the bar keeps saying so until you choose one.

Close the wizard at any time. Nothing is lost: the small card above the bar says how many steps are left and has a **Continue** button, and **Later** hides it until the next start.

When it works you see "Nimbus is open. Press Ctrl+Alt+Space to talk." in the installer window. Ctrl+Space opens or folds the bar. The tray icon has **Set up Nimbus**, **Settings** and **Quit**.

### Where things are

| What | Where |
| --- | --- |
| Install log (everything the installer printed) | `%LOCALAPPDATA%\nimbus\install.log` |
| Daemon and bar logs | `%LOCALAPPDATA%\nimbus\nimbus.log`, `nimbusd-errors.log`, `voice-errors.log` |
| Settings and window position | `%LOCALAPPDATA%\nimbus\settings.json`, `position.json` |
| Shortcuts you changed | `%LOCALAPPDATA%\nimbus\hotkeys.json` |
| Config, keys, memory | `%APPDATA%\nimbus` |
| Python, packages | `%LOCALAPPDATA%\nimbus\venv`, `uv`, `python` |

If the installer fails it says what went wrong in one sentence and where the log is. The window never closes on you with the reason lost: the same text is in `install.log`. The wizard's **Settings > Setup** page links to it. Run the installer again to retry; it skips what is already done, and a repair never replays the wizard.

### Run setup again

* Tray icon, then **Set up Nimbus**, reopens the wizard where you left it.
* Tray icon, then **Settings**, then **Setup**, lists every step with its state and a **Fix** or **Set up** button. **Run full setup again** replays the whole wizard.
* From a shortcut or a terminal: `pythonw windows\bar.py --setup` (wizard) or `pythonw windows\bar.py --settings setup` (Settings window).

Installer switches for scripted installs: `-NoVoice`, `-NoClaude`, `-NoStartup`, `-Elevated` (see below), `-NoPause`, and `-OpenClaudeSignin`, which opens the old Claude Code sign-in window. By default sign-in happens in the wizard.

### Apps that run as administrator

Windows does not let a normal program click or type into an app running as administrator. To control those too, tick the box in the setup program, or pass `-Elevated`. Windows asks for permission once. Nimbus then starts with administrator rights at sign-in (a scheduled task named Nimbus).

### Uninstall

Settings, Apps, Nimbus. This stops Nimbus, removes the scheduled task, the shortcuts, the Python environment and the app folder. Your config in `%APPDATA%\nimbus` stays.
