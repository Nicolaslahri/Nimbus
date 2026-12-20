# Agent branches

Work built by agent runs lives on `agents/*` branches, one feature per branch, until it is merged into `main`.
To fix one thing later, check out its branch, fix, and merge again.

Each line gives the branch and its latest commit.

## Camera features (opt-in, local-first)

- `agents/cam-air-draw`: 16c27ae Air draw: read the screen size from Win32 on Windows instead of falling back to 1920x1080
- `agents/cam-call-check`: 8d0147f Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-camera-ledger`: 3168961 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-core`: 0a96284 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-doc-scan`: c947084 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-gesture-keys`: 1db1fe0 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-lens-translate`: d45e4e8 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-look-at-this`: 961cbbc Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-maker-helper`: 210f498 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-phone-lens`: 3bc9cd2 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-posture-coach`: 7d8f307 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-presence-pause`: 851dbfb Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-reframe-track`: 76be9f0 Camera: keep presence, finger traces and pictures out of the daemon log
- `agents/cam-sketch-to-ui`: a0bdebf Camera: keep presence, finger traces and pictures out of the daemon log

## Feature roadmap (research-picked features)

- `agents/f2-anki-flashcards`: f69533f Flashcards: accept 'called X' for the deck name
- `agents/f2-bulk-unsub`: 0d097a7 Add newsletter sweep and bulk unsubscribe
- `agents/f2-change-journal`: 24c5aee Add change journal with undo
- `agents/f2-circle-ask`: 6e8abbc Add circle-ask: drag a rectangle on the screen, then ask about just that part
- `agents/f2-clip-that`: 1fc1cf9 Add clip that: voice replay-buffer clips, named, filed per game
- `agents/f2-code-sandbox`: eb5b067 Add sandboxed code runner for data and conversion tasks
- `agents/f2-converse-mode`: f4bf8e9 Add follow-up conversation window and barge-in
- `agents/f2-custom-sentences`: cd023a9 Document custom sentences and quicklinks
- `agents/f2-dev-ports-docker`: 8a0e298 Add devops module: dev ports, Docker/Podman and homelab instant commands
- `agents/f2-dictation-mode`: eb96b38 Add dictation mode with AI cleanup and spoken editing
- `agents/f2-event-triggers`: 137fb60 Add event-triggered automations (triggers.py)
- `agents/f2-explain-error`: c9ad8f8 Explain the error on screen and run the tests
- `agents/f2-folder-grants`: 5e790e6 Add folder grants, capability switches and a hash-chained activity log
- `agents/f2-followup-snooze`: 4fa3db4 Add mail follow-up tracker and natural-language snooze
- `agents/f2-game-mode`: 29de956 Add game mode: auto profile for games and OBS with full revert
- `agents/f2-gst-invoice`: bae116b Add GST invoice generator with UPI QR
- `agents/f2-image-prep`: 5532b4a Add image prep and asset export pack instant commands
- `agents/f2-inbox-triage`: 6ab84ff Add voice inbox triage and style replies
- `agents/f2-meeting-archive`: 103217e Add meeting archive: cited Q&A over past meetings and a pre-meeting briefing card
- `agents/f2-meeting-capture`: 14e1a91 Add meeting and lecture audio capture
- `agents/f2-meeting-notes`: 93eb10e Add meeting notes: summary, decisions, action items, recipes and catch-me-up
- `agents/f2-memory-review`: 008f944 Add verified-memory review: lessons the model learns wait for approval before reaching prompts
- `agents/f2-multi-tab-ask`: d45b26e Add @tab mentions and multi-tab compare
- `agents/f2-nimbus-cli`: 6baa018 Add the nimbus command line over a private socket
- `agents/f2-nimbus-mcp-server`: c1aea1b Add Nimbus as an MCP server
- `agents/f2-obs-control`: 26f878e Add OBS control over obs-websocket v5
- `agents/f2-order-tracker`: ff3a7a1 Add order and package tracker from email
- `agents/f2-palette-picker`: ac567c5 Add eyedropper, palette and contrast check
- `agents/f2-payment-chaser`: ac9cdfe Add payment ledger and overdue chaser
- `agents/f2-phone-dispatch`: 4708166 Add phone dispatch: send Nimbus a task from your phone
- `agents/f2-quiz-me`: 307551b Add quiz me: a spoken oral exam from your notes
- `agents/f2-research-clipper`: 26ffbe6 Add research clipper: clip, cite and recall
- `agents/f2-risk-gate`: f758100 Add risk gate: plan approval, review countdown, commit recheck, spend limits
- `agents/f2-saved-prompts`: 74882e4 Add saved prompt shortcuts: /name in the bar, voice, hotkey, page-scoped skills
- `agents/f2-scam-check`: e31adf7 Add scam check and remote-access guard
- `agents/f2-scheduled-prompts`: 72b7c22 Add scheduled prompts: cron for AI tasks
- `agents/f2-screen-timeline`: 6a63001 Add opt-in local screen timeline with natural-language search
- `agents/f2-script-commands`: 0af5d9e Add drop-in script commands
- `agents/f2-selection-rewrite`: 7fba89b Add selection rewrite: presets, paste in place, one-step undo
- `agents/f2-show-me-how`: 5eae929 Add guided show-me-how walkthrough mode (tutor.py)
- `agents/f2-skill-packs`: 5b8e938 Add skill packs: install, update, remove and switch off SKILL.md packs from git or a folder
- `agents/f2-smart-breaks`: 3f2ff97 Add smart breaks: eye, stretch and water nudges that respect context
- `agents/f2-statement-ask-money`: f36b6f9 Add finance.py: local statement importer and ask-your-money
- `agents/f2-stt-vocabulary`: cfcdd2f Add STT vocabulary biasing: hotwords from app/window/custom names and fuzzy snap of misheard names
- `agents/f2-subscriptions-budget`: c76352a Add subscriptions finder, categoriser and budget alerts
- `agents/f2-universal-actions`: 784bbde Add universal actions on selection, URL or file
- `agents/f2-voice-click-overlay`: e99105c Add voice click: numbered overlay and mouse grid
- `agents/f2-voice-git`: fca1fdd Add voice git and GitHub workflow (vgit)
- `agents/f2-web-watch`: 21922f4 Add web watcher: price, restock and page-change alerts
- `agents/f2-youtube-chapters`: d24cf6b Add yt_meta: YouTube chapters, description, tags, pinned comment and title ideas from a local transcript

## Quality of life (mic, audio, hotkeys, widgets, integrations)

- `agents/qol-accessibility`: 862948d Force offscreen Qt in UI tests so no real windows open
- `agents/qol-any-api`: c91275d Force offscreen Qt in UI tests so no real windows open
- `agents/qol-any-model-api`: cb34558 Force offscreen Qt in UI tests so no real windows open
- `agents/qol-audio-out`: 0ec1c72 Force offscreen Qt in UI tests so no real windows open
- `agents/qol-history`: 266fd6e Force offscreen Qt in UI tests so no real windows open
- `agents/qol-hotkeys`: 701f74f Hotkeys: refuse Shift-only chords, which would break typing capitals everywhere
- `agents/qol-input-devices`: 8fb3e2e Mic routing: list Windows/macOS devices in a child process, open by index
- `agents/qol-int-calendar-mail`: 62cb5af Calendar/mail review fixes: https+same-host for CalDAV credentials, SMTP default 587, show reply recipient, robust unread flag
- `agents/qol-int-dev`: c0b1262 Dev tools: confirm dev-server start after a project answer; refuse cmd.exe metacharacters in editor paths
- `agents/qol-int-files-cloud`: 49c9766 Send to phone: only Nimbus's own follow-up counts as the user's yes; show the folder in the question
- `agents/qol-int-homeassistant`: 32acc5c Home Assistant review fixes: keep pasted token out of request history, lock card button can lock, confirm garage position and switch openers, no confirm bypass on 'both', unrelated phrase is not a no
- `agents/qol-int-media`: db6c5a2 Force offscreen Qt in UI tests so no real windows open
- `agents/qol-int-messaging`: 9ae20e5 WhatsApp Web: require every spoken word in the opened chat's name before typing
- `agents/qol-int-notion-todoist`: 0ff9d9e Tasks/notes review fixes: keep CRLF in Obsidian notes, atomic note writes, verify task text before ticking, chmod token file before writing
- `agents/qol-int-phone`: d1ce097 Phone: escape GSConnect variants, drop D-Bus caps without D-Bus, whole-word name match, narrower text command
- `agents/qol-mcp-client`: 6620128 MCP client review fixes: minimal child environment, cmd.exe metacharacter quoting, no unencrypted sign-in headers to remote hosts
- `agents/qol-mic-setup`: 9537a7a Force offscreen Qt in UI tests so no real windows open
- `agents/qol-notifications`: 0dea68c Notifications: stop hijacking unmute/what-happened phrases, mask verification codes, install winrt notification packages on Windows
- `agents/qol-offline-mode`: 93665e4 Force offscreen Qt in UI tests so no real windows open
- `agents/qol-profiles`: dcd0c15 Modes: Win32 process snapshot instead of tasklist, hotkey sync on the GUI thread, 'normal mode' leaves the mode
- `agents/qol-ptt-hotkey`: f73ab13 PTT: only the hotkey's own release ends listening; install Windows hook on the GUI thread
- `agents/qol-quick-actions`: e744529 Force offscreen Qt in UI tests so no real windows open
- `agents/qol-reminders`: 57db268 Reminders review: refuse unparsed dates, bare-number snooze, every hour, plural cancel, whole-word app match, notify-send arg guard
- `agents/qol-screenshot-tools`: e0d3cd2 Screenshots review: exact localhost match, no redirects for webhook tokens, friendlier share errors
- `agents/qol-themes`: db16afd Force offscreen Qt in UI tests so no real windows open
- `agents/qol-translate`: d8b2437 Translate review: leave screen requests to Claude, UTF-8 subtitles child on Windows, keep non-text clipboard, safe config write
- `agents/qol-tts-voices`: a105032 Voice output: speak replies off the emit thread, send UTF-8 to SAPI and Python engines on Windows
- `agents/qol-usage-meter`: ed14db0 Usage meter: re-saving a budget no longer repeats alerts; harden budget and price overrides
- `agents/qol-widget-ai`: bb9697b Force offscreen Qt in UI tests so no real windows open
- `agents/qol-widget-core`: 23de211 Force offscreen Qt in UI tests so no real windows open
- `agents/qol-widget-gallery`: b57d1df Force offscreen Qt in UI tests so no real windows open
- `agents/qol-widget-sticky`: 01a5c1c Add sticky notes: voice and typed commands, colours, checklists, pinning, edit in place

## Windows port

- `agents/win-apps-launch`: 12bbb85 Windows apps: index Start Menu shortcuts and Store apps, fuzzy-match them, fix open-command quoting
- `agents/win-audio-media`: 845433a Audio: honour mute on/off on Linux, keep 'mute notifications' for do-not-disturb
- `agents/win-bar-parity`: cc6bb40 Windows bar: read GetAsyncKeyState as a SHORT
- `agents/win-browser-ext`: 2ec6f60 Windows browser extension: pick the user's Chromium browser (Chrome, Edge, Brave, Vivaldi, Opera) from the registry, bind the bridge port exclusively, and tell the installer to put the extension folder on the clipboard
- `agents/win-ci-tests`: e87d0ef Fix %-d/%-I strftime on Windows in integrations; winmock always restores platform; drop line-number exemption
- `agents/win-claude-cli-win`: 9539220 Fix Job Object struct size (SchedulingClass), always use a system-prompt file behind cmd.exe
- `agents/win-clipboard-files`: 95568c5 win_files: lnk target = base+suffix, never recycle long paths (no outright delete), expand App Paths env vars
- `agents/win-daemon-core`: 54c3293 Windows daemon: typed kernel32 calls, keep launched apps out of the kill job
- `agents/win-dpi-multimon`: 49d27f5 DWM frame call with explicit argtypes; guard overlay against a screen unplugged mid-rebuild
- `agents/win-input-control`: 4a2b75b Windows input: batched Unicode typing, AltGr and more key names, cursor correction, safe key release on failure, horizontal scroll
- `agents/win-installer`: 708d8fb Setup uninstall: never evaluate the settings prompt on a silent uninstall
- `agents/win-mac-groundwork`: e7b894d macsys: tolerate windows with no title; make darwin routing test pass on Windows CI
- `agents/win-media-tools-win`: 758cc67 Make media tool installs and job cleanup robust on Windows
- `agents/win-memory-notes`: 2fc0f6b win_store: per-thread temp file so concurrent atomic writes cannot collide
- `agents/win-models-local`: de60b3b Keep /proc comm names for GPU top users on Linux
- `agents/win-notifications-win`: ec0f734 Toasts: strip XML-invalid surrogates, only disable WinRT path on ImportError
- `agents/win-overlay-drawing`: 9d4fe61 Force offscreen Qt in UI tests so no real windows open
- `agents/win-paths-encoding`: 746f7bc Windows paths and encoding: fix config folder lookups, BOM-safe config and key reads, UTF-8 everywhere
- `agents/win-perf-hotpath`: 7fc5fdb Windows hot paths: cache PowerShell path, window owner exe, no-WMI and Bluetooth lookups; in-process toasts; psutil top CPU/RAM
- `agents/win-perf-startup`: e662029 Force offscreen Qt in UI tests so no real windows open
- `agents/win-premiere-win`: f99c8dc Keep the browser exclusion in Windows Premiere window detection
- `agents/premiere2`: 35e9ea2 Premiere editing round 2: capability table, razor ladder, snapshots, notes, deliverables, ingest, export check, SRT loop, After Effects handoff, smoke script (built on mocks, not yet run on a real Premiere; hash is the base, newer commits follow)
- `agents/win-quick-cmds`: 04d0890 Windows quick commands: OneDrive-aware screenshot folder, CPU/RAM top users via psutil, real sleep instead of hibernate, clean GPU process names
- `agents/win-screenshots`: 0a730f2 Windows screen capture: mss backend with Pillow fallback, PrintWindow, cursor, benchmark
- `agents/win-setup-win`: 3004ac4 Setup checklist on Windows: detect mic, ffmpeg and voice packages, fix buttons, safer Claude sign-in
- `agents/win-system-info`: d173fce win_sysinfo: creationflags only on Windows, name fallback for unnamed GPU pids, counter-fallback test
- `agents/win-ui-automation`: 366a228 UIA: 64-bit safe foreground handle, ignore stale snapshots
- `agents/win-updater-win`: 7fb29c0 Updater: tolerate a manifest written in a non-UTF-8 code page
- `agents/win-video-win`: 3b0f6a8 Make video editing find ffmpeg and folders properly on Windows
- `agents/win-voice-win`: 6b01561 Voice on Windows: robust mic capture, CUDA fallback, UTF-8 voice log
- `agents/win-windows-mgmt`: 5d20492 win_windows: keep window walk alive on callback errors, join COM before pyvda

## Skydive parity (screen grounding, takeover, verify)

- `agents/sky-a11y-grounding`: 563faf3 Add accessibility-tree grounding for native apps
- `agents/sky-action-guard`: 5549835 Add action guard: untrusted-content fencing, rule-based confirmation policy, intent check and app blackout
- `agents/sky-macro-replay`: 890c7d9 Record, name and replay tasks without the model
- `agents/sky-takeover-step-control`: e555a92 Add mouse take-over, hard pause/resume and step-by-step mode
- `agents/sky-verify-scope`: 451dad7 Verify each action's effect and guard task scope

## Speed

- `agents/speed-api`: 0fbc5fe Pool HTTP connections for API models, remember vision refusals, order prompt for caching
- `agents/speed-bridge`: e686aeb Browser bridge: skip unchanged page reads, batch op, event-driven waits
- `agents/speed-claude-cli`: b507315 Keep one warm Claude process across tasks, publish the spare at once, faster launch env
- `agents/speed-context`: 9d5e99f Compact the per-turn note: short window and element lines, send repeats once
- `agents/speed-fastpath`: 76f5a91 Cut instant-command latency: per-request window list, cached app scan, warmed regexes
- `agents/speed-routing`: dd5d8c5 Route each request to the fastest capable path
- `agents/speed-startup`: be8a7c6 Start the daemon about 2.5x faster: lazy regexes and imports, cached discovery
- `agents/speed-ui`: 071178d Force offscreen Qt in UI tests so no real windows open
- `agents/speed-vision`: e442ad6 Faster, smaller screenshots: tuned JPEG, parallel resize, unchanged-frame reuse, per-model picture size
- `agents/speed-voice`: 0bc1ee2 Cut voice latency: probe the pause after speech, end early on short finished sentences, warm the model

## General improvements

- `agents/imp-hinglish`: c3691be Understand Hindi and Hinglish instant commands
- `agents/imp-memory`: bdc7dd3 Memory: importance, expiry, dedupe, prompt budget, safer forget
- `agents/imp-onboarding`: 3ae9146 Test my setup: diagnostic card, friendlier setup and server errors
- `agents/imp-readme`: c0f0107 Docs: audit README against the code, add command reference and troubleshooting
- `agents/imp-reliability`: f25e04c Harden the daemon against crashes and hangs
- `agents/imp-security`: 3865dc5 Security: guard shell commands, redact secrets, lock down bridge and updater
- `agents/imp-tests`: bc572cf Add routing regression suite (500+ phrases) and a robust model-reply parser
- `agents/imp-ui-polish`: faea8cc Force offscreen Qt in UI tests so no real windows open
- `agents/imp-updater`: 8c6940f Make updates atomic, verified and reversible
- `agents/imp-windows`: e8fbaea Force offscreen Qt in UI tests so no real windows open

## Day-to-day features

- `agents/feat-clipboard`: 4bef127 Add clipboard assistant: history, paste earlier copy, clean text, plain text, privacy switch
- `agents/feat-daily-brief`: 46f6281 Add the daily brief: what's my day card, optional spoken summary, and a user-set daily schedule
- `agents/feat-files`: 9ae609b Add file finder and Downloads tidy-up
- `agents/feat-focus`: 25efbb6 Add focus sessions: DND, island countdown, break nudges, summary and daily stats
- `agents/feat-layouts`: 76c65b5 Add workspace layouts: save, restore and focus mode
- `agents/feat-notes`: 8f16f64 Add quick capture notes and todos stored as Markdown
- `agents/feat-replies`: 3a976e4 Add reply drafting: draft a reply in the user's tone on a Send / Edit / Cancel card
- `agents/feat-routines`: de59fe9 Add routines: user-defined multi-step phrases
- `agents/feat-screen-text`: c51d67a Add screen text actions: OCR, translate, summarize and table-to-CSV for the screen, window or a region
- `agents/feat-system`: a597029 Add the PC helper: why is my PC slow, free up space, network check, battery and updates

## Screen-first behaviour

- `agents/screen-T1`: 1e7d4e0 Open a new tab instead of leaving a page that has text typed into it
- `agents/screen-T10`: 7ed71c1 Prompt: do not navigate away from a page with typed text
- `agents/screen-T11`: 4f65670 Small talk about Nimbus stays text-only; cap visible-text node scan
- `agents/screen-T12`: 8f57005 Keep context when a quick attempt fails; skip redundant steps; ask fewer questions
- `agents/screen-T2`: b1ff60e Keep model-planned tabs in place, limit key skip to browsers, drop 'another one' as a new-tab ask
- `agents/screen-T3`: 3590ae2 Fix extension test comparisons
- `agents/screen-T4`: 3482508 Fall back to the last-used browser when the visible workspace cannot be read
- `agents/screen-T5`: 621a2cc Review: open in a new tab when the page in front holds typed text a navigation would lose
- `agents/screen-T6`: b87529f Review: same-site no-op is exact host only; bare 'find' is not an in-page search
- `agents/screen-T7`: 335eff7 Media controls follow the player on screen
- `agents/screen-T8`: db9f805 Review: anchor the 'files' file-manager match
- `agents/screen-T9`: 26f9b52 Deictic open: Return only for the selection, not ordinals
- `agents/screen-merged`: 0cc1cb3 Verify merged screen behaviour with scenario tests; fix confirm answers shadowed by Task.answer; Hinglish new-tab fast path

## Native UI

- `agents/ui`: 7905a43 Add the native Nimbus UI: shared surfaces, Settings pages, Windows bar
- `agents/ui-linux`: f6535b1 Wire the new settings window into the Linux bar (work in progress)

## Single features

- `agents/continuous`: b7ab9a4 Wire up continuous-loop drivers, speech read-along and the on-screen loop pill
- `agents/feedback-ui`: 1bb35bb Force offscreen Qt in UI tests so no real windows open
- `agents/learning`: 08e0df5 Add self-learning system: teach, correct, remember, replay
- `agents/scheduler`: f50bd7a Add scheduled tasks: run what you ask later or on a repeat
- `agents/smart-loops`: 07ac5e0 Add smart loops: chess, Lichess and template-driven goals
- `agents/windows`: 20af73f Force offscreen Qt in UI tests so no real windows open
- `agents/extension`: 4fafb54 Rewrite the browser extension (Nimbus Hands 0.4.0) and move the bridge into its own module
- `agents/universal-checkout`: 8a52c77 Add universal checkout: orders on any site
- `agents/repo-setup`: d4a52c0 Set up a GitHub repo from a request
- `agents/arc-anim`: 6a0bad8 Finish the arc scenes: review fixes, nine mark overlays, palette and view tweaks
- `agents/quiet-install`: 0bdd79e Document installing things and when Nimbus asks first in the README
- `agents/drawing`: 637b5ab Finish drawing v2: callouts, spotlight, blur, measure, labels, pen mode, Windows overlay parity and tests (merged into main)
- `agents/arc-anim-more`: eb224e9 Add 14 new arc scenes (countdown, alarm, notebook, loop, lens, doc scan, vault, pay, code, clone, learn, music, handoff, offline)
- `agents/listening`: a9b4541 Finish the listening v2 pipeline: capture, VAD, wake word, speaker and addressee checks, supervisor, shell chip and tests
- `agents/wallet`: 0eaf9a9 Add the wallet-backed ordering flow: saved logins, cards, UPI IDs and addresses, and "order milk from Blinkit"
- `agents/onboarding`: e38c1f0 Add guided onboarding: first-run wizard, detection, first wins, Windows setup
- `agents/phone`: 6335012 Add Nimbus on your phone: installable PWA, secure gateway and PC pairing
- `agents/talkback`: fa146b1 Add optional Talkback: spoken replies with streaming TTS
- `agents/winfix`: 0c792d7 Windows port: fix the four failures from the real Windows 11 test run (fixes from the real Windows laptop run)

## extra/* (security, docs, real-log fixes, Windows under Wine)
- `extra/docs-dev
extra/docs-guide
extra/docs-readme
extra/onboarding-nodry
extra/realism-1
extra/realism-2
extra/realism-3
extra/realism-4
extra/sec-1
extra/sec-2
extra/sec-3
extra/sec-4
extra/sec-4-mcp
extra/sec-5
extra/sec-5-installer
extra/sec-6
extra/sec-7
extra/sec-7-macros
extra/sec-8
extra/sec-8-cam
extra/sec-8-shots
extra/settings-look
extra/wine-1
extra/wine-2
extra/wine-5
extra/wine-6
extra/wine3-browser
extra/wine4`: 
