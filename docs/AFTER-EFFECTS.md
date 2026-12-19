# Nimbus and After Effects

This page explains how Nimbus controls After Effects, how to set it up on a Windows laptop, what is safe, and what you can say.

**Honest status.** Nothing on this page has run on a real After Effects yet. Nimbus was built against Adobe's documented scripting calls and tested with recorded and simulated responses, which were written by the same people who wrote the code. Every call that is not confirmed is marked `VERIFY ON LAPTOP` in the code, and the same items are listed in this page as "VERIFY ON LAPTOP". Each one has a live check in the smoke script (see [AE-SMOKE.md](AE-SMOKE.md)). Until you run that script on the laptop, treat every feature as "built, not proven".

The Premiere side is in [PREMIERE.md](PREMIERE.md). The product template is in [AE-TEMPLATES.md](AE-TEMPLATES.md).

## What it is

You talk, Nimbus edits the open After Effects project. It works on the open composition (comp), its layers, keyframes, expressions, effects, text and shapes. It can also render in the background and send the result to Premiere.

Nimbus does not take over the mouse. It runs ExtendScript inside After Effects through a small panel, reads the result back, and tells you what really happened. If it cannot confirm a change, it says so.

## How it connects

After Effects has no outside control API. Nimbus ships a second CEP panel, the same idea as the Premiere one.

1. The panel is a CEP extension (`com.nimbus.aftereffects`, host `AEFT`). It runs a WebSocket server inside After Effects on `127.0.0.1:9812`.
2. Nimbus connects and sends a function name and arguments. Every request carries the bearer token. The panel refuses requests without it, and refuses anything sent by a browser page.
3. The panel runs the named ExtendScript function (`aeDispatch(name, argsJson)` in the bundled host file) and sends back JSON.
4. Many steps travel in one `aeBatch` call, so a feature is usually one round trip.

### The token

After Effects uses the same token file as Premiere: `~/.nimbus/premiere-token` (on Windows `%USERPROFILE%\.nimbus\premiere-token`). Nimbus creates it. Never paste it anywhere.

### Host and port

| Setting | Side | Environment variable | `~/.nimbus/aftereffects.json` key |
|---|---|---|---|
| Host Nimbus connects to | Nimbus | `NIMBUS_AE_HOST` | `host` |
| Port | both | `NIMBUS_AE_PORT` | `port` |
| Address the panel listens on | After Effects | `NIMBUS_AE_BIND` | `bind` |

The environment variable wins, then the file, then the defaults (`127.0.0.1`, `9812`). `NIMBUS_AE_CONFIG` points at a different config file.

The simplest setup is Nimbus running on the laptop itself. Then you need none of this. If After Effects runs on another machine, the same security rules as Premiere apply: keep `bind` on `127.0.0.1` or a Tailscale address, never `0.0.0.0`, and copy the token file across. With a remote After Effects Nimbus cannot install the panel or look at the process. It only tries the socket.

### Why CEP

CEP is the only route that gives Nimbus a return channel. The other routes do not:

- `afterfx -r` and `-s` run a script but return nothing, and can raise a dialog.
- BridgeTalk (target `aftereffects`) has no clean return channel either.

So the panel must be open, and Nimbus waits for its answer. Instant phrases (the "Say:" lists below) are matched only while After Effects is the front window, so a phrase said in a browser is not sent to it. The one exception is "send this clip to after effects", which also works from Premiere. The AI tools have no such limit. Nimbus asks the panel for each answer with a timeout. If After Effects shows a dialog, the call times out with "After Effects did not answer: a dialog may be open".

### What a later UXP port changes

Adobe documents a public beta UXP API for After Effects (a Creative Cloud Desktop beta build, 27.x, per our research). It is not used. The panel's host layer is thin on purpose: skills call `aftereffects.call(function, args)` and never touch the socket. A UXP port means writing a UXP plugin that answers the same function names, then swapping the transport. The skills, phrases and tests would not change. Which UXP calls exist for After Effects, and from which version, is not confirmed (VERIFY ON LAPTOP when it matters). It is not built and not scheduled.

### Adobe's CEP dates

As Adobe's September 2026 developer post states them for After Effects (targets, not promises): new CEP submissions stop and CEP is off by default in December 2028 (you can switch it back on), and CEP is removed from new versions in December 2029. The earlier December 2027 date for new Marketplace submissions is Premiere's, not After Effects'. ExtendScript is not part of this change. Older versions keep CEP. Check Adobe's current notes before relying on these dates. Which CEP runtime After Effects 2026 ships is VERIFY ON LAPTOP (the manifest asks for CSXS 11 or newer).

## Setup on the Windows laptop

You need Adobe After Effects 2022 (22.0) or newer and Media Encoder. The target is After Effects 2026. Premiere is optional.

