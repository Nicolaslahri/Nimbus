# Nimbus and Premiere Pro

This page explains how Nimbus controls Premiere Pro, how to set it up on a Windows laptop, what is safe, and what you can say.

**Honest status.** Nothing on this page has been run against a real Premiere or After Effects yet. Nimbus was built against Adobe's documented scripting calls and tested with recorded and simulated responses. Every call that Adobe does not document is marked `UNVERIFIED` in the code, listed in the capability table below, and has a live check in the smoke script (see [EDITING-SMOKE.md](EDITING-SMOKE.md)). Until you run that script on the laptop, treat every feature as "built, not proven".

## How the bridge works

Premiere has no outside control API. Nimbus ships a small panel that runs inside Premiere and does the work for it.

1. The panel is a CEP extension (`com.nimbus.premiere`). It runs a WebSocket server inside Premiere, by default on `127.0.0.1:9811`.
2. Nimbus connects to that socket and sends one request: a function name and its arguments. Every request carries a bearer token. The panel refuses requests without it, and refuses anything sent by a browser page.
3. The panel runs the named ExtendScript function inside Premiere (the library is `integrations/premiere/panel/src/host/premiere.jsx`, plus Nimbus files in `host/nimbus/`) and sends back the result as JSON.
4. Each editing skill plans in Python, makes one bridge call (or one batch call for many steps), reads the timeline back, and tells you what really happened. If it cannot confirm a change, it says "unverified" instead of "done".

### The token

The token is a random string in `~/.nimbus/premiere-token` (on Windows `%USERPROFILE%\.nimbus\premiere-token`). Nimbus creates it. The panel reads the same file. Never paste it anywhere.

### Where Nimbus connects, and where the panel listens

By default both sides use `127.0.0.1` and port `9811`, so Nimbus and Premiere must run on the same machine.

| Setting | Side | Environment variable | `~/.nimbus/premiere.json` key |
|---|---|---|---|
| Host Nimbus connects to | Nimbus | `NIMBUS_PREMIERE_HOST` | `host` |
| Port | both | `NIMBUS_PREMIERE_PORT` | `port` |
| Address the panel listens on | Premiere | `NIMBUS_PREMIERE_BIND` | `bind` |
| Path pairs for another machine | Nimbus | none | `paths` |

The environment variable wins, then the file, then the default. Say "premiere connection" (or "where is premiere") to see which host and port Nimbus is using.

Example, Nimbus on a Linux box and Premiere on the laptop, over Tailscale:

```json
{ "host": "100.64.0.7", "bind": "100.64.0.7", "paths": [["/mnt/DriveD/", "D:\\"]] }
```

Put that in `~/.nimbus/premiere.json` on both machines (the `host` line matters on the Nimbus side, `bind` on the Premiere side). Copy the token file from the laptop to the Nimbus machine.

**Security note about `bind`.** The bridge can run commands inside Premiere. Anyone who can reach the port and holds the token can use it. So:

- The default `127.0.0.1` is the safe choice. Use it whenever Nimbus runs on the same machine as Premiere.
- If you set `bind` to anything else, the panel logs a warning. A Tailscale address is much safer than `0.0.0.0`, which listens on every network.
- Keep the port closed in the Windows firewall to everything except the machine that runs Nimbus.
- `bind` must be an IP address. A bad value stops the panel from listening at all (the panel shows "Bad bind address").
- With a remote Premiere, Nimbus cannot install the panel or look at Premiere's process. It only tries the socket. File paths in calls are translated with the `paths` pairs. If no pair covers a path, the call fails with a clear message. Nimbus never guesses a path.

The simplest setup is to run Nimbus on the laptop itself. Then you need none of this.

### The thin Bridge layer, and a later UXP port

Skills do not talk to the socket directly. They go through `editing/bridge.py`, which has three methods: `evaluate` (one call), `batch` (many calls, one round trip) and `timeline` (the active sequence). Today only the CEP version exists. A `UxpBridge` placeholder is there and says "not built" if you select it (`NIMBUS_PREMIERE_BRIDGE=uxp`).

Why this matters: Adobe is moving plugins from CEP to UXP. A later UXP port means writing a UXP plugin that answers the same requests, then switching the bridge. Skills would not change. Some things UXP cannot do (no razor, no speed setter, no clip start or end setter), so a UXP version would be adopted one feature at a time. It is not built and not scheduled.

