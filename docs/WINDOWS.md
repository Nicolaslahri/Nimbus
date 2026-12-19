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
