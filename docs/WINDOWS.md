# Nimbus on Windows

Windows 10 and 11. Nothing needs administrator rights, and everything lives under your own profile.

## Install

Either download `Nimbus-Setup.exe` from the releases page, or paste this into PowerShell:

```powershell
irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex
```

Both do the same thing: they fetch Python (through `uv`) and the packages into `%LOCALAPPDATA%\nimbus`, add a Start menu entry and a start-up shortcut, install Claude Code if it is missing, and start Nimbus. The first time this takes a few minutes, because the speech model is a download.

### SmartScreen

Windows may say it does not know this app. That is SmartScreen reacting to a program it has not seen many times. Choose **More info**, then **Run anyway**. The setup program says the same thing on its first page.

## First run

When the install ends, Nimbus is already open and shows its setup wizard above the bar. You do not have to open a terminal or sign in anywhere else.

1. The installer writes `%LOCALAPPDATA%\nimbus\first-run.json` and starts the bar with `--first-run`. The file says what the installer did (`fromInstaller`, `os`, `claudeNew`, `voice`, `elevated`, `logPath`, `installedAt`). It never holds a key or a password.
2. The bar reads it, opens the wizard once, and stamps the file with `consumedAt`, so starting Nimbus again does not reopen it.
3. Only one step is required: a brain (sign in with Claude, paste an API key, or point at a local server). Everything else can be skipped and found later.
4. The microphone stays off until you allow it in the wizard. Skipping that step ("Use typing only") keeps it off. Typing always works.
5. If another program already owns Ctrl+Space or Ctrl+Alt+Space, the wizard says so, offers a free alternative, and the small card above the bar keeps saying so until you choose one.

Close the wizard at any time. Nothing is lost: the small card above the bar says how many steps are left and has a **Continue** button, and **Later** hides it until the next start.

When it works you see "Nimbus is open. Press Ctrl+Alt+Space to talk." in the installer window. Ctrl+Space opens or folds the bar. The tray icon has **Set up Nimbus**, **Settings** and **Quit**.

## Where things are

| What | Where |
| --- | --- |
| Install log (everything the installer printed) | `%LOCALAPPDATA%\nimbus\install.log` |
| Daemon and bar logs | `%LOCALAPPDATA%\nimbus\nimbus.log`, `nimbusd-errors.log`, `voice-errors.log` |
| Settings and window position | `%LOCALAPPDATA%\nimbus\settings.json`, `position.json` |
| Shortcuts you changed | `%LOCALAPPDATA%\nimbus\hotkeys.json` |
| Config, keys, memory | `%APPDATA%\nimbus` |
| Python, packages | `%LOCALAPPDATA%\nimbus\venv`, `uv`, `python` |

If the installer fails it says what went wrong in one sentence and where the log is. The window never closes on you with the reason lost: the same text is in `install.log`. The wizard's **Settings > Setup** page links to it. Run the installer again to retry; it skips what is already done, and a repair never replays the wizard.

## Run setup again

* Tray icon, then **Set up Nimbus**, reopens the wizard where you left it.
* Tray icon, then **Settings**, then **Setup**, lists every step with its state and a **Fix** or **Set up** button. **Run full setup again** replays the whole wizard.
* From a shortcut or a terminal: `pythonw windows\bar.py --setup` (wizard) or `pythonw windows\bar.py --settings setup` (Settings window).

Installer switches for scripted installs: `-NoVoice`, `-NoClaude`, `-NoStartup`, `-Elevated` (see below), `-NoPause`, and `-OpenClaudeSignin`, which opens the old Claude Code sign-in window. By default sign-in happens in the wizard.

## Apps that run as administrator

Windows does not let a normal program click or type into an app running as administrator. To control those too, tick the box in the setup program, or pass `-Elevated`. Windows asks for permission once. Nimbus then starts with administrator rights at sign-in (a scheduled task named Nimbus).

## Uninstall

Settings, Apps, Nimbus. This stops Nimbus, removes the scheduled task, the shortcuts, the Python environment and the app folder. Your config in `%APPDATA%\nimbus` stays.