1. Install After Effects and Media Encoder. Sign in to Creative Cloud.
2. Open After Effects once and create or open any project. Save it once (File > Save). Nimbus keeps project copies next to the saved file, so an unsaved project cannot be copied.
3. Turn on scripting file access: **Edit > Preferences > Scripting & Expressions > Allow Scripts To Write Files And Access Network**. Newer builds call the menu **Edit > Settings** instead of Preferences. Tick the box. Without it Nimbus cannot save project copies or export files, and says so.
4. Install the panel. Start Nimbus on the laptop and say **connect to after effects**, or run `python -c "import aftereffects; print(aftereffects.install())"` from the Nimbus folder. It copies the panel into `%APPDATA%\Adobe\CEP\extensions\com.nimbus.aftereffects`, bundles the host files, and writes the `PlayerDebugMode` registry value for CEP 9 to 16 under `HKEY_CURRENT_USER\Software\Adobe\CSXS.<n>` (unsigned panels do not load without it). It needs no admin rights.
5. Close and restart After Effects. CEP reads the panel list at start.
6. Open **Window > Extensions > Nimbus for After Effects**. Leave the panel open. It can sit docked in a corner.
7. Say **check after effects setup**. Nimbus answers with a checklist, one line each: After Effects found, panel installed, panel answering, scripts may write files, version, expression engine, aerender found, and the four output templates (see Rendering).

Every line starting with TODO tells you what to fix. A line starting with "?" means Nimbus could not read it.

The Mac path is the same idea (`~/Library/Application Support/Adobe/CEP/extensions`, `defaults write com.adobe.CSXS.<n> PlayerDebugMode 1`). It has been written but is the lower priority, and has not been tried either.

## Safety model

- **Every edit is one undo entry.** Each skill runs inside one undo group. One Ctrl+Z in After Effects takes it back. Dialogs are suppressed while it runs, so a stray warning cannot freeze the panel.
- **Bulk jobs save a timestamped copy first.** Before the product video job, Nimbus saves the project and copies it to a `Nimbus Backups` folder next to your project, named `<project>_<timestamp>.aep`. It does not ask first. "Save a copy" does the same on request. If the project has no file yet it tells you to save once.
- **Matched by name, not by display text.** Effects and properties are found by their match names, so a different After Effects language does not break them. The exceptions are the menu commands (see Quick commands) and an effect or parameter that is not in the table, which is found by its display name.
- **Read back.** After a change Nimbus reads the value again. A reply says "verified" or "unverified". Expression errors are read from After Effects and shown with its own message.
- **Nimbus asks only for extreme actions.** Layer, comp, effect, text and shape edits never ask. What is in this build:
  - Nothing asks yet. There is no approval step in this build, because nothing in it is extreme. "Delete the product comps" does not ask: it removes only comps that carry Nimbus's own marker, in one undo step, so one Ctrl+Z brings them back. It never deletes a media file on disk, and no other spoken command deletes project items.
  - Deleting a layer from a comp ("delete this layer") does not ask. It is one undo entry.
  - The menu commands behind `play`, `stop`, `preview`, `undo` and `redo` come from a fixed list of five. Nimbus never runs a menu command by an arbitrary id.
- **Policy for what is not built yet.** Collect files, reduce project, replace font and menu commands run by id are not undoable. They are not in this build. When they are added they must ask first, state what they change, and keep the project copy first. (Deleting a media file on disk is the extreme case, and nothing here can do it.)
- There is no dry run mode.

## State and "this"

Say:

- `what comp is this`
- `what is selected`
- `which layer is selected`
- `list layers`
- `how long is this comp`
- `what time am i at`
- Hinglish: `kaunsa layer selected hai`

Nimbus reads the project in one round trip (a snapshot): the comp, its size, rate and length, the layers (with their numbers), the selected layers and the selected properties.

**"this" and "these" mean your selection.** "Parent this to the logo" parents the selected layer. "Ease these keys" works on the selected keyframes. If nothing is selected, Nimbus says what it needs.

Layer numbers in speech are After Effects numbers, starting at 1. "Layer 3" is the third layer in the timeline.

## Naming layers

Say:

- `select the logo`
- `select all text layers`
- `select layer 3`
- `call this the logo`
- `forget the name logo`
- Hinglish: `isko logo bolo`

A name can be the layer's own name, a nickname you gave it, "layer 3", a type ("all text layers", "all nulls"), or something close to the name. If two layers fit, Nimbus lists them and asks which one. It never guesses between layers.

Nicknames are saved in `~/.nimbus/ae-aliases.json` for the project, and also written into the layer's comment, so they survive a rename.

## Easing and A-to-B animation

Say:

- `easy ease`, `ease in`, `ease out`
- `make it snappy`, `smooth these keys`, `linear keys`, `hold keys`
- `fade in over 10 frames`, `fade out at the end`
- `slide in from the left over 1 second`, `slide out to the right`
- `pop in`, `bounce in`, `overshoot`
- `scale 0 to 100 in half a second with ease`
- `rotate 360 in 2 seconds`
- `move this 200 pixels up over 20 frames`
- `reverse these keyframes`, `stretch these keys to 2 seconds`, `shift these keys 10 frames later`, `delete these keyframes`
- Hinglish: `isko ease kar do`