Adobe's CEP dates, as Adobe states them (they call them high-level targets, not promises): new CEP Marketplace submissions stop in December 2027, CEP is off by default in December 2028 (you can switch it back on), and new Premiere versions stop shipping CEP in December 2029. Older Premiere versions keep CEP. ExtendScript has no announced end date. You can stay on a pinned Premiere version for a long time. Check Adobe's current notes before relying on these dates.

Nimbus records how long every bridge call takes (the last 1000 per function). Smoke runs print these as latency.

## Set up on the Windows laptop

You need Premiere Pro 26.x, Media Encoder (only for batch export), and ffmpeg (Nimbus downloads and verifies its own copy, or use one on `PATH`).

1. Install Nimbus on the laptop with `Nimbus-Setup.exe` (see the main README).
2. Close Premiere. Start Nimbus. It copies the panel to `%APPDATA%\Adobe\CEP\extensions\com.nimbus.premiere` and sets `PlayerDebugMode=1` under `HKCU\Software\Adobe\CSXS.9` up to `CSXS.16`. Premiere needs that flag to load an unsigned panel. If a policy blocks some versions, Nimbus skips only those.
3. Start Premiere. Open **Window > Extensions > Nimbus for Premiere Pro**. The panel is a small floating window. It must stay open while you work (it can be behind other windows).
4. Open a project and a sequence.
5. Say "premiere connection" to check Nimbus can see the panel. Say "check what works on this premiere" to run the capability probe (see below).
6. Run the smoke script once, so you know what really works on your build: [EDITING-SMOKE.md](EDITING-SMOKE.md). Details of the Windows install are in [WINDOWS.md](WINDOWS.md).

If Premiere was open while the panel updated, Windows may refuse the folder swap. Close Premiere and start Nimbus again.

## Capability table

Premiere's scripting changes between versions, and some calls are not in Adobe's documentation. So Nimbus keeps a table of what works on your Premiere version and build. It is stored in `~/.nimbus/premiere-caps.json`.

- Say "check what works on this premiere" to probe now. Say "recheck premiere" to probe again from scratch. Otherwise Nimbus probes once in the background after the first successful Premiere command (set `NIMBUS_CAPS_AUTOPROBE=0` to turn that off). A probe builds a scratch sequence called "Nimbus Probe" in the open project (from a clip already there, or a generated matte), tests each call, and removes the scratch sequence again. A Premiere version already in the table is not probed again.
- A skill that has several ways to do something (a "ladder") tries the known-good way first and drops known-bad ways. If nothing is known yet, it tries them in its default order.
- Whatever really works is reported back into the table.

**What "unverified" means.** It means Nimbus has the code for that call but nobody has seen it work on a real Premiere, or Adobe does not document the form. Nimbus never claims a change succeeded on the strength of an unverified call alone. It reads the timeline back and compares. If the readback does not match, you are told the edit is unverified. Nimbus does not roll it back by itself; say "undo everything you just did" or "restore the last snapshot". In the table, "documented" means the call form is in Adobe's scripting guide. It does not mean it has been tested here.

| Check | What it tests | Form documented? | If it fails |
|---|---|---|---|
| `qe_enable` | `app.enableQE()` gives a QE object | documented | Skills that need QE (razor, speed) say so and stop |
| `qe_sequence` | `qe.project.getActiveSequence()` | unverified | Same as above |
| `razor_timecode` | QE `track.razor("HH;MM;SS;FF", true, true)` | unverified | Next rung of the cut ladder |
| `razor_ticks` | QE `track.razor(ticks)` | unverified | Next rung of the cut ladder |
| `clip_start_write` | writing `trackItem.start` | unverified | Clone-and-trim cut and the slow ripple rung are dropped |
| `set_value` | effect parameter `setValue` plus readback | documented | Keyframe and effect skills report "unverified" |
| `speed_set` | QE `clip.setSpeed` | unverified | Speed commands report that they cannot set speed |
| `ripple_remove` | `trackItem.remove(true, true)` closes the gap | documented | Falls to move, then rewrite |
| `move` | `trackItem.move(Time)` | unverified | Falls to rewrite |
| `time_varying_first` | `setTimeVarying(true)` before `addKey` keeps keys | unverified | Nimbus writes keys the other way round |
| `interp_0`, `interp_4`, `interp_5`, `interp_6` | interpolation codes linear, hold, bezier, time | documented | That interpolation is not offered |
| `import_mgt` | `sequence.importMGT` exists | documented | Titles and templates use image overlays instead |
| `caption_track` | `sequence.createCaptionTrack` exists | unverified | Captions fall back to burned overlays |
| `encoder_batch` | `app.encoder.startBatch` exists | documented | Exports run directly, one after another |
| `encoder_encode` | `app.encoder.encodeSequence` exists | documented | Exports run directly, one after another |
| `lut_recipe` | Lumetri "Input LUT" property is present | unverified | LUT commands answer "unverified" |

