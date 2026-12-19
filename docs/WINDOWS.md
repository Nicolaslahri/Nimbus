# Nimbus on Windows: Premiere Pro

Nimbus controls Premiere Pro through a small panel that runs inside Premiere and talks to Nimbus over `127.0.0.1`.

## Set up

1. Install Premiere Pro (the normal installer; Nimbus finds `Adobe Premiere Pro.exe` in Program Files or the `App Paths` registry key).
2. Start Nimbus. It copies the panel to `%APPDATA%\Adobe\CEP\extensions\com.nimbus.premiere` and sets `PlayerDebugMode=1` under `HKCU\Software\Adobe\CSXS.9` to `CSXS.16` so Premiere loads an unsigned panel. A locked-down registry policy only skips the versions it blocks.
3. Restart Premiere. Open **Window > Extensions > Nimbus**.

If Premiere is open while the panel updates, Windows may refuse the folder swap. Nimbus keeps the old panel and says so; close Premiere and try again.

## The shared token

The panel only accepts requests that carry a random token stored in `%USERPROFILE%\.nimbus\premiere-token`. The folder is restricted to your account and SYSTEM (by account SID, before the token is written). If that step cannot be applied, the folder keeps its normal permissions.

## Which window counts as Premiere

Nimbus checks which program owns the front window, so an Explorer window titled "Premiere projects" or a browser tab about Premiere does not trigger Premiere commands. If the owner cannot be read, only the window class is trusted, never the title.

## Check the setup

```
python windows\premiere_smoke.py            # full check, Premiere running
python windows\premiere_smoke.py --offline  # skip checks that need Premiere running
python windows\premiere_smoke.py --install  # install or refresh the panel first
```

Each line is PASS, FAIL or SKIP; the exit code is 1 when any check fails. On Linux and macOS the Windows-only checks fail by design.