What happens: keyframes are set to Bezier first, then the ease is written with the array length the property needs (1 for single values and for spatial properties like position, 2 for scale, 3 for 3D, 4 for colour). Nimbus never sets a plain value on a property that already has keyframes. It writes values with `setValueAtTime`. Then it reads the keys back.

Easy Ease is an influence of 33.33 and a speed of 0 on both sides, the same as F9. The other presets are cubic Beziers turned into After Effects speed and influence:

- outgoing influence is `x1 * 100`, and outgoing speed is `y1 / x1` times the average speed of the segment
- incoming influence is `(1 - x2) * 100`, and incoming speed is `(1 - y2) / (1 - x2)` times the average speed

| Preset | Also say | Curve (x1, y1, x2, y2) | What it feels like |
|---|---|---|---|
| easy ease | ease, easy ease in out | 0.33, 0, 0.67, 1 | the F9 default |
| ease in | easy ease in | arrival side only: 0.67, 1 | slows into the key |
| ease out | easy ease out | departure side only: 0.33, 0 | leaves the key slowly |
| snappy | snap, punchy, fast, quick | 0.2, 0, 0, 1 | fast start, long settle |
| smooth | soft, gentle, slow | 0.4, 0, 0.2, 1 | calm |
| expo out | expo, exponential | 0.16, 1, 0.3, 1 | very fast start, long tail |
| back | overshoot, pop, ease out back | 0.34, 1.56, 0.64, 1 | goes past B, then settles |
| bounce | bouncy, bounce in | generated keys | lands on B, bounces up 25% then 7% |
| elastic | spring, springy | generated keys | damped springs around B |
| linear | none, straight, constant | n/a | constant speed |
| hold | freeze, stop, step, stepped | n/a | jumps at each key |

After Effects speed cannot leave the value range between two keys. So overshoot, bounce and elastic add extra keys past or around B. You will see more keyframes than you asked for.

Limits:

- A-to-B animation needs a layer and a property. "Fade" uses opacity, "slide" and "move" use position, "scale" uses scale, "rotate" uses rotation.
- "this" must be a layer. With no layer selected Nimbus asks.
- Positions keep their spatial handles. A spatial ease has one element, not two.

## Expressions

Say:

- `add wiggle`, `wiggle 2 times a second by 30 pixels`, `wiggle the position`
- `loop this`, `loop out`, `loop in and out`, `ping pong loop`
- `add bounce`, `make it bounce`, `add inertia`
- `make it follow the layer above with a 3 frame delay`
- `spin it`, `spin it 180 degrees a second`, `keep rotating`
- `count up from 0 to 499`, `count from 0 to 1500 in 3 seconds`, `count up from 0 to 100000 in rupees`
- `link this to a slider`, `link it to an angle control`, `add a slider for this`
- `stop motion look`
- `flicker the opacity`, `add flicker`
- `add squash and stretch`
- `remove the expression`, `remove expressions from everything`, `clear the wiggle`
- `turn off expressions`, `turn expressions back on`
- `bake the expression`, `convert the expression to keyframes`
- `any expression errors`, `check expressions`
- Hinglish: `isme wiggle laga do`, `isme loop laga do`

The presets also include look_at, parallax, remap, clamp, random_hold, trail, fit_box_size and fit_box_position for the AI tools. Two presets need After Effects 26.0 or newer (`key_hold`, `key_progress`, which use `previousKey` and `nextKey`). Nimbus tells you before it changes anything if the version is too old. Whether those two expression functions exist, and from which version, comes from one research note and is VERIFY ON LAPTOP (a smoke check covers it).

**How errors are reported.** Every apply goes through one function that:

1. checks that the property can take an expression,
2. remembers the old text,
3. sets the new text,
4. reads back whether it is switched on and what the error is.

If After Effects reports an error, or the expression is off, Nimbus puts the old expression back and gives you After Effects' own message, with the line. Empty text clears an expression.

The text is written for your expression engine. The legacy engine takes ES3 only (`var`, no `let`, no arrow functions). The JavaScript engine takes modern syntax. If Nimbus cannot tell which engine you use, it writes text that works in both. "Check after effects setup" shows the engine.

Loop and bounce presets need at least two keyframes. Counter presets need a text layer's Source Text. Baking samples every frame of the work area, so a long work area is slow.

## Comps and social sizes

Say:

- `make a comp from this`, `new comp from these clips`, `new comp from these clips end to end`
- `new 9:16 comp`, `9:16 comp 1080x1920 30 fps`, `new square comp 10 seconds`
- `make a vertical version`, `make reels and square versions`, `make all social sizes`, `make a square version with blurred background`
- `show safe zones for reels`, `show safe zones`, `hide safe zones`, `toggle safe zones`
- `make the comp 15 seconds`, `set comp to 60 fps`, `trim comp to work area`
- Hinglish: `reels size ka comp banao`

"Make a comp from this" turns the selected footage into a comp the size and rate of the first clip. "End to end" lays several clips one after another.