## Safety model

- **One group per edit.** Every timeline change is recorded as one Nimbus group. Premiere's ExtendScript has no real undo group, so the group is Nimbus's own bookkeeping: each call inside it is still a separate Premiere undo step, and a plain Ctrl+Z in Premiere takes back one small step, not the whole edit. "Undo everything you just did" steps Premiere's undo the right number of times, checks the timeline looks as the group left it, and if the count is uncertain or you edited by hand since, restores the group's snapshot instead. The step counts are estimates until the smoke script has measured them on a real Premiere.
- **Automatic snapshots.** When a group starts, Nimbus makes a cheap copy of the active sequence in a project bin named `Nimbus Snapshots`. It skips the copy if the timeline has not changed since the last one. Big jobs (bulk operations) also save the project and copy the `.prproj` to `Nimbus Backups` next to the project, with a time stamp. The index is `~/.nimbus/snapshots.json`.
- **Restore.** Say "restore the last snapshot", "restore snapshot rough cut", or "go back to before the silence cut". Restore puts a copy of the snapshot in as the live sequence (the snapshot itself stays, so you can restore it again). Your current sequence is kept, renamed "name (before restore time)". Nothing is lost by restoring.
- **Snapshot housekeeping.** "Take a snapshot", "take a snapshot called before color", "take a full snapshot" (with project backup), "list snapshots", "clean up old snapshots". Cleaning up only moves snapshots older than the newest 20 per sequence into `Nimbus Snapshots/Old`.
- **When Nimbus asks.** The policy is to ask only for deleting media or project items, because that is the one thing a snapshot cannot bring back. "Delete all snapshots" asks first. Nimbus never deletes a file on disk when you ingest, relink or export. Timeline edits do not ask.
- **Known exception.** Some older skills still ask before large bulk changes (for example a big ripple delete of six or more clips or half the sequence, removing many transitions, or bulk colour work). Those prompts are safe to answer, and they are being reduced. They do not mean the edit is more risky.
- **Say what was hit.** Skills name the clip they acted on ("A-cam at 00:12:03 on V1"), so you can catch a wrong target.

## Features

Everything below is built and tested against simulated Premiere responses only. Phrases are examples. Say it in your own words.

### Cutting and the razor forms

Phrases: "cut here on targeted tracks", "cut v1 and a1 here", "cut at 10 seconds", "cut everything at 45 seconds", "split at 1:30 on v1 and a1".

What happens: Python plans which clips to split, then one call does it. The razor goes through a ladder with three rungs. Rung 1 is the QE form with a timecode string (`track.razor("00;00;02;00", true, true)`). Rung 2 is the older tick form. Rung 3 clones the clip and trims both halves. Every rung is checked by reading the track back: one more clip, and a clip edge within half a frame of the target. A rung that throws or fails the check is skipped. The winner is remembered for the session and written to the capability table.

Limits: locked tracks are never touched. Linked audio and video go together. Drop frame (29.97 and 59.94) is handled by a mapping of Premiere's display codes that is unverified. Nothing here has proven the timecode form on Premiere 26.x.

### Ripple delete

Phrases: "delete this and close the gap", "ripple delete this", "ripple delete selected", "remove this clip and pull everything up". The clips are the selected ones, or the clip under the playhead.

What happens: one call, with three rungs. Rung 1 is Premiere's own `remove(true, true)`. Rung 2 moves each later clip with `trackItem.move`. Rung 3 rewrites start and end times, which is slow and can break transitions. Nimbus reports which rung it used. It compares every clip with the plan afterwards.

Limits: a locked track that would drift out of sync stops the edit before anything is touched.

### LUTs

Phrases: "apply lut Moody", "apply the lut warm film", "convert the log footage to rec 709", "what log profile is this".

What happens: a Lumetri LUT slot is two properties, a hidden path and a dropdown. Nimbus writes the path (with a trailing separator), sets the dropdown to the custom entry, and reads both back. If the readback does not name the file, the answer says "unverified", not "done".

