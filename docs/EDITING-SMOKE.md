# Editing smoke test: run it on the Windows laptop

`tools/editing_smoke.py` runs every Nimbus editing feature against the live Premiere Pro (and After Effects when its checks are present) and tells you what works. Nothing in Nimbus has run on a real Premiere yet, so this script is how we find out. It takes about the time of a coffee. The first run is not timed yet, so expect 10 to 30 minutes, and longer if the 500 clip latency test is slow on your machine.

It prints PASS, FAIL or SKIP for each check, with how long it took in milliseconds. It also saves every raw answer from Premiere, so the answers can be turned into tests later. How the features work is in [PREMIERE.md](PREMIERE.md). The Windows install is in [WINDOWS.md](WINDOWS.md).

## Before you run it

1. Use Windows with Premiere Pro 26.x, the Nimbus panel installed, and Nimbus installed (it provides Python). Open **Window > Extensions > Nimbus for Premiere Pro** and leave it open.
2. Open a project. Use a copy of a real project, or a new empty one. The script adds a bin and some sequences called "Nimbus Smoke", and removes them at the end. If anything goes wrong it may leave them behind. They are easy to delete by hand.
3. Put ffmpeg and ffprobe on `PATH` (the script needs them to make its own test clips). Install Media Encoder if you want the export checks to run.
4. Close any dialog in Premiere. An open dialog makes calls time out.
5. Run it from the Nimbus folder, in a normal PowerShell window (not admin).

You do not need to prepare footage for the main run. The script generates its own clips with ffmpeg: three 2 second clips at 23.976, 25 and 29.97 fps, in a bin called "Nimbus Smoke". The checks run on a scratch sequence named "Nimbus Smoke" that the script creates. Your own sequences are never edited.

Some checks need an extra file. Without it they SKIP, which is fine for a first run. Set these in PowerShell before you run, for the checks you want:

| Variable | What to give it | Check that uses it |
|---|---|---|
| `NIMBUS_SMOKE_EXPORT` | a finished export (mp4 or mov) | post-export check, and the red markers step |
| `NIMBUS_SMOKE_PRESET` | path to an `.epr` preset. It queues one real Media Encoder job, which starts rendering | deliverables, product videos |
| `NIMBUS_SMOKE_TEMPLATE` | name of a template sequence with a graphic whose text fields are named `{title}`, `{price}`, `{compare}`, `{discount}`, `{cta}`, and a clip named `{image}` | product videos |
| `NIMBUS_SMOKE_AEP` and `NIMBUS_SMOKE_COMP` | a `.aep` file and a comp name in it | import a comp from After Effects |
| `NIMBUS_SMOKE_RENDER` | a rendered `.mov` or `.mp4` from After Effects | place an After Effects render |
| `NIMBUS_SMOKE_SAVE` | `1` | lets one check save the project. Off by default, because saving writes the scratch items into your project file |

Example:

```
$env:NIMBUS_SMOKE_EXPORT = "C:\Users\me\Videos\last_export.mp4"
```

## Commands

```
python tools\editing_smoke.py                  # everything, Premiere
python tools\editing_smoke.py --list           # list the checks, touch nothing
python tools\editing_smoke.py --read-only      # no scratch sequence; checks that edit are skipped
python tools\editing_smoke.py --only razor     # only checks whose file, feature or name contains "razor"
python tools\editing_smoke.py --install        # install or refresh the panel first (close Premiere, run, reopen)
python tools\editing_smoke.py --json out.json  # where the report goes (default: editing-smoke-<date>.json here)
python tools\editing_smoke.py --no-record      # do not write the fixture files
python tools\editing_smoke.py --host H --port P   # a panel on another machine
python tools\editing_smoke.py --app ae         # After Effects checks (needs the After Effects module)
python tools\editing_smoke.py --app all        # both
```

A good order for the first time: `--list`, then `--read-only` (safe, nothing is edited), then the full run, then `--only` for anything that failed.

## What it does, in order

1. Environment checks: platform, Premiere found, panel installed and current, token present (the value is never printed), ffmpeg and ffprobe, Media Encoder.
2. Connect and ping the panel 20 times.
3. Load every file in `tools/smoke_checks/` (a broken file is one FAIL row, not a crash). Right now there are checks for the bridge, capabilities, razor, ripple, snapshots, undo, repeat, notes, captions, keyframes, LUT, ingest, deliverables, product videos, post-export QC, the After Effects link, latency, and a core group (timeline read, playhead, markers, selection), and one "features" file that says a plain phrase for each older skill (cuts, fades, speed, zoom, gain, markers, tracks, transitions, trim, titles, selection, sequences, and so on) and runs the answer through Nimbus's own command path against the live app. In that file a plain refusal such as "select a clip" is a SKIP with the reason, an approval request is a PASS, and any error from Premiere is a FAIL. It never exports, queues Media Encoder jobs or deletes media. Run `--list` for the current list, because other checks may be added.
4. Build the scratch sequence.
5. Run the checks.
6. Print the table, a per feature summary, and a latency table.
7. Remove the scratch sequences and bin it created. This is the only delete the script does, and it only removes project items it made. It never deletes a media file from disk, except its own temp folder of generated clips.
8. Write the report and exit with code 1 if anything failed.

