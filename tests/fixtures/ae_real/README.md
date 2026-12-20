# Real After Effects: what the fake guesses

`tests/ae_fake.cjs` is the one shared fake After Effects object model (version `FAKE_MODEL_VERSION`). Every behaviour taken
from Adobe's documentation (ae-scripting.docsforadobe.dev) carries a `doc: <page>` comment in the code. Every behaviour
that is a best guess carries `GUESS[Gnn]`. **Nothing here has run in a real After Effects.** The Windows laptop run
(`tools/editing_smoke.py`, After Effects checks) must confirm each row below; where the real app differs, change the fake
(and the host code that depended on it) and update the row.

How to confirm: open a scratch project, run the snippet in ExtendScript Toolkit / the panel's eval, compare with "Fake does".
Record the answer in the "Real AE" column, then fix `ae_fake.cjs` so the fake matches.

This folder also holds recorded real-app responses once the laptop has produced them (`*.json`, one file per probe, named by
the check). None exist yet: the fake is built from the docs only.

| Id | Fake does (assumption) | How to confirm on the laptop | Real AE |
|----|------------------------|------------------------------|---------|
| G01 | Enum numbers other than KeyframeInterpolationType (6612..6614) and PropertyType (6212..6214) are arbitrary; only names match. | Print `PropertyValueType.TwoD`, `BlendingMode.NORMAL`, ... Code must use names, so only matters if a host literal slipped in. | |
| G02 | Bezier interpolation is a Hermite curve driven by the ease speeds; influence is ignored in `valueAtTime`. | `valueAtTime` at the midpoint of an eased segment vs. the fake. Matters only for tests that assert eased values. | |
| G03 | Order of a layer's top-level properties (Marker, Text/Contents, Masks, Effects, Transform, Audio) and of Transform children; 3D-only props (Orientation, X/Y Rotation) are absent on 2D layers. | Dump `numProperties` and every `matchName` of a 2D and a 3D solid, text, shape layer. | |
| G04 | Version gates: `setTrackMatte` 23, `app.fonts` 24, `expressionEngine` 16, `markerLabel` 14 (only the first is documented). | `typeof layer.setTrackMatte`, `typeof app.fonts` on the installed version. | |
| G05 | Nested `beginUndoGroup` joins the outermost group (one undo entry); `endUndoGroup` with no open group throws. | Nest two groups, run an edit, `executeCommand(undo)` once: how much is undone? Call `endUndoGroup()` alone. | |
| G06 | `File.copy` returns false (no exception) when scripts may not write files, the source is missing, or the target folder is missing. | Copy with the scripting preference off; copy into a missing folder. | |
| G07 | `Folder.create()` creates missing parent folders. | `new Folder("C:/tmp/a/b/c").create()` when `a` does not exist. | |
| G08 | Adding/removing/moving a child of an indexed group (Effect Parade, Mask Parade, Text Animators, Selectors, shape Contents) invalidates every earlier child reference ("Object is invalid"); the group itself and non-indexed siblings stay valid. `_aeCap("refsSurvive")` therefore reports false. | Hold a reference to effect 1, add effect 2, read `ref.name`. Same for masks and shape contents; also after `remove()` and `moveTo()`. | |
| G09 | `group.property(n)` with an out-of-range index returns null (no throw). | `layer.property("ADBE Transform Group").property(99)`. | |
| G10 | `addProperty` appends at the END of the group (an added effect is the last in the stack, `propertyIndex == numProperties`). | Add an effect to a layer with one effect, read `propertyIndex`. Same for masks. | |
| G11 | Adding a second instance of an effect names it "<name> 2", "<name> 3". | Add Gaussian Blur twice, read `.name`. | |
| G12 | `Shape` with vertex/tangent arrays of different lengths is rejected by `setValue` (the message is invented). | Set a mismatched Shape on a mask path. | |
| G13 | `setValue([50])` on a one-dimensional property (Opacity) throws; a plain number is required. | `opacity.setValue([50])`. | |
| G14 | Position/Anchor/Scale accept 2 or 3 numbers regardless of the layer being 2D or 3D (extra z ignored, missing z padded). | `position.setValue([1,2,3])` on a 2D layer; `[1,2]` on a 3D layer. | |
| G15 | Values outside minValue/maxValue are clamped silently (Opacity 250 -> 100). | `opacity.setValue(250); opacity.value`. | |
| G16 | Keys made by `setValueAtTime` start LINEAR/LINEAR with ease speed 0, influence 16.6667. | Create a key, read `keyInInterpolationType`, `keyInTemporalEase`. | |
| G17 | Expressions are not evaluated (`value` is the pre-expression value) unless `opts.expressionEvaluator` is given. | n/a (real AE evaluates); makes `value` of an expression-driven property untrustworthy in tests. | |
| G18 | `setValue`/`setValueAtTime` on a dimension-separated Position leader throws. | Separate Position, then `position.setValue([1,2])`. | |
| G19 | A marker set at an existing marker's time replaces it. | Two `markerProperty.setValueAtTime(1, ...)` calls, read `numKeys`. | |
| G20 | `setTemporalEaseAtKey` also switches the key's in/out interpolation to BEZIER; an array whose length is not the dimension count (spatial = 1, Scale 2D = 2, 3D = 3, Opacity = 1, color = 4) throws (message invented). | Call it with a LINEAR key, read `keyInInterpolationType`; call with the wrong length. | |
| G21 | A syntax error is reported as soon as `expression` is set; it disables the expression (`expressionEnabled` false, `expressionError` set). | `prop.expression = "wiggle(2,"; prop.expressionEnabled; prop.expressionError`. | |
| G22 | The default expression validator only checks balanced brackets and quotes. | Real errors (undefined names, wrong arity) appear at evaluation; check `expressionError` after a read. | |
| G23 | `comp.time = t` rounds to the nearest frame and clamps into `0..duration`. | `comp.time = 0.1234; comp.time` at 24 fps. | |
| G24 | Layers added by script start at time 0 and end at the comp end (footage: its own length). | Add a solid with the comp time at 3 s; read `inPoint`/`outPoint`. | |
| G25 | A text layer starts at the comp centre; a shape layer's position is [0,0]; solids/footage/nulls are centred with the anchor at the middle of the source. | Read `position`/`anchorPoint` right after `addText`/`addShape`/`addSolid`. | |
| G26 | `sourceRectAtTime` for text is estimated (chars * fontSize * 0.55 wide, lines * fontSize * 1.2 high). | Compare with the real rect for a known string. Host code that positions by rect needs the real numbers. | |
| G27 | `layer.duplicate()` keeps the name and puts the copy directly above the original (copy takes the original's index). | Duplicate, read both names and indices. | |
| G28 | `comp.duplicate()` keeps the comp's name. | Duplicate a comp, read `name`. | |
| G29 | Assigning an empty string to `layer.name` returns it to the source name (text layers: to the text). | Set `name = ""`, read `name` and `isNameFromSource`. | |
| G30 | Setting `stretch` scales in/out points around `startTime`. | Stretch a layer with in != start. | |
| G31 | `timeRemapEnabled = true` adds "ADBE Time Remapping" with two keys (in point -> 0, out point -> source duration). | Enable it, read `numKeys`, `keyTime`, `keyValue`. | |
| G32 | `setTrackMatte(matte, type)` turns the matte layer's video switch (`enabled`) off. | Call it, read `matte.enabled`, `isTrackMatte`, `hasTrackMatte`. | |
| G33 | `precompose` re-creates the moved layers in the new comp: every old layer reference becomes invalid; `moveAllAttributes=false` needs exactly one layer. | Hold a layer, precompose it, read `layer.name`. | |
| G34 | Parent compensation (`layer.parent = p`) keeps the layer in place for 2D position, rotation and scale; 3D orientation, skew, and KEYED transform properties are not compensated. | Parent a rotated, scaled layer under a rotated, scaled parent; compare world position via `sourcePointToComp`-style maths or a screenshot. | |
| G35 | The scripting-write preference is `getPrefAsLong("Main Pref Section", "Pref_SCRIPTING_FILE_NETWORK_SECURITY")`; the "... v2" section throws. | Run `aeSetupProbe` and read `scriptingFileNetworkSection`; try both sections. | |
| G36 | Output-module and render-settings stock template lists. | Print `outputModule(1).templates` and `item.templates`. | |
| G37 | `renderQueue.render()` marks queued items DONE instantly and writes nothing. | n/a (real AE blocks and renders); tests must not depend on output files from the fake. | |
| G38 | `app.fonts` shape (allFonts = array of families, each an array of Font with postScriptName, familyName, styleName, isSubstitute); `Project.usedFonts` is NOT modelled (undefined). | Dump `app.fonts.allFonts[0][0]` keys; `typeof app.project.usedFonts`. | |
| G39 | `item.remove()` also removes the layers using it; removing a layer clears the `parent` of its children. | Remove a parent layer, read the child's `parent`. | |
| G40 | Effects from `ae/effects_table.json` are accepted with the param match names listed there (unverified; recorded in `fake.world.unverifiedParams`). | The effects smoke check dumps real param match names; compare. | |
| G41 | `addCamera` gives a 50mm-preset camera: Zoom = comp width x 50 / 36 (2666.67 for 1920 wide), Focus Distance = Zoom, position z = -Zoom; lights sit at z = -400. | Add a camera and a light to a 1920x1080 and a 1080x1920 comp, read `Zoom`, `Position`. | |
| G42 | `app.project.dirty` does not exist (Adobe documents no such attribute); the fake returns undefined unless `opts.projectDirty`. Host code reading it must tolerate undefined. | `typeof app.project.dirty`; edit something and read again. If AE has no flag, drop the "dirty"/"verified" read-backs in state.jsx, quick.jsx, roundtrip.jsx. | |
| G43 | A new render-queue item has status NEEDS_OUTPUT and no output file until `outputModule(1).file` is set; then QUEUED. | Add a comp to the queue, read `status` and `outputModule(1).file` before setting any file. | |

## Not modelled (the fake throws TypeError / returns undefined)

`layer.position`-style shorthands on the layer itself (only `layer.transform.position`, `layer.effect(k)`, `layer.mask(k)`,
`layer.marker`, `layer.text`), Layer Styles, Material/Geometry Options groups, Motion Trackers, text animator expression
selectors, `Project.usedFonts`, `app.activeViewer`, `Window`/panel UI, `app.undo`, real expression evaluation, real media
decoding. A host function that needs one of these fails loudly in the fake: add it here and to the fake together with the
evidence from the laptop.

## Updating the fake

Keep exports stable (`makeApp(opts)` -> `{globals, app, world, undoStack, assertBalanced, fs, ...}`; `tests/ae_host.cjs`
`load(opts)`). Bump `FAKE_MODEL_VERSION` when a behaviour change could flip a passing host test, and run
`node tests/ae_fake_selftest.cjs` plus `python3 -m unittest tests.test_ae_registry`.