A variant is a new comp holding the source comp as one precomp layer, scaled to fill the new shape (or to fit it, with a blurred copy behind). The default method keeps the original untouched. A "deep" method duplicates the comp and moves every layer with one "Reframe" null instead.

Safe zones are a locked, shy guide shape layer. A guide layer never renders, so it cannot end up in your output. "Hide safe zones" removes it.

| Key | Say | Size | Safe margins (top / bottom / left / right) |
|---|---|---|---|
| youtube | youtube, 16:9, landscape | 1920 x 1080 | 5% / 5% / 5% / 5% |
| shorts | shorts, vertical, 9:16 | 1080 x 1920 | 10% / 22% / 5% / 12% |
| reels | reels | 1080 x 1920 | 14% / 25% / 6% / 12% |
| tiktok | tiktok | 1080 x 1920 | 13% / 25% / 6% / 16% |
| story | story | 1080 x 1920 | 14% / 20% / 5% / 5% |
| square | square, 1:1 | 1080 x 1080 | 6% / 10% / 5% / 5% |
| portrait45 | portrait, 4:5 | 1080 x 1350 | 8% / 12% / 5% / 5% |

These numbers match the Premiere side. They are conservative: third party guides disagree, so Nimbus takes the wider margin. Apps change their buttons, so treat them as a good guess and edit `ae/platforms.py` if one moves. The frame rate follows the source comp (30 when there is none).

## Nulls, parenting, precomps, stagger, align

Say:

- `parent these to a null`, `add a null`, `parent this to the logo`, `unparent`
- `add an adjustment layer`, `new solid black`, `add a white solid`
- `precompose`, `precompose these as hero`
- `duplicate this`, `duplicate these 3 times`, `rename this to title`
- `move this to the top`, `move this above the logo`
- `solo this`, `hide this`, `lock this`, `make this shy`, `turn on motion blur`, `make it 3d`
- `make this a guide layer`, `turn on collapse transformations`, `set blend mode to multiply`
- `trim to here`, `trim out here`, `split here`
- `sequence layers`, `sequence layers with a 10 frame overlap`, `sequence layers with a crossfade`
- `stagger by 3 frames`, `stagger by 2 frames left to right`
- `align left`, `align right to the comp`, `align top to selection`, `distribute horizontally`
- `fit to comp`, `fill the comp`, `centre this`, `centre the anchor point`
- `delete this layer`
- Hinglish: `in sab ko null se parent karo`

Notes:

- "Parent these to a null" keeps each layer where it is on screen. The null is placed at the average anchor position of the group.
- Precompose always moves all attributes into the new comp. After Effects does not allow "leave attributes" for several layers.
- "Delete this layer" removes the layer from the comp. One Ctrl+Z brings it back. It never touches footage on disk.
- Stagger and sequence move layer start times by the amount you say. Stagger can follow the layer order, the reverse order, the position on screen (left to right, top to bottom and so on), your selection order, or random order.

## Effects

Say:

- `add glow`, `add a vignette`, `add drop shadow`, `add effect cc light rays`
- `blur 20`, `gaussian blur 15`, `posterize time 12` (this adds the Posterize Time effect), `set blur to 40`, `set the glow intensity to 2`
- `make the glow stronger`, `make the blur smaller`
- `fill it red`, `tint it blue`
- `remove the blur`, `turn off the glow`, `remove all effects`
- `copy effects to the other layers`, `what effects are on this`, `list effects`
- Hinglish: `isme glow daal do`

Effects and their parameters travel as match names. `ae/effects_table.json` maps what you say to them. Parameter names in the table are marked unverified until the smoke run reads the real ones, and a parameter that is not in the table is found by its display name and cached per After Effects version in `~/.nimbus/ae-effects-cache.json`. An effect the table does not know ("add effect <name>") is searched for by name in the installed effects.