## How to read the output

Each line is `name | status | ms | detail`.

- **PASS** means the call ran and the answer read back correctly. The detail says what happened, for example which razor form worked.
- **FAIL** means a call raised an error, or Premiere's answer did not match what was planned. Send these first.
- **SKIP** means the check could not run, and the detail says why (no file given, no Media Encoder, not enough clips, a feature this Premiere does not have). A SKIP is not a failure.

Some checks test a way of doing something that may not exist on your build. For example, if trackItem.remove(true, true) does not ripple, the ripple check says SKIP with that reason, and Nimbus uses the next way. That is the capability ladder working. It is information, not a failure.

The `ms` column is how long the call took through the bridge, including Premiere's own work. The latency table at the end shows p50 and p95 (the middle and the slow end) for `ping`, `nimbusTimeline` and adding a marker, on sequences with 10, 100 and 500 clips. Our target for simple commands is under 150 ms of Nimbus's own work. We do not know the real numbers yet. This table is the first measurement.

The last line says `RESULT: all good` or how many checks failed.

## What the script writes

- **The report**: `editing-smoke-<date>.json` in the folder you ran it from (or the path you gave with `--json`). It has every row, the per feature counts, the latency table, the Premiere version information and how long the run took.
- **Fixtures**: one JSON file per check in `tests/fixtures/real/premiere/` (and `.../ae/`), recording each call with its arguments, time and raw answer. Nimbus will replay them in tests.

The script removes your user name, your user folder paths, and long hex strings (token like values) from both. It does **not** remove project names, clip names or file names, so look through the files before you send them if those are private. The token is never written.

## How to send it back

1. In PowerShell, from the Nimbus folder:

   ```
   Compress-Archive -Path editing-smoke-*.json, tests\fixtures\real -DestinationPath nimbus-smoke-results.zip
   ```

2. Send `nimbus-smoke-results.zip`.
3. Also tell us the Premiere version and build (Help > About Premiere Pro), the Windows version, and anything you saw on screen that the script cannot see. One thing needs your eyes: after the keyframe check, look at Effect Controls on the scratch clip and say whether the keyframes show. The keyframe check cannot see this itself, so its detail line says `readbackProof null`.

## When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| `platform` SKIP or FAIL | Premiere runs on Windows or macOS only | Run it on the laptop |
| `premiere module` FAIL | Python cannot import `premiere.py` | Run from the Nimbus folder |
| `Premiere installed` FAIL | Nimbus cannot find `Adobe Premiere Pro.exe` | Check the install path, or set `host` for a remote Premiere |
| `panel installed and current` FAIL | Panel missing or older than Nimbus | Close Premiere, run with `--install`, reopen Premiere |
| `token present` FAIL | No `~/.nimbus/premiere-token` | Start Nimbus once, or run with `--install` |
| `connect + ping` FAIL | The panel does not answer | Premiere closed, panel window closed, restart needed after install, or a firewall on a remote host. Open **Window > Extensions > Nimbus for Premiere Pro** |
| Calls time out | A dialog is open in Premiere, or Premiere is busy | Close the dialog, wait for any render, run again with `--only` for the checks that failed |
| `ffmpeg` or `ffprobe` FAIL | Not on `PATH` | Install ffmpeg, open a new PowerShell, run again |
| Scratch sequence cannot be built | Import or sequence creation failed on this build | Send the report. Run `--read-only` for the rest |
| Mutating checks SKIP | The script could not make the scratch sequence active | Open a project first, or see the reason in the detail |
| `scratch cleanup` FAIL | Some scratch items stayed | Delete the bin and sequences called "Nimbus Smoke" by hand in the Project panel |
| Razor check FAIL on every form | No cut form works on this build | Send the report. This is the most important result, since cutting depends on it |
| Ripple, LUT or keyframe rows SKIP with a reason | That way of doing it is not available on this build | Nothing to fix. Send the report |
| Export checks SKIP | No Media Encoder, no `NIMBUS_SMOKE_EXPORT`, or no preset | Set the variable, or ignore |
| A row says "UNVERIFIED" in its detail | The call ran but its result cannot be confirmed by script | Look at Premiere by eye if the detail asks you to |
| Python error before any table | The script crashed | Send the full text. The run continues past a broken check file, so this is a bug in the runner |

Run with `--only <word>` to repeat just one feature, for example `--only snapshot`.

## After the run

Send the zip. We replace the mock fixtures with your real ones, fix any form that did not work, and update the capability table defaults. No claim of "verified" will be made in the docs until that has happened.

Related, if you want to check Hinglish captions at the same time: put hand checked transcripts next to a few clips and run `python tools\hinglish_wer.py FOLDER`.
