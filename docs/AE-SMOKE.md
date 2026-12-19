# After Effects smoke test: run it on the Windows laptop

`tools/ae_smoke.py` runs every Nimbus After Effects feature against the live After Effects and tells you what works. Nothing in Nimbus has run on a real After Effects yet, so this script is how we find out. How the features work is in [AFTER-EFFECTS.md](AFTER-EFFECTS.md). The Premiere equivalent is [EDITING-SMOKE.md](EDITING-SMOKE.md).

It prints PASS, FAIL or SKIP for each check, with the time in milliseconds. It also saves every raw answer from After Effects, so the answers can be turned into tests later. Expect 10 to 30 minutes on the first run. The render checks and the latency test are the slow part.

## Before you run it

1. Windows, After Effects 2022 or newer (the target is 2026), Nimbus installed (it provides Python), and the panel installed. If you are not sure, run with `--install` (below), then restart After Effects.
2. Open After Effects. Open **Window > Extensions > Nimbus for After Effects** and leave it open.
3. Open a project and save it once (File > Save). Some checks (project copy, render, send to Premiere) need a saved project and SKIP without one. A new empty project is fine, but use a copy of a real project if you want the checks to see real data. The script only adds items it names "Nimbus Smoke".
4. Turn on **Edit > Preferences > Scripting & Expressions > Allow Scripts To Write Files And Access Network** (newer builds: **Edit > Settings**). When it is off, the checks that need it SKIP and the exact menu path is printed.
5. Close any dialog in After Effects, and let any render or preview finish. An open dialog makes calls time out. The failure text says so.
6. Put ffmpeg on `PATH`. The script uses it to make a 2 second test clip. Without ffmpeg only the clip is skipped.
7. Make the four output templates ([AFTER-EFFECTS.md](AFTER-EFFECTS.md), "The four output templates"), or the render checks will say which ones are missing. That is information, not a failure.
8. Run it from the Nimbus folder, in a normal PowerShell window (not admin).

You do not need to prepare footage.

## Commands

```
python tools\ae_smoke.py                  # every check (see the note on --render below)
python tools\ae_smoke.py --list           # list the checks, touch nothing
python tools\ae_smoke.py --read-only      # no scratch comp; checks that edit are skipped
python tools\ae_smoke.py --only easing    # only checks whose file, feature or name contains "easing"
python tools\ae_smoke.py --render         # also any check flagged as needing aerender
python tools\ae_smoke.py --install        # install or refresh the panel first (then restart After Effects)
python tools\ae_smoke.py --json out.json  # where the report goes (default ae-smoke-<date>.json here)
python tools\ae_smoke.py --no-record      # do not write the fixture files
python tools\ae_smoke.py --host H --port P   # a panel on another machine
```

A good order the first time: `--list`, then `--read-only` (safe, nothing is edited), then the full run with `--render`, then `--only` for anything that failed.

Media Encoder: the check "queue in Media Encoder" starts a real encode in AME, so it SKIPs unless you set `NIMBUS_SMOKE_AME=1` first (PowerShell: `$env:NIMBUS_SMOKE_AME=1`). Cancel the job in AME afterwards.

About `--render`: the runner skips a check marked as needing aerender unless you pass it. At the time of writing the four render checks are not marked, so they run in a default run too. They render about one second of the scratch comp, and the second one starts two renders at once to see what the licence allows. `--list` shows the flags each check carries.

## What it does, in order

1. Environment checks: platform, After Effects found, aerender found, panel installed and current, `PlayerDebugMode` keys, token present (its value is never printed), ffmpeg.
2. Connect and ping the panel 20 times.
3. Read the setup probe (`aeSetupProbe`): version, the scripting file preference, expression engine, aerender, templates and capability keys.
4. Load every `tools/smoke_checks/ae_*.py` file. A broken file is one FAIL row, never a crash.
5. Build the scratch comp **Nimbus Smoke**: 1920 x 1080, 30 fps, 10 seconds, with two solids, a text layer and a shape layer. If ffmpeg is available it also imports the test clip, with its own comp called "Nimbus Smoke Clip".
6. Run the checks. A check that edits runs only while the scratch comp is the active comp. Before every call that is not a read, the script asks After Effects which comp is active and refuses if it is not a "Nimbus Smoke" comp. Your own comps are never touched.
7. Print the table, a per feature summary and a latency table.
8. Clean up (see below).
9. Write the report and exit with code 1 if anything failed.

## What it creates

| What | Where | Removed at the end? |
|---|---|---|
| Comp `Nimbus Smoke` and its layers | the project | yes |
| Comp `Nimbus Smoke Clip` (from the test clip) | the project | yes |
| Comp `Nimbus Smoke Template`, a nested `Nimbus Smoke Badge`, and the product comps `Nimbus Smoke Template - smoke-1` and so on, from the product video checks | the project, folder `Products` | the product video checks remove them themselves. If a check fails half way, delete the comps called "Nimbus Smoke*" by hand |
| The test clip's footage item | the project, folder `From Premiere` | **no**. Delete the item by hand if you mind |
| The test clip file `nimbus_smoke_30.mp4` | `%USERPROFILE%\.nimbus\smoke` | no (it is small and reused) |
| A project copy from the project copy check | `Nimbus Backups` next to your project | no |
| Test renders | a temp folder, or `Videos\Nimbus\AE Renders` | no (they are small, one second) |
| A sequence `Nimbus Smoke` in Premiere | only if the Premiere panel answers, for the send to Premiere check | no. Delete it by hand |
| Fixture files | `tests\fixtures\real\ae\*.json` | no, they are the output |
| The report | `ae-smoke-<date>.json` | no |