Limits: the property layout is found by name and offset and can shift between Premiere versions. The Look slot uses the same recipe. The `lut_recipe` check in the capability table covers this.

### Keyframes

Phrases: "add a keyframe on scale", "animate scale from 100 to 115", "ease in", "ease out", "smooth these keyframes", "make the keyframes linear", "remove all keyframes", "what keyframes are on this clip", "speed ramp", "add motion blur".

What happens: interpolation codes are linear 0, hold 4, bezier 5 and time 6 (codes 1 to 3 are obsolete). Bezier keys get Premiere's default handles, because handles are not scriptable. So "ease" samples the curve into linear keys, whole frames, at most 16 per move. Keys are written in whichever order keeps them on your Premiere (the host reports which order worked, and which time base, because generated media starts at a one hour in-point).

Limits: Premiere 26.2 and later can hold keys that read back but do not show in Effect Controls. A readback is not proof until the smoke script has confirmed it. Until then, check Effect Controls by eye.

### Client notes to markers

Phrases: "import these notes", "import notes from client_notes.txt", "import notes: 0:42 cut this, 1:10 logo bigger", "next note", "previous note", "mark this note done", "mark all notes done", "reopen this note", "list open notes", "how many notes left", "export notes", "clear done notes".

What happens: Nimbus parses pasted text, CSV, SRT, plain files or a Frame.io comment export. It turns them into coloured markers in one call: red for cuts, blue for audio, purple for colour, yellow for text, green for general. The state of the loop lives in the markers themselves, as a tag in the marker comment, so it survives closing Premiere. "Done" recolours the marker green. Export writes CSV and Markdown.

Hinglish: notes written with words like "kaat", "hata", "awaaz" and "rang" are sorted into the right colour.

Limits: Nimbus does not read or write the Frame.io panel (Frame.io V4 has no scripting). Use the comment export.

### Batch deliverables and the platform table

Phrases: "export for youtube, reels and shorts", "export 16:9, 9:16, 1:1 and 4:5", "export all formats", "export deliverables", "export square".