| Say | Effect | Match name |
|---|---|---|
| gaussian blur, blur | Gaussian Blur | ADBE Gaussian Blur 2 |
| glow | Glow | ADBE Glo2 |
| fill, color fill | Fill | ADBE Fill |
| tint, colorize | Tint | ADBE Tint |
| tritone | Tritone | ADBE Tritone |
| drop shadow | Drop Shadow | ADBE Drop Shadow |
| turbulent displace, wobble | Turbulent Displace | ADBE Turbulent Displace |
| fast box blur | Fast Box Blur | ADBE Box Blur2 |
| directional blur | Directional Blur | ADBE Motion Blur |
| radial blur | Radial Blur | ADBE Radial Blur |
| zoom blur | CC Radial Fast Blur | CC Radial Fast Blur |
| camera lens blur, bokeh | Camera Lens Blur | ADBE Camera Lens Blur |
| hue saturation, saturation | Hue/Saturation | ADBE HUE SATURATION |
| curves | Curves | ADBE CurvesCustom |
| levels | Levels | ADBE Easy Levels2 |
| lumetri | Lumetri Color | ADBE Lumetri |
| exposure | Exposure | ADBE Exposure2 |
| brightness, contrast | Brightness & Contrast | ADBE Brightness & Contrast 2 |
| invert | Invert | ADBE Invert |
| gradient ramp | Gradient Ramp | ADBE Ramp |
| 4 color gradient | 4-Color Gradient | ADBE 4ColorGradient |
| fractal noise | Fractal Noise | ADBE Fractal Noise |
| noise | Noise | ADBE Noise |
| add grain | Add Grain | ADBE Add Grain |
| vignette | CC Vignette | CC Vignette |
| transform effect | Transform | ADBE Geometry2 |
| motion tile | Motion Tile | ADBE Tile |
| offset effect | Offset | ADBE Offset |
| mirror | Mirror | ADBE Mirror |
| echo | Echo | ADBE Echo |
| posterize time | Posterize Time | ADBE Posterize Time |
| set matte | Set Matte | ADBE Set Matte3 |
| linear wipe | Linear Wipe | ADBE Linear Wipe |
| venetian blinds | Venetian Blinds | ADBE Venetian Blinds |
| keylight, green screen | Keylight | Keylight 906 |
| roughen edges | Roughen Edges | ADBE Roughen Edges |
| stroke | Stroke | ADBE Stroke |
| wave warp | Wave Warp | ADBE Wave Warp |
| bulge | Bulge | ADBE Bulge |
| optics compensation | Optics Compensation | ADBE Optics Compensation |
| cc lens | CC Lens | CC Lens |
| sharpen | Sharpen | ADBE Sharpen |
| unsharp mask | Unsharp Mask | ADBE Unsharp Mask2 |
| slider, angle, color, checkbox, point, layer, dropdown control | the expression controls | ADBE Slider Control, ADBE Angle Control, ADBE Color Control, ADBE Checkbox Control, ADBE Point Control, ADBE Layer Control, ADBE Dropdown Control |

Watch the "CC Fill" naming trap: `Fill` and any CC effect with a similar name are different effects. Nimbus uses `ADBE Fill` for "fill".

Limits: third party effects (Sapphire, Red Giant, Video Copilot and so on) work only through "add effect <name>" if they are installed and expose a normal effect name. Nimbus cannot read their parameters until it has seen them once. `ADBE Lumetri` can be added but its parameters are mostly unverified (VERIFY ON LAPTOP).

## Text

Say:

- `add text hello`
- `lower third with name rahul sharma, founder`
- `price tag 499 rupees`, `price 499 was 699`
- `add a sale badge 30 percent off`
- `change the text to hello world`
- `make the text bigger`, `make it bold yellow`
- `which fonts are missing`

Text animators (presets):

- `typewriter this`
- `fade in word by word`, `fade in letter by letter`, `fade in line by line`
- `pop the words in`
- `tracking in`, `blur in`, `wipe by line`, `random fade`
- `animate the text out`
- `highlight the word free`
- Hinglish: `text ko word by word lao`

Text sits inside the safe zone of the comp's platform. Brand fonts and colours come from `~/.nimbus/brand.json` (see [AE-TEMPLATES.md](AE-TEMPLATES.md)). Nimbus checks the font is installed before it writes, and says which fonts are missing instead of letting After Effects swap them quietly.

A text layer's `TextDocument` is always written whole, in one go. Animators are built with range selectors and keyed over time. The animator tree names (VERIFY ON LAPTOP) are probed on first use.

Limits: only point text and box text are made. Paragraph styling beyond size, colour, font, bold and caps is not covered. A font that has no bold face is not faked.

## Shapes and draw-on presets

Say:

- `underline this`, `draw an underline under the title`, `add a hand drawn underline under the title`
- `circle this`, `circle callout on the product`
- `add an arrow pointing at the logo`, `draw an arrow`
- `box behind the text`, `highlight box`, `highlight this`
- `add a progress bar`
- `add a starburst` ("add a sale badge" makes a text badge, see Text)
- `draw on line`, `add a divider`
- `add a button`, `add a subscribe button`
- `strike through the old price`, `strike through this`
- `add a check mark`, `add a tick on the feature`, `add a cross mark`
- `make the line thicker`, `make the line thinner`, `make it red`, `animate it out`
- Hinglish: `isko circle karo`

One shape layer per preset, one undo step. The presets are: underline, hand_underline, circle, box, arrow, divider, progress_bar, badge, button, speech_bubble, stripes, dots, check, cross and strike. Lines draw on with Trim Paths. Stripes and dots use a Repeater. Colours and stroke width come from `~/.nimbus/brand.json` (see [AE-TEMPLATES.md](AE-TEMPLATES.md)), and you can say a colour name ("make it red").

Shapes are placed from the measured box of the target layer (`sourceRectAtTime`). That means:

- The layer's rotation and parents are ignored when placing a shape. Nimbus warns you when the target is rotated.
- The highlight box follows its target by an expression. The other shapes stay where they were drawn if you move the target afterwards.
- The shape layer sits at position 0,0 with its anchor at 0,0, so a number in it is a comp pixel.

The easing of the draw-on comes from the same table as above. If that table cannot be loaded, the draw-on is linear.

## Rendering

Say:

- `render this comp`, `render this comp as prores`, `render with alpha`, `render as mp4`, `render as png sequence`
- `render the work area`, `render all comps`, `render the selected comps`
- `send to media encoder`
- `render status`, `cancel the render`, `open the render folder`
- Hinglish: `ye comp render kar do`

How it works:

1. The panel saves the project and checks the comp and which output templates exist.
2. Nimbus builds an `aerender` command and runs it as a separate process. After Effects stays usable. Nimbus never calls `renderQueue.render()`, because that blocks After Effects and hits the 30 second call limit.
3. Progress comes from `aerender`'s own `PROGRESS:` lines. `render status` shows each job: comp, state, percent, output file.
4. The file goes to `Videos\Nimbus\AE Renders` as `<project>_<comp>_<date>.<ext>`. Nimbus never overwrites. A second render gets `_v2`, then `_v3`. A PNG sequence gets its own folder.
5. Before it starts Nimbus checks free disk space with a rough estimate.
6. One render runs at a time. Set `NIMBUS_AE_RENDER_JOBS` to allow more. Whether two `aerender` runs can share one licence seat is VERIFY ON LAPTOP.

### The four output templates

After Effects scripts cannot choose the output format, only pick a saved output module template by name. Make these once. In After Effects: **Edit > Templates > Output Module**, click **New**, set the options, type the name, press OK.

| Name (exact) | Format | Settings |
|---|---|---|
| `Nimbus ProRes 422` | QuickTime | Format Options: Video Codec Apple ProRes 422. Channels RGB. |
| `Nimbus ProRes 4444 Alpha` | QuickTime | Format Options: Video Codec Apple ProRes 4444. Channels RGB + Alpha. Color: Straight (Unmatted). |
| `Nimbus PNG Sequence` | PNG Sequence | Channels RGB + Alpha. |
| `Nimbus H264` | H.264 | Modern After Effects offers H.264 only through Media Encoder, so this one may not be possible. Then use "send to media encoder". |

If a Nimbus template is missing, Nimbus tries stock names (for example `High Quality with Alpha`, `PNG Sequence`) and tells you which one it used. The stock alpha templates are not ProRes 4444, so the file may be bigger or use another codec. If none exist it tells you how to make the missing one. "Check after effects setup" lists missing templates. VERIFY ON LAPTOP: which stock names exist on After Effects 2026, whether `aerender -help` accepts each flag, whether `-mfr ON 100` is listed (Nimbus sends it only when `aerender -help` lists it, and never sends `-mp` or `-reuse`), and the exact format of the `PROGRESS:` lines.

## Send to Premiere

Say:

- `send to premiere`, `send this comp to premiere`
- `render with alpha and put it in premiere`, `send to premiere without alpha`
- `update the premiere render`
- `import this comp into premiere`
- `where did the render go`
- Hinglish: `premiere me bhej do`

**This is a rendered file, not a live link.** Adobe has no public Dynamic Link replace API, so Nimbus cannot make Premiere follow your comp. What it does:

1. Renders the comp's work area as ProRes 4444 with alpha (ProRes 422 when there is no transparency). If the `Nimbus ProRes 4444 Alpha` template is missing, Nimbus falls back to a stock alpha template, which may not be ProRes (the reply says which one it used).
2. Writes `~/.nimbus/handoff/ae2pr-<id>.json` with the file, size, rate and where it should go.
3. If Premiere answers, places the file at the right place on a track. If not, it tells you where the file is.

After you edit the comp, `update the premiere render` renders again beside the old file and swaps it in. Nimbus only ever replaces its own earlier render. It never deletes your media.

The second route, `import this comp into premiere`, saves the `.aep` and asks Premiere to import the comp with `importAEComps`. That makes a Premiere item that links to the comp through Dynamic Link. It needs the Premiere side of Nimbus to support it and is reported honestly if it does not. VERIFY ON LAPTOP.

## Bringing a Premiere clip into After Effects

Say:

- `send this clip to after effects`
- `pick up the premiere clip`, `bring in the clip from premiere`, `open the premiere selection here`
- Hinglish: `premiere wali clip yahan lao`

Nimbus reads the selected clips in Premiere (or the one under the playhead), writes `~/.nimbus/handoff/pr2ae-<id>.json`, imports the files into After Effects, builds a comp and lays the clips in, each at the right in and out point. Names and paths are sent as data, never pasted into script text. The comp remembers where it came from, so "send to premiere" can put the render back in the same place. A hand-off file younger than 10 minutes is used if Premiere does not answer.

## Product videos from a sheet

Say:

- `make 10 videos from this product sheet`
- `make a video for each product in products.csv`
- `product videos for the first 5 rows`
- `preview product 3`
- `which slots does this template have`
- `render all product videos`
- `delete the product comps`
- Hinglish: `har product ka video banao`

Needs a template comp. How to build it is in [AE-TEMPLATES.md](AE-TEMPLATES.md).

What happens, in order:

1. Reads the sheet: a CSV or TSV (headers like title, price, compare at price, discount, cta, image, video, sku, handle, and Hinglish `naam`, `daam`), a Shopify product export, a Shopify `products.json` file, or a public shop address you name. No credentials are ever sent. Images with a web address are downloaded to `~/.nimbus/cache/ecommerce`.
2. Skips rows with no price or no image, and lists them.
3. Reads the template slots and stops if it uses the Cinema 4D renderer.
4. Saves a timestamped project copy, once.
5. Builds one duplicate of the template per product in a `Products` folder, one undo step each, with the price formatted (Indian grouping for the rupee).
6. Optionally adds social size versions.
7. Queues renders one after another, named `<handle>_<ratio>`. The spoken phrases render with the H.264 output template, `Nimbus H264`. On After Effects 2026 that template may not be possible to make (see the four output templates), and then the job stops before it builds anything and tells you how to make it. Ask the AI tool for another template (`render_template`: prores422, prores4444 or png_seq), or run "preview product 3" and render the comps yourself.

It stops at the first expression error or missing font, because the same problem would repeat on every row, and renders nothing. "Delete the product comps" does not ask: it removes only comps Nimbus made, as one undo step. Your footage stays.

## Quick commands

These are instant. No AI is asked, there is one host call each, and Nimbus does no snapshot first.

Say:

- `go to 2 seconds`, `go to 1:30`, `go to frame 48`, `go to the start`, `go to the end`, `rewind`
- `forward 10 frames`, `back 1 second`, `next frame`
- `go to the in point of this layer`, `go to the out point of this layer`
- `next keyframe`, `previous keyframe`, `next marker`, `previous marker`
- `set work area start here`, `work area end here`, `work area to this layer`, `work area to the whole comp`
- `add a marker`, `add a marker called beat`, `add a comp marker`, `mark here`
- `scale to 80 percent`, `bigger`, `make it a bit smaller`, `make it 10 percent bigger`
- `move left 50 pixels`, `nudge it up`
- `rotate 15 degrees`, `rotate to 45 degrees`
- `opacity 50`, `set opacity to 30 percent`
- `flip horizontal`, `reset transform`
- `select all`, `deselect`, `select next layer`
- `play`, `stop`, `preview from start`
- `save`, `save a copy`, `undo`, `redo`
- `half resolution`, `full resolution`, `toggle motion blur`
- `make it fast`, `full quality`, `purge memory`

Notes:

- Transform commands act on the selected layers. If the property already has keyframes, the new value is written as a key at the playhead, never as a plain value.
- "Add a marker" goes on the selected layers, or on the comp when none is selected.
- "Make it fast" is a performance preset: draft quality, lower resolution, motion blur off. "Full quality" puts it back.
- `play`, `stop`, `preview`, `undo` and `redo` run After Effects menu commands from a fixed list of five. They are found by menu text first (`app.findMenuCommandId`, English text), then undo and redo fall back to the ids 16 and 2035. Adobe warns that menu text is not reliable across language packs, so on a non-English After Effects `play`, `stop` and `preview` may not be found. Menu command numbers change between versions. All of this is VERIFY ON LAPTOP. If one cannot be found, Nimbus says so, and the tool `ae_quick_probe` tells which calls this After Effects has.
- `save a copy` writes the timestamped copy in the `Nimbus Backups` folder next to the project.
- A quick phrase never takes over a phrase that another feature already owns ("duplicate" stays with layers, "centre" with layers). The quick module leaves such phrases out.

## Again, a bit more, a bit less

Say:

- `again`, `do that again`, `repeat that`, `once more`, `one more time`
- `a bit more`, `a little more`, `a lot more`, `more`
- `a bit less`, `a little less`, `less`
- `same on the next layer`, `do that on the previous layer`, `same for the layer below`
- `do that to all selected`, `same on all text layers`, `repeat that on every layer`
- Hinglish: `ek baar aur`, `dobara karo`, `thoda aur`, `thoda kam`

Nimbus remembers the last command that changed the project: which command, what you said, and which layers. It forgets after 30 minutes. Looking things up, moving the playhead, selecting, play, save, undo and redo are never remembered.

- "Again" runs the same command on whatever is selected now. If nothing is selected and layers were remembered, those are selected first.
- "A bit more" and "a bit less" step a number. They work for the quick commands that take one: scale, bigger and smaller, move, rotate and opacity. A "bit less" of "move left 50" goes the other way by half as much. Opacity stays between 0 and 100. For other commands "more" is not defined, and Nimbus says so.
- "Same on the next layer" selects the layer below (or above) the remembered one, and runs it there.
- "Do that to all selected" and "same on all text layers" run it on all of them. If the command can act on only one layer, Nimbus repeats it per layer inside one undo group, so one Ctrl+Z takes it all back. Whether an undo group stays open across several calls is VERIFY ON LAPTOP.

## Hinglish

Hinglish and Devanagari are turned into the English phrases above before anything is matched. English text passes through unchanged. So every feature works in Hinglish with no extra rules. It reads the verb from the end (Hindi puts it last), and the thing before "ko" is the layer.

Say:

- `isko thoda chhota karo`
- `isko upar le jao`
- `isko 90 degree ghumao`
- `ye layer hata do`
- `isme glow laga do`, `isme wiggle laga do`, `isme loop laga do`
- `title ke neeche underline lagao`
- `null se parent karo`
- `0 se 499 tak count karo`
- `ye comp render kar do`, `alpha ke saath render karo`, `prores me render karo`, `mp4 me render karo`, `sab comps render karo`
- `render ka status batao`, `render rok do`
- `premiere me bhej do`, `media encoder me bhej do`
- `reels size ka comp banao`, `reels ke liye safe zones dikhao`, `comp 60 fps kar do`
- `logo select karo`, `saare text layers select karo`, `isko logo bolo`
- `kaunsa layer selected hai`, `layers dikhao`
- `wapas`, `thoda aur`, `thoda kam`

Say "hinglish examples" for a short list. Hinglish and Devanagari also work for the words in product sheets (`naam`, `daam`, `kimat`, `chhoot`, `tasveer`).

Limits: the translation works word by word. A long or unusual sentence may come out odd. When Nimbus is not sure what you meant, it does not guess. It asks, or falls back to the AI. The rules were written by reading and tests, and have not been heard with a real voice on the laptop yet.

## Known limits

- **No Dynamic Link replace API.** There is no public way to make a Premiere clip follow an After Effects comp. Nimbus sends a rendered file (see above) or imports the comp.
- **Output format only through templates.** Scripts cannot set the codec, so the four templates must exist.
- **Essential Properties.** Nimbus fills only text Essential Properties. After Effects can swap media in an Essential Property (`setAlternateSource`, After Effects 18 and newer), but Nimbus does not use it: use an `{image}` layer. Essential Properties raised from a precomp layer cannot go into a Motion Graphics Template, and exporting one has its own rules (VERIFY ON LAPTOP).
- **Trackers.** Only Warp Stabilizer can be started from a script and polled. The 2D tracker, 3D camera tracker and Roto Brush are not scriptable.
- **Third party tools with no API.** Motion Bro, Animation Composer, Flow and Overlord cannot be controlled. Duik is GPL-3: Nimbus can call it if you install it, but never ships it.
- **Project clean up is not built.** There is no "collect files", "reduce project", "replace footage" or "replace font" yet. "Which fonts are missing" is the only hygiene report. Marking audio beats on layer markers is not built either.
- **Cinema 4D renderer comps** are refused by the product video builder.
- **Plug-in effects.** Parameters are found by display name the first time, so a localised After Effects can fail on an effect not in the table.
- **Panel must be open.** If the panel is closed or After Effects is showing a dialog, nothing works until it is back.
- **No UXP yet.** CEP only.
- **Not tested on a real After Effects.** Most of the doubt is in match names, property indexes, and the exact text of error messages.

## Troubleshooting

| What you see | What it means | What to do |
|---|---|---|
| "panel not listed" under Window > Extensions | The panel is not installed, After Effects was open during install, or `PlayerDebugMode` is not set | Say "connect to after effects". Close After Effects. Open it again. If it is still missing, check that `%APPDATA%\Adobe\CEP\extensions\com.nimbus.aftereffects` exists and that `HKCU\Software\Adobe\CSXS.12` (and nearby numbers) holds `PlayerDebugMode = 1` |
| "After Effects did not answer: a dialog may be open" | A dialog (missing footage, font warning, save prompt) is waiting, or After Effects is busy | Close the dialog, or wait for the render preview to finish, and say it again |
| The panel is open but the check says "did not answer" | Wrong port, a firewall, or the panel crashed | Check `NIMBUS_AE_PORT` on both sides and reload the panel |
| Setup says scripts may not write files | The preference is off | Turn on **Allow Scripts To Write Files And Access Network** |
| Setup shows "expression engine: legacy" | The project uses the Legacy ExtendScript engine | Nothing is broken. Nimbus writes text that works in both. To switch: **File > Project Settings > Expressions > JavaScript** |
| "missing fonts" | A project font is not installed | Install it, or say "which fonts are missing" for the list. Nimbus will not swap fonts silently |
| "no output template called ..." | One of the four templates is missing | Make it under **Edit > Templates > Output Module** (see Rendering) |
| `aerender` prints a licence message, or renders nothing | The renderer could not get a licence seat, or After Effects holds it | Sign in to Creative Cloud, close extra After Effects windows, and try again. Exact wording is VERIFY ON LAPTOP, so send the message back |
| A render comes out in the wrong place | Output is `Videos\Nimbus\AE Renders` | Say "open the render folder" |
| "save the project once first" | The project has no file, so no copy can be made | File > Save |
| A change looks wrong | Undo it | One Ctrl+Z takes back the whole skill |

## Related

- [AE-SMOKE.md](AE-SMOKE.md): run the real After Effects checks on the laptop.
- [AE-TEMPLATES.md](AE-TEMPLATES.md): build the product template and brand file.
- `integrations/aftereffects/README.md`: what is inside the panel folder.