The only deletes the script does are comps it created: at the end the scratch comp and the clip's comp (by id, and only when the name starts with "Nimbus Smoke"), and, inside the product video checks, the template and product comps those checks built. No media file and no project file is ever deleted. The project is not saved by the script, except that one check saves a project copy when scripts may write files.

## How to read the output

Each line is `name | status | ms | detail`.

- **PASS** means the call ran and the answer read back correctly. The detail says what happened.
- **FAIL** means a call raised an error, or After Effects' answer did not match what was planned. Send these first. If the detail says a dialog may be open, close it and run again.
- **SKIP** means the check could not run, and the detail says why (no ffmpeg, preference off, project not saved, not run with `--render`, a feature this version does not have). A SKIP is not a failure.

Some checks test a way of doing something that may not exist on your build. For example, if a check finds that a call is missing, it says SKIP with that reason, and Nimbus uses its fallback. That is information, not a failure. Some rows say `VERIFY ON LAPTOP` in the detail: the call worked, but the value is one we wanted to see with our own eyes.

### The latency numbers

The `ms` column is how long the call took through the bridge, including After Effects' own work. The latency table at the end shows p50 and p95 (the middle and the slow end), and the max, for:

- `ping` while idle (the cost of the bridge itself)
- `aeSnapshot` light and full, with 10, 100 and 300 layers
- one batched 50 step `aeBatch` against 50 single calls (this shows how much batching saves)

Our target for a simple command is under 150 ms of Nimbus's own work. We do not know the real numbers yet. This table is the first measurement. A large gap between p50 and p95 usually means After Effects was busy (a preview was rendering).

The last line says `RESULT: all good` or how many checks failed, and how many passed and skipped.

## What to send back

1. In PowerShell, from the Nimbus folder:

   ```
   Compress-Archive -Path ae-smoke-*.json, tests\fixtures\real\ae -DestinationPath nimbus-ae-smoke-results.zip
   ```

2. Also send the output of `aerender -help`. The render check saves it for you at `%TEMP%\nimbus_aerender_help.txt` (the check's detail line gives the exact path). If that file is not there, run this yourself:

   ```
   & "C:\Program Files\Adobe\Adobe After Effects 2026\Support Files\aerender.exe" -help > aerender-help.txt
   ```

   Change the folder to match your install. This tells us which flags (`-mfr`, `-mp`, `-reuse`, `-continueOnMissingFootage`) your aerender accepts, which Nimbus will not guess.
3. Tell us:
   - the After Effects version and build (Help > About After Effects), and the Windows version,
   - whether the expression engine is JavaScript or Legacy (File > Project Settings > Expressions),
   - the exact text of any licence message `aerender` printed,
   - anything you saw on screen that the script cannot see, for example a dialog that flashed,
   - whether the scratch comp looked right when it was built.
4. Send `nimbus-ae-smoke-results.zip`.

The script removes your user name, your user folder paths, long hex strings (token like values), your project name and the name of your active comp from the fixtures and the report. It does **not** remove layer names, clip names or file names from your own project, so look through the files first if those are private. The token is never written.

## When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| `platform` SKIP | After Effects runs on Windows or macOS only | Run it on the laptop |
| `aftereffects module` FAIL | Python cannot import `aftereffects.py` | Run from the Nimbus folder |
| `After Effects installed` FAIL | Nimbus cannot find `AfterFX.exe` | Check the install path (`Program Files\Adobe\Adobe After Effects ...`) |
| `aerender` FAIL or SKIP | `aerender.exe` is not beside `AfterFX.exe` | Install it with After Effects, or ignore the render checks |
| `panel installed and current` FAIL | Panel missing or older than Nimbus | Close After Effects, run with `--install`, reopen After Effects |
| `PlayerDebugMode` FAIL | No registry key set, so unsigned panels do not load | Run with `--install` (no admin needed) |
| `token present` FAIL | No `~/.nimbus/premiere-token` | Start Nimbus once, or run with `--install` |
| `connect + ping` FAIL | The panel does not answer | After Effects closed, panel window closed, restart needed after install, a dialog open, or a firewall on a remote host. Open **Window > Extensions > Nimbus for After Effects** |
| Calls time out | A dialog is open in After Effects, or it is busy | Close the dialog, wait, run again with `--only` for the checks that failed |
| `scripting write preference` SKIP | The preference is off | Turn it on (see "Before you run it") |
| `scratch clip` SKIP | ffmpeg is missing | Install ffmpeg. The rest runs without the clip |
| `scratch comp` FAIL | Comp creation failed on this build | Send the report. Run with `--read-only` for the rest |
| Mutating checks SKIP, "scratch comp is not active" | You switched comps while the script ran, or it could not open the scratch comp in the viewer | Open the comp "Nimbus Smoke" in the viewer and run again with `--only` |
| `scratch cleanup` FAIL | Some scratch comps stayed | Delete the comps called "Nimbus Smoke*" by hand in the Project panel |
| Render checks SKIP, "needs aerender: run with --render" | You did not pass `--render` | Run again with `--render` |
| Render check FAIL with a licence message | aerender could not get a seat | Send the exact text, sign in to Creative Cloud, close extra After Effects windows |
| `effects: dump real parameter matchNames` row | It lists the real parameter match names so the table can be corrected | Send the fixture file. Not a failure |
| Python error before any table | The script crashed | Send the full text. The run continues past a broken check file, so this is a bug in the runner |

## After the run

Send the zip. We replace the mock responses with your real ones, fix any call that did not work, correct the effects table and the capability defaults, and set the real latency budgets. No claim of "verified" will be made in the docs until that has happened.
