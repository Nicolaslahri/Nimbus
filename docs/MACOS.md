# macOS groundwork

Status: untested on a real Mac. The adapter is `macsys.py`; `desktop.py` and `quick.py` route to it when
`sys.platform == "darwin"`.

## What exists
- Paths: config `~/Library/Application Support/nimbus`, state under it, log `~/Library/Logs/nimbus.log`.
- Screenshots: `screencapture -x -R x,y,w,h` (needs Screen Recording permission).
- Windows: list and focus through System Events AppleScript (needs Accessibility permission). Address is `pid:index`.
- Open URL/folder/app via `open`; clipboard (`pbcopy`/`pbpaste`), notifications, sound, volume, lock, sleep.
- `Screen` uses the main display bounds (points).

## Minimum to run the daemon + Qt bar on Mac
1. `pip install PySide6 pillow psutil` and run `windows/bar.py` (Qt/QML, platform neutral in principle). Its Win32 parts
   (capture exclusion, click-through, tray) need Cocoa equivalents.
2. `nimbusd.py` still hard-codes `WIN` vs Linux in many places (hyprctl, dbus, wl-copy, pactl). On a Mac those paths fail
   at call time; each needs a `macsys` branch. Not done here to avoid conflicts with other work on `nimbusd.py`.

## Known gaps
See `macsys.GAPS`: input injection (Quartz CGEvent), media keys/now-playing, bluetooth/wifi/brightness/DND,
Spaces switching, voice stack, `nimbusd.py` Linux-only call sites, installer/launch agent, code signing.
