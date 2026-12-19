# Nimbus on Windows: Premiere Pro

Nimbus controls Premiere Pro through a small panel that runs inside Premiere. By default the panel and Nimbus talk over `127.0.0.1`, so they must run on the same machine. How the bridge works, what you can say, and the known limits are in [PREMIERE.md](PREMIERE.md). This page covers only the Windows install and checks.

None of this has been run against a real Premiere yet. The smoke script in [EDITING-SMOKE.md](EDITING-SMOKE.md) is how you find out what works on your build.

## What you need

- Windows 10 or 11 and Premiere Pro 26.x (older versions may work, they are not the target).
- Adobe Media Encoder, only for batch export (deliverables and product videos).
- ffmpeg. Nimbus downloads and verifies its own copy. A copy on `PATH` also works.

## Set up

1. Install Premiere Pro (the normal installer; Nimbus finds `Adobe Premiere Pro.exe` in Program Files or the `App Paths` registry key).
2. Start Nimbus. It copies the panel to `%APPDATA%\Adobe\CEP\extensions\com.nimbus.premiere` and sets `PlayerDebugMode=1` under `HKCU\Software\Adobe\CSXS.9` to `CSXS.16`, so Premiere loads an unsigned panel. A locked-down registry policy only skips the versions it blocks.
3. Restart Premiere. Open **Window > Extensions > Nimbus for Premiere Pro**. Leave the panel open while you work.
4. Open a project and a sequence, then say "premiere connection". Nimbus tells you which host and port it uses and whether the panel answers.
5. Say "check what works on this premiere" to fill the capability table, then run the smoke script.

If Premiere is open while the panel updates, Windows may refuse the folder swap. Nimbus keeps the old panel and says so. Close Premiere and try again.

## The shared token

The panel only accepts requests that carry a random token stored in `%USERPROFILE%\.nimbus\premiere-token`. The folder is restricted to your account and SYSTEM (by account SID, before the token is written). If that step cannot be applied, the folder keeps its normal permissions.

## Premiere on one machine, Nimbus on another

Possible, but not the recommended setup. Set `NIMBUS_PREMIERE_HOST` (or `host` in `%USERPROFILE%\.nimbus\premiere.json`) on the Nimbus machine, and `bind` in the same file on the laptop, then copy the token file across. Add `paths` pairs so file paths translate. Read the security note about `bind` in [PREMIERE.md](PREMIERE.md) first: the bridge can run commands inside Premiere, so use a Tailscale address and a firewall rule, never an open network.

## Which window counts as Premiere

Nimbus checks which program owns the front window, so an Explorer window titled "Premiere projects" or a browser tab about Premiere does not trigger Premiere commands. If the owner cannot be read, only the window class is trusted, never the title.

## Check the setup

Two scripts, two jobs.

Install and connection check (does not edit anything):

```
python windows\premiere_smoke.py            # full check, Premiere running
python windows\premiere_smoke.py --offline  # skip checks that need Premiere running
python windows\premiere_smoke.py --install  # install or refresh the panel first
```

Each line is PASS, FAIL or SKIP; the exit code is 1 when any check fails. On Linux and macOS the Windows-only checks fail by design.

Feature check against the live app (edits only a scratch sequence it creates): `python tools\editing_smoke.py`. See [EDITING-SMOKE.md](EDITING-SMOKE.md).
