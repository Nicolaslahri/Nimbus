# Nimbus user guide

Nimbus is an assistant that runs on your computer. You talk to it or type to it, and it does the thing: opens apps,
plays music, sets timers, clicks and types for you, edits video. This guide is for people who just want to use it.
No programming needed.

Contents: [Install](#1-install) · [First run](#2-first-run) · [Talking and typing](#3-talking-or-typing) ·
[What it can do](#4-what-it-can-do-40-things-to-try) · [The orb](#5-the-orb) · [Review pause](#6-the-review-pause) ·
[Permissions](#7-what-nimbus-asks-permission-for-and-why) · [Phone](#8-nimbus-on-your-phone) ·
[Privacy](#9-privacy) · [Troubleshooting](#10-when-something-goes-wrong)

---

## 1. Install

### Linux

Nimbus works on Linux desktops that use Wayland (Hyprland is the best supported).

```bash
git clone <this repo> ~/nimbus && cd ~/nimbus
./install.sh
```

The installer adds what Nimbus needs (screenshot and typing tools, the bar, speech recognition), writes a small
settings file, and makes Nimbus start with your desktop. It is safe to run again. Any settings file it changes gets
a backup copy ending in `.bak-nimbus`. Add `--no-voice` if you only want to type to it.

On Hyprland it also sets three keys:

| Key | What it does |
|---|---|
| Super+Alt+X | Opens the bar |
| Super+Alt+Z | Push to talk |
| Esc, twice | Stops whatever Nimbus is doing |

You need an AI to think for it. The easiest is Claude: install Claude Code and run `claude` once to sign in. Other
choices are in the main README ("Connecting your AI plan").

### Windows

Windows 10 and 11. Download and run **Nimbus-Setup.exe** from the project's releases page. You do not need
administrator rights or Python.

Or paste this in PowerShell:

```powershell
irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex
```

The first install downloads a few hundred MB (the speech model is part of it), so give it a few minutes. It also
installs Claude Code if it is missing and opens it once so you can sign in. Nimbus then appears in the Start menu
and starts with Windows. It checks for updates by itself and restarts when you are not using it.

| Key | What it does |
|---|---|
| Ctrl+Space | Opens the bar |
| Ctrl+Alt+Space | Tap to talk, tap again to send |
| Esc, twice | Stops whatever Nimbus is doing |

The icon in the system tray quits Nimbus.

### Browser extension (both systems)

For clicking inside web pages, load Nimbus's browser extension once: open `chrome://extensions` (or
`edge://extensions`), turn on **Developer mode**, press **Load unpacked**, and pick the `extension` folder (on
Windows: `%LOCALAPPDATA%\Nimbus\app\extension`). The first-run card helps with this.

---

## 2. First run

The first time Nimbus starts, a **setup card** walks you through three things: it finds your AI, gets voice ready
(the speech model downloads once), and sets up the browser extension. Watch the card; it ticks each step off and
goes away when everything is done.

The first time you ask for something that needs Nimbus to control the screen, it asks once:

> **Let Nimbus control your desktop?**
> In Drive mode, Nimbus can move the pointer, click, scroll and type in any app. It sends screenshots to the AI you
> picked. Press Esc twice to stop.

Press **Enable Drive** (or Enter) to allow it, or **Not now**. Your request is not lost: if you allow it, Nimbus
carries on with what you asked.

---

## 3. Talking or typing

**Typing.** Click the orb or press the open-bar key, type a request, press Enter.

**Talking, push to talk.** Press the talk key (Super+Alt+Z on Linux, Ctrl+Alt+Space on Windows), say your request,
then let go or tap again to send. Your voice is turned into text on your own computer.

**Talking, hands free.** Open Settings and switch on **Always listening**. Nimbus then listens all the time and acts
on what you say. You do not need a wake word; you can say "Nimbus, ..." at the start if you like, and it is ignored
as a greeting. Nimbus tries to tell when you are talking to it and when you are talking to someone in the room, on a
call, or singing along. When it is unsure it assumes you meant it. While you hold push to talk, always listening
pauses.

Nimbus understands English and Hindi, so Hinglish works. Say it the way you would say it to a friend.

**Stopping.** Press Esc twice (a quick double press), or hover the orb and press its stop button, or press and hold
the orb for half a second.

**Fast and slow requests.** Everyday requests (time, timers, volume, weather, screenshots, opening a site) are
understood by Nimbus itself and finish almost instantly. Anything else goes to the AI, which looks at the screen
and does it step by step, usually in a few seconds. Both kinds look the same to you. In the list below, "instant"
marks the first kind.

---

## 4. What it can do: 40 things to try

You can add "please" or start with "Nimbus," on any of these. Items marked **instant** are handled by Nimbus without
the AI. A few depend on your setup (for example, "play ... by ..." goes to the Spotify app only if Spotify is
installed). Examples marked **AI** go to the AI model, so the exact result can vary.

### Time, timers and reminders

1. `what time is it` (instant)
2. `set a 5 minute timer for pasta` (instant; timers survive a restart)
3. `remind me at 6 pm to call mom` (instant)
4. `remind me in 20 minutes to stretch` (instant)
5. `how much time is left` (instant)

### Numbers and weather

6. `what's the weather` (instant, no key needed)
7. `weather in Mumbai tomorrow` (instant)
8. `15% of 240` (instant)
9. `5 miles in km` (instant)
10. `100 dollars to rupees` (instant, live exchange rate)

### Your computer

11. `take a screenshot` (instant; saved to Pictures/Screenshots and copied)
12. `set the volume to 30 percent` (instant)
13. `volume up` (instant)
14. `mute` (instant; it switches mute on or off)
15. `turn off bluetooth` (instant)
16. `connect my headphones` (instant)
17. `brightness 50` (instant)
18. `do not disturb on` (instant)
19. `what's eating my GPU` (instant; also works for CPU and RAM)
20. `how much battery is left` (instant)
21. `lock the screen` (instant)

### Music and media

22. `play bohemian rhapsody by queen` (instant; plays in the Spotify app when it is installed)
23. `what song is this` (instant)
24. `skip forward 30 seconds` (instant)

### Web and apps

25. `open youtube` (instant)
26. `search youtube for lo-fi beats` (instant)
27. `play lo-fi beats on youtube` (instant; needs the browser extension, then starts the first result)
28. `google best pizza near me` (instant)
29. `open spotify` (instant)
30. `close chrome` (instant)
31. `move this window to desktop 2` (instant)
32. `open the settings and turn on dark mode` (AI; anything longer than opening one thing is planned by the AI)

### Messages, notes and memory

33. `message Mom on WhatsApp I'm on my way` (instant; pauses before sending, see [section 6](#6-the-review-pause))
34. `note that buy milk` (instant; saved in Documents/Nimbus notes.md)
35. `remember that I live in Pune` (instant)

### Video

36. `trim this from 0:10 to 0:45` (instant; makes a new file next to the original)
37. `cut the silences` (instant)
38. `add captions` (instant)
39. `make a vertical short` (instant)
40. `compress for WhatsApp` (instant)

Other video requests you can say: "make it square", "extract the audio", "render for YouTube", "normalize the
loudness", "transcribe this video", "remove the retakes". Edits run in the background and never touch your original.

### The same things in Hinglish

Nimbus recognises a few Hinglish phrases itself. The rest are understood by the AI.

| Say | What happens |
|---|---|
| `awaaz 30 karo` | Volume 30% (instant) |
| `volume 30 kar do` | Volume 30% (instant) |
| `awaaz badhao` | Volume up (instant) |
| `awaaz kam karo` | Volume down (instant) |
| `awaaz kitni hai` | Reads out the volume (instant) |
| `mute karo` | Mute on or off (instant) |
| `kitne baje hain` or `time kya hai` | The time (instant) |
| `naya tab kholo` | New browser tab (instant) |
| `Spotify kholo` | Opens Spotify (AI) |
| `Chrome band karo` | Closes Chrome (AI) |
| `Mom ko WhatsApp pe message karo ki main aa raha hoon` | Messages Mom (AI; pauses before sending) |
| `aaj ka mausam kaisa hai` | The weather (AI) |

In Premiere Pro, "remove the hinglish filler words" and "add hinglish captions" work too (see below).

### Premiere Pro (Windows)

If Adobe Premiere Pro is installed, Nimbus sets up a small panel in it (close Premiere first, then reopen it). With
Premiere in front, these are instant: `add a marker`, `add a marker called intro`, `cut here`, `go to 1:30`,
`save the project`, `undo`, `next cut`. Bigger jobs such as `remove the filler words`, `duck the music`,
`add captions`, `export for youtube` and `make 3 shorts` run as careful multi-step edits. The Premiere skills have
been tested against a simulated Premiere and not yet widely on real ones, so check the result and say if something
is off. The README has the full list.

---

## 5. The orb

When Nimbus is idle it is just a glowing orb on your screen, with no box around it. It can fade out after a few quiet
seconds and comes back when you hover it, speak to it or give it work.

- **Click it** (or press the open-bar key) to open the full bar. The bar folds back into the orb a few seconds after
  a task ends, when you press Esc, or when you click elsewhere.
- **Drag it** to move it. It remembers where you left it. **Right-click** puts it back in its default place.
- **Middle-click** opens a large view of the animation.
- **Hover it while Nimbus is working or listening** to get a small stop button.

The orb has a different motion for each thing Nimbus is doing, so you can tell at a glance without reading:

| What you see | What it means |
|---|---|
| Moves with your voice | Listening to you |
| An orbiting knot | Thinking |
| A different motion for each step | Taking a screenshot, clicking, typing, pressing a shortcut, scrolling, opening an app |
| Moves with its voice | Nimbus is speaking |
| A brief finish animation | Done |
| An error animation | Something failed |
| A drained rim with a ticking heart | A [review pause](#6-the-review-pause) countdown |
| Muted look | You switched on **Quiet** in Settings |

A one-line caption can fade in under the orb with the current step, "Done", or an error.

In Settings, on the **Look** tab, you can change the orb size (80 to 160), keep the full bar on screen, or turn off
the faint shade that keeps the orb readable on bright wallpapers. If you prefer less movement, switch on reduced
motion and the animation calms down.

---

## 6. The review pause

Before the last, hard-to-undo step of something you asked for, Nimbus stops for a moment. It parks the pointer on
the button, a small pill shows a countdown (5 seconds by default), and only then does it click. This covers sending
an email or message, posting, submitting a form, accepting an invite, merging or pushing code, deleting many files,
and commands that look destructive. Notes to yourself, chats with an AI, search boxes, and plain typing do not pause.

**To stop it:** say "wait", "stop", "cancel", "ruko" or "nahi", press Esc once, click Cancel, or move the mouse.
(A second Esc within a second stops the whole task.)

**To skip the wait** for one request, put it in the request: "just send it", "send it now", "no need to check",
"seedha bhej do", "bina ruke bhej do". Or while the countdown runs, say "send now" or press **Send now**.

A bare "yes" or "ok" said out loud does not skip the pause, because a microphone also hears the room. Once the
countdown ends the click is final, and a late "wait" is too late.

You can change the length, or turn off categories, on the **Review** page of Settings. Set the length to 0 to turn
the whole thing off.

---

## 7. What Nimbus asks permission for, and why

| It asks | Why |
|---|---|
| **"Let Nimbus control your desktop?"** (once) | Driving the pointer and keyboard in any app is powerful, so you say yes first. Esc twice stops it any time. |
| **"Allow this action?"** | Shown before a delete, uninstall, wipe or similar step when **Ask before deleting** is on in Settings. Allow with Enter, deny with N or Backspace. If you do not answer in 60 seconds it denies. |
| **The review pause** | A short hold before sending, posting, submitting or similar. Always on unless you turn it off. |
| **Sleep, restart, shut down, log out** | Nimbus waits 5 seconds first. Say "stop" or press Esc twice to cancel. |
| **Undoing a video edit** | It asks before deleting the file it made. |
| **Premiere steps that remove things** | Asks first when "Ask before deleting" is on. |
| **Installing media tools** | Only five named tools can be installed (ffmpeg, yt-dlp, whisper-small, anton, opencv), and each download is checked against the publisher's checksum. |
| **Apps running as administrator (Windows)** | Windows blocks normal programs from controlling these. You tick one box in setup to let Nimbus reach them. |

Nimbus never asks for your passwords. If a site wants you to sign in, do it yourself.

---

## 8. Nimbus on your phone

This part is built but is not in the main version yet. When it arrives, you will find it under **Phone access** in
Settings, and it is off until you turn it on.

What it does: type or hold-to-talk a request from your phone, watch Nimbus work, answer its questions, cancel or
send during a review pause, and share a link or photo to Nimbus. It is a web page you add to your home screen, so
nothing comes from an app store, and it works on Android and iPhone.

How it works: your phone talks straight to your PC over Tailscale (a free private network). There is no Nimbus
server in the middle and no account. You pair a phone once by scanning a QR code shown on the PC, and you can
remove it from Settings at any time. Risky actions need a press-and-hold on the phone, or you answer on the PC.
Viewing the PC screen from the phone is off unless you allow it, needs your approval on the PC each time, and shows
a light on the bar while it runs.

---

## 9. Privacy

- **Your voice stays on your computer.** Speech is turned into text locally. Nimbus does not send audio anywhere.
- **The AI sees what it needs to do your task.** When the AI looks at your screen, screenshots go to the AI you
  chose (Claude, another service, or a model on your own machine). Instant commands never leave your PC, except
  weather and currency rates, which ask Open-Meteo and frankfurter.app.
- **Nimbus does not use your camera.**
- **Your notes, reminders and what Nimbus remembers about you** (like your city) are saved on your computer.
- **Updates.** An installed Nimbus checks GitHub for new versions. Turn this off with `"auto_update": false` in the
  config.
- **Logs.** Nimbus keeps a log (`~/.cache/nimbus.log` on Linux, `%LOCALAPPDATA%\nimbus\nimbus.log` on Windows) that
  contains what you asked and what it typed. Look through it before you share it. Keys and tokens are blanked in the
  debug report, but not what you said.
- **It is open source (MIT).** You can read exactly what it does.

---

## 10. When something goes wrong

**First, save a debug report.** Open Settings and press **Save debug report**, or say "save a debug report". It
writes a zip file to your home folder with system info and the recent log. Read it before sending it to anyone.

| Problem | What to try |
|---|---|
| Nothing happens when I speak | Check that voice finished loading on the setup card. Check the right microphone is the default (or set `NIMBUS_MIC`). On a PC without an NVIDIA graphics card, speech runs on the CPU and is slower. |
| It hears things it should ignore | Switch off **Always listening** and use push to talk. |
| Nimbus says "X is not installed" | Just that: no program by that name was found. Say "install X" to get it. |
| It will not click inside a web page | Load the browser extension (section 1). |
| It cannot control one particular Windows app | The app is running as administrator. Tick the administrator box in setup. |
| The hotkey does nothing (Linux) | The installer sets keys for Hyprland. On other desktops, bind a key to open the bar yourself. |
| Spotify plays the wrong thing | Add free Spotify developer keys to the config for exact lookups (see the README). |
| Video edits fail | Nimbus needs FFmpeg. Say "install media tool ffmpeg". |
| Nimbus did something I did not want | Press Esc twice at once. Then tell it what to undo, or turn on **Ask before deleting**. |
| It asks too many "Allow this action?" questions | Turn off **Ask before deleting** in Settings. |
| The AI does not answer | Check you are signed in to your AI (for Claude, run `claude` once in a terminal). |

Still stuck? Open an issue on the project page and attach the debug report after you have read through it.