What happens: one command makes N files. Platforms with the same frame size are merged (Reels and Shorts share one 1080 by 1920 file). File names come from a template, default `{project}_{sequence}_{ratio}_{date}`, and never overwrite (a taken name becomes `_v2`). If the platform shape differs from your sequence, Nimbus makes a resized copy of the sequence (using Premiere's auto reframe when present, else clone, resize and scale to fill or fit). Then every job is queued in Media Encoder and the batch starts once. Without Media Encoder it exports directly, one after another. Settings are in `~/.nimbus/deliverables.json`. Creating the copies is one undo group. Exporting changes no clips.

Presets: your own `.epr` named after the platform wins. Otherwise Nimbus rewrites an installed Match Source preset with the new size and bitrate. The field names inside real `.epr` files are unverified. If none can be rewritten, it says so and falls back.

Checks before export: length over the platform limit, loudness target note, disk space, offline media. After each file, the post-export check runs.

| Key | Size | Longest length Nimbus allows | Loudness |
|---|---|---|---|
| youtube | 1920 x 1080 | 12 hours | -14 LUFS |
| shorts | 1080 x 1920 | 3 minutes | -14 LUFS |
| reels | 1080 x 1920 | 3 minutes | -14 LUFS |
| tiktok | 1080 x 1920 | 10 minutes | -14 LUFS |
| story | 1080 x 1920 | 60 seconds | -14 LUFS |
| square | 1080 x 1080 | 10 minutes | -14 LUFS |
| portrait45 | 1080 x 1350 | 10 minutes | -14 LUFS |

Frame rate follows your sequence. These limits are conservative figures from platform help pages and change often. The table is in `editing/platforms.py`, the one place to edit it.

### Hinglish captions and the SRT loop

Phrases: "add captions", "add hinglish captions", "add word by word captions", "add yellow captions", "this clip is hinglish", "export captions".

What happens: Hinglish mode asks Whisper for Hindi with a Roman script prompt, plus your own vocabulary (brand and product names), then cleans the words. Leftover Devanagari becomes Roman. English words stay as they are. Vocabulary words get exact spelling. Prices like "Rs.499" become "₹499". Settings are in `~/.nimbus/captions.json`: `script` (`roman` or `devanagari`), `vocabulary`, `price_style`, and `clip_languages` for per clip language.

The SRT loop: captions live as an SRT file in `~/Videos/Nimbus/Captions/<sequence>.srt`. Edits rewrite that file and re-apply it.

Phrases: "fix caption 14 to say Shopify", "change shopyfy to Shopify in the captions", "show caption 14", "next caption", "delete caption 14", "split caption 14", "merge caption 14 and 15", "shift captions by half a second", "reimport captions", "export with burned captions".

Limits: the native caption track is built from the SRT with `createCaptionTrack`, which is unverified. If it is missing, Nimbus uses burned overlay files and redraws only the ones touched by the edit. Native caption text and style cannot be edited by script, so the SRT file is always the thing you edit. Burn-in is an export option, not the default. The language and script quality has not been measured on your footage yet. Run your own check before trusting it: put hand checked transcripts next to your clips and run `python tools/hinglish_wer.py FOLDER`, which scores Hinglish mode against plain auto detect.

### Again, a bit more, next clip

Phrases: "do that again", "same again", "a bit more", "a bit less", "undo that and try 50", "same on the next clip", "same on the previous clip", "do that to all clips on v2". Hinglish: "ek baar aur", "phir se", "dobara", "thoda aur", "thoda zyada", "thoda kam".

What happens: Nimbus remembers the last edit that changed the sequence (per sequence, 30 minutes). A repeat runs the same command again inside one group, so "undo that" takes back the whole repeat, including an "all clips" loop. "More" and "less" step the number in the last command.

Limits: read only commands, selection changes and undo are never remembered. If the playhead is on a gap, Nimbus asks which clip you mean.

### Ingest and drive remap

Phrases: "ingest this folder", "ingest D:\Shoots\Acme", "set up project for client Acme", "make the bin structure", "attach proxies", "what is offline", "drive moved from e to f", "relink to f drive", "relink from E:\Shoots to F:\Archive\Shoots", "undo the relink".

What happens: Python scans the folder outside Premiere, sorts files by type and camera and date, finds existing proxies, and builds a plan. One call then creates the bin tree, imports, optionally renames project items (never files on disk), attaches proxies and sets label colours. A second run imports nothing new. The templates are in `~/.nimbus/ingest.json`, with named client templates.

Drive remap: every offline item gets its new path by swapping the prefix. Nimbus checks the candidate on disk by file size and duration, never by name alone, before it relinks.

Limits: Premiere cannot undo a media path change or a proxy attach. So Nimbus keeps a relink journal in `~/.nimbus/ingest-journal.json`, and "undo the relink" reads it.

### Post-export check

Phrases: "check the export", "check the last export", "check final_cut.mp4", "quick check the export", "mark export problems", "export check ho gaya kya".

What happens: Nimbus inspects the exported file, not the timeline, with one ffprobe and one ffmpeg run. It checks for a missing or truncated file, decode errors, container and codec, size, frame rate and variable frame rate, duration, frame count, audio streams, loudness and true peak, black frames, frozen frames, silence, audio and video length mismatch, black first and last frames, and fast start for web files. "Mark export problems" puts red markers on the timeline at problem times.

Limits: the freeze check cannot tell a still title card from a frozen frame, so it only reports 2 seconds or more. Loudness is EBU R128 integrated, which can differ from what a platform measures. A quick check looks only at the first and last 10 seconds and skips loudness.

### Product videos from a sheet

Phrases: "make a video for each product in this sheet", "product videos for the first 5 rows", "make product videos from ~/Downloads/shoes.csv", "preview product 3", "which slots does this template have", "har product ka video banao".

What happens: Nimbus reads a CSV, TSV, a Shopify product export CSV, or a public Shopify `products.json` (a file or a store URL, only the public page). For each product, one call clones your template sequence, fills its text slots by name (`{title}`, `{price}`, `{compare}`, `{discount}`, `{cta}`) and swaps placeholder media (`{image}`, `{video}`). Then each sequence is queued in Media Encoder as `{handle}_{ratio}` and the queue starts once. Hinglish column names like "naam" and "daam" are understood.

Limits: setting text in a template by field name is unverified, and works only for some templates (After Effects made ones are the most likely). When a text slot will not take the text, Nimbus places an image overlay instead. Nothing is deleted.

### Text based cuts

Phrases: "find where I say free shipping", "next mention", "cut from the intro to the pricing", "delete the sentence about shipping", "remove everything before hello everyone", "remove everything after thanks for watching", "keep only the part about pricing", "cut the last sentence", "remove this sentence and leave a gap". Hinglish: "yahan se free shipping tak kaat do".

What happens: Nimbus uses the cached Whisper transcript of your speech clips and maps every word to sequence time, so trimmed clips, sped up clips and several clips on one track all line up. It finds the phrase (fuzzy, so small mishearings and spellings like "nahi" and "nahin" still match), turns your request into time ranges, and cuts them through the same cut machinery as above, in one group. Cut edges sit in the silence between words, with 40 ms kept beside the word that stays, on the frame grid. Ripple closes the hole unless you say "and leave a gap". If a phrase is said several times, Nimbus uses the one nearest the playhead, names it, and lists the others. "Next mention" moves the playhead to the next one.

"Keep only" removes most of the timeline, so it works on a duplicate sequence. Single cuts never copy and never ask.

Limits: Whisper mishears words, so a phrase can be missing or spelled differently. Try fewer words. A clip with no transcript yet is not transcribed on the spot. Nimbus starts the analysis in the background and tells you roughly how long it will take. Premiere's own Transcript panel cannot be read by script, so Nimbus does not use it.

### Social zoom and hook

Phrases: "zoom in every 4 seconds", "smooth zooms every 5 seconds", "punch in on the important words", "zoom on every sentence", "remove the zooms", "make the hook first", "use the line about pricing as the hook", "check the first 3 seconds". Hinglish: "har 4 second pe zoom karo".

What happens: zoom plans are worked out in Python (alternating levels, by default 100, 112, 100, 120 percent of the clip's own framing). Two styles. "Cut" zooms split the clip at each change and give every piece a fixed scale. "Smooth" zooms write an eased ramp of 6 to 10 frames as keyframes on the one clip, with no splits. Word zooms pick words that are loud, follow a long pause, or are in a keyword list. One call applies a plan and reads every piece back.

The hook: Nimbus picks the strongest line of 3 to 8 seconds, copies it to the front of the sequence (everything after it moves right), adds a marker called "Hook", and checks the first 3 seconds (speech starts within half a second, no black, not silent).

Limits: removing zooms puts the framing back, but the splits stay, because script cannot join clips again. Inserting the hook relies on `insertClip` with source marks set, which is unverified. The zoom keyframes use the interpolation codes and time origin from the capability table. Both are marked unverified until the smoke script has run. Because it uses razor, the cut style depends on the razor ladder working on your build.

### Send to After Effects

Phrases: "send this clip to after effects", "open this in after effects", "import comp Lower Third from /home/me/title.aep", "import all comps from /home/me/title.aep", "bring in the after effects render", "dynamic link status", "refresh dynamic links".

What happens: sending a clip is a handoff, not magic. Nimbus writes `~/.nimbus/handoff/pr2ae-<id>.json` and the After Effects side picks it up. Coming back is real scripting: `importAEComps` for comps, and import plus overwrite for renders. A render placed from an `ae2pr-<id>.json` file is renamed to `.json.placed`, so it is never placed twice. The full After Effects side is described in [AFTER-EFFECTS.md](AFTER-EFFECTS.md).

Limits: Adobe has no public call for "Replace With After Effects Composition", so Nimbus cannot do that for you (see known limits). `importAEComps` is unverified on a live Premiere.

## Known limits

- **Time Remapping** is not scriptable (not in the component chain or QE as far as anyone has reported on 26.x). A speed ramp tries the Time Remapping keyframes, and when they are missing it cuts the clip into pieces with different constant speeds (after you approve). That fallback changes video only and is stepped, not smooth.
- **Native caption text and style** cannot be edited by script. Nimbus edits the SRT and imports it again.
- **MOGRT limits.** Text can be set on some graphics. Other parameters and keyframes in a MOGRT are not reachable from UXP, and from ExtendScript only After Effects authored templates are expected to take text by name.
- **Frame.io** V4 has no scripting. Use its comment export, and import it as notes.
- **No Dynamic Link replace.** Nimbus cannot do "Replace With After Effects Composition". It can import comps and bring renders back.
- **Burned captions and titles** are rendered video. A typo means a re-render (the SRT loop avoids this when native captions work).
- **Adobe's AI features** (Generative Extend, AI Assistant, Enhance Speech) have no script hooks, so Nimbus does not drive them.
- **Nothing is verified on a real Premiere.** Run `python tools\editing_smoke.py` (see [EDITING-SMOKE.md](EDITING-SMOKE.md)) and report the PASS, FAIL and SKIP rows with their milliseconds. It covers every feature above and the older skills (`tools/smoke_checks/pr_features.py`).
