# Nimbus widgets

Small things that live on your desktop: a clock, what is playing, CPU and memory, your next meeting, a number from your
home server. A widget is either a **spec** (a JSON file, no code) or a **QML widget** (a checked QML file). Both are
kept in the config folder, drawn in the Nimbus look, and can be dragged, resized, hidden and deleted.

- Linux: `~/.config/nimbus/widgets/` (`$XDG_CONFIG_HOME/nimbus/widgets/`)
- Windows: `%APPDATA%\nimbus\widgets\`
- Positions, sizes, visibility and per-widget variables: `widgets-state.json` next to it.
- Secrets (see "Secrets"): `widgets-secrets.json`, readable only by you (chmod 600).

Set `NIMBUS_CONFIG_DIR` to use another folder (tests do).

## Using widgets

| Say or type | Does |
|---|---|
| "add a clock widget" (also: now playing, system, timers, notes, agenda) | creates it from a built-in template |
| "hide the clock widget" / "show my notes widget" | hides or shows it (it keeps its place) |
| "what widgets do I have" | lists them |
| "delete the notes widget" | asks first, then deletes the files |

Settings has a **Widgets** tab: show/hide, delete (asks first) and `+` buttons for the built-in templates. Hover a widget
for a hide button (top right) and a resize grip (bottom right); drag anywhere else on it to move it. Files you drop in
the widgets folder are picked up within a couple of seconds, and a file with mistakes is listed with the first error
instead of being run.

## A spec widget

```json
{
  "version": 1,
  "id": "now-playing",
  "name": "Now playing",
  "layer": "bottom",
  "size": {"w": 320, "h": 130, "min_w": 200, "min_h": 100},
  "sources": {"np": {"type": "media"}},
  "actions": {"toggle": {"type": "run", "text": "play pause"}},
  "root": {"type": "column", "children": [
    {"type": "text", "text": "{{ np.title | default:\"Nothing playing\" | trunc:34 }}", "size": 17, "weight": "bold"},
    {"type": "progress", "value": "{{ np.progress }}", "max": 1, "when": "np.active"},
    {"type": "button", "text": "{{ np.playing | yesno:\"Pause\":\"Play\" }}", "icon": "play_pause", "action": "toggle"}
  ]}
}
```

### Top level

| Key | Meaning |
|---|---|
| `version` | `1`. Nimbus refuses a version it does not know. |
| `id` | 1-40 characters of `a-z 0-9 - _`. **Must equal the file name** (`now-playing.json`). |
| `name`, `description` | shown in the list. |
| `kind` | `"spec"` (default) or `"qml"`. |
| `layer` | `"bottom"` (on the desktop, under your windows; default) or `"overlay"` (floats above them). |
| `size` | `w`, `h` (default 260x140), `min_w`, `min_h`. |
| `position` | optional first position `{x, y}`: logical pixels from the top-left of the screen. After you move it, the saved position wins. |
| `draggable`, `resizable` | default true. |
| `style` | `background`: `glass` (default), `solid`, `none`; `radius` (22), `padding` (14), `accent` (a colour). |
| `vars` | the widget's own state, e.g. `{"big": false}`; changed by `set` / `toggle` actions, kept across restarts. Read as `vars.big`. |
| `sources` | live data, see below. |
| `actions` | what buttons do, see below. |
| `root` | the picture: one node. |

### Colours

`cyan violet ink dim danger warn ok` (the Nimbus palette) or `#rgb`, `#rrggbb`, `#aarrggbb`.

### Nodes

Every node has `type`, and optionally `when` (an expression: the node is skipped when it is false), `grow` (take the
spare space), `width`, `height`, `opacity`.

| type | properties |
|---|---|
| `column`, `row` | `children`, `spacing`, `align` (`start` `center` `end`, columns only) |
| `stack` | `children`, drawn on top of each other from the top-left |
| `text` | `text`, `size` (px), `weight` (`normal` `medium` `bold`), `color`, `align`, `lines` (max lines, default 1), `mono` |
| `image` | `src` (http/https/file address), `width`, `height`, `fit` (`cover` `contain`) |
| `progress` | `value`, `max` (default 1), `label`, `color`, `height` (bar thickness, or ring size), `style` (`bar` or `ring`) |
| `button` | `text`, `icon` (a Material Symbols name), `action` (a key of `actions`), `args`, `style` (`filled` or `ghost`), `color` |
| `spacer`, `divider` | |
| `list` | `items` (an expression giving a list), `item` (the node to repeat; inside it `it` is the element and `index` its number), `limit` (default 20, max 50), `empty` (a node shown when there is nothing), `direction` (`column` or `row`), `spacing` |

Limits: 200 nodes in a spec, 8 levels deep, 400 nodes after lists are expanded.

### Templates and expressions

`{{ ... }}` inside any text property is replaced by a value. A property that is exactly one `{{ }}` keeps the value's
type (a number stays a number). `when` and `items` take the expression without the braces.

Expressions read data with `source.field`, `list.0`, `a.b[2].c`, and can use `+ - * / %`, `== != < <= > >=`, `&& || !`,
numbers, `"strings"`, `true false null`, and `( )`. A missing value is empty, never an error. There are **no function
calls and no attribute access**: a spec cannot run code.

Filters chain with `|`, arguments after `:` (`trunc:30`, `yesno:"on":"off"`):

`round[:n]` `int` `upper` `lower` `title` `trim` `trunc:n` `default:x` `pct` `duration` (seconds to `m:ss` / `h:mm:ss`)
`bytes` `clock:fmt` (epoch seconds to a time, `%H:%M`, `%-d %b`; `%-d`, `%-I` work on Windows too) `ago` `in` (epoch to
"in 5 min") `len` `join:sep` `first` `yesno:a:b` `clamp:lo:hi`

### Sources (data bindings)

Declare each under `sources` with a name of your choice; templates read `name.field`. `every` is seconds between
samples (the least allowed is in brackets). Sources are only sampled while a widget that uses them is shown, and shared
between widgets that ask for the same thing. If a source fails, the last good values stay and `name.ok` is false with
`name.error` set.

| type | fields |
|---|---|
| `clock` [1 s] (`tz`: optional zone name) | `ts` `time` (`14:07`) `time12` `ampm` `seconds` `hour` `minute` `second` `weekday` `weekday_short` `month` `month_short` `day` `year` `date` (`Sat 19 Dec`) `iso` |
| `system` [1 s] | `cpu` `ram` `ram_used_gb` `ram_total_gb` `disk` `disk_free_gb` (percentages 0-100), `battery` `charging` `has_battery`, and with an NVIDIA card `gpu` `gpu_mem` `gpu_name` `gpu_used_gb` `gpu_total_gb`. Fields the OS cannot give are absent. |
| `media` [1 s] | `active` `playing` `title` `artist` `art` `pos` `len` `progress` (0-1) `player` |
| `timers` [1 s] | `items` (each: `label` `kind` `remaining` `total` `progress` `at`), `count`, `next` (the first item), `next_remaining` |
| `calendar` [30 s, default 300] (`days` 1-31, `limit` 1-20) | `items` (each: `title` `when` `start` `end` `all_day` `where` `today`), `count`, `next`, `configured`. Needs the calendar set up (iCal address). |
| `notes` [2 s, default 30] (`limit`) | `items` (newest first), `count`, `latest` |
| `http_json` [10 s, default 60] | see below |

#### `http_json`

```json
"w": {"type": "http_json", "url": "https://api.open-meteo.com/v1/forecast?latitude=19&longitude=73&current=temperature_2m",
      "every": 300, "pick": {"temp": "current.temperature_2m"}, "headers": {"Authorization": "Bearer ${secret:WX}"}}
```

- `pick` maps a name to a dotted path in the response (`list.0.name`); `w.temp` then works. The whole document is
  `w.json`.
- The address is fixed text (no `{{ }}`), `http` or `https`, no `user:pass@`. Responses over 512 KB are refused.
  Redirects are checked the same way.
- **LAN and localhost addresses** (`192.168.x.x`, `10.x`, `127.0.0.1`, `*.local` names that resolve privately) are
  blocked until you say yes: Nimbus asks once ("Let the widget ... read 192.168.0.62 on your network?") and remembers the
  host for that widget.

### Actions (buttons back to Nimbus)

Defined under `actions`, referenced by a button's `action`. `args` on the button (templated, so a list item can pass
`{{ it.id }}`) are available in the action as `args.name`.

| type | properties | does |
|---|---|---|
| `run` | `text`, `confirm` | runs `text` exactly as if you had typed it in the bar (instant commands, or the AI) |
| `open_url` | `url` | opens an http(s) address in your browser |
| `timer` | `seconds`, `label` | starts a timer (through "set a timer for ...") |
| `note` | `text` | saves a note |
| `set` / `toggle` | `var`, `value` | changes one of the widget's `vars` |
| `refresh` | | samples every source now |
| `hide` | | hides the widget |
| `http` | `url`, `method` (default POST), `body`, `headers` | sends a request; **always asks first** |
| `sequence` | `steps` (names of other actions) | runs them in order |

**Nimbus asks before anything risky.** The widget shows "Run: ...? Yes / No" in place when:

- the action has `"confirm": true` or a `"confirm": "Question?"`;
- a `run` text mentions sending, messaging, emailing, posting, deleting, removing, buying, paying, ordering, booking,
  restarting, shutting down, killing and similar words;
- a `run` text is built from data the user did not write (`args`, an `http_json` source, the calendar or notes), so a web
  response can never run a command by itself;
- it is an `http` action.

Deleting a widget always asks. Nothing is sent, deleted or bought from a widget without a yes.

## A QML widget

For drawings a spec cannot make. Put `my-gauge.json` and `my-gauge.qml` in the widgets folder:

```json
{"version": 1, "id": "my-gauge", "name": "Gauge", "kind": "qml", "qml": "my-gauge.qml",
 "size": {"w": 200, "h": 200}, "sources": {"sys": {"type": "system"}},
 "actions": {"top": {"type": "run", "text": "what is using my cpu"}}}
```

```qml
import QtQuick

Item {
    property var widget: null                    // Nimbus sets this; the root item must declare it
    readonly property real cpu: widget && widget.data.sys ? (widget.data.sys.cpu || 0) : 0
    Rectangle {
        anchors.centerIn: parent; width: 120 * (0.5 + cpu / 200); height: width; radius: width / 2
        color: widget ? widget.theme.cyan : "cyan"
        MouseArea { anchors.fill: parent; onClicked: widget.act("top") }
    }
    Text { anchors.centerIn: parent; text: cpu + "%"; color: "white" }
}
```

`widget.data` holds every source (`widget.data.sys.cpu`), `widget.vars` the variables, `widget.theme` the palette
(`cyan violet ink dim danger glass hairline sans`), `widget.name` the name, and `widget.act("name", {args})` presses an
action (with the same confirmation rules). The card, close button and resize grip are drawn around your item.

**What a QML widget may not do** (checked when it is saved and every time it is loaded; a widget that fails shows its
reason in the list and is not run):

- imports other than `QtQuick`, `QtQuick.Layouts`, `QtQuick.Shapes`;
- types other than: Item Rectangle Text Row Column Grid Flow RowLayout ColumnLayout GridLayout Repeater MouseArea Timer
  Canvas Shape ShapePath Path* Gradient GradientStop Rotation Scale Translate the animation types Behavior State
  Transition PropertyChanges QtObject HoverHandler TapHandler (and `component` types you declare yourself);
- `Image`, `Loader`, `Component`, `Process`, `Window`, `XMLHttpRequest`, `WebSocket`, `eval`, `Qt.createQmlObject`,
  `Qt.openUrlExternally` and any other `Qt.` function except colour/size helpers and date formatting;
- any `http://`, `https://` or `file://` text, and `source:` / `url:` properties;
- `parent` other than `anchors.fill: parent`, `anchors.centerIn: parent` and `parent.width` / `height` / `x` / `y`;
  `.parent`, `.children`, `.window`, `.contentItem` on anything.

This is a static allow-list that keeps a widget to drawing and `widget.data` / `widget.act()`. It is **not** an
operating-system sandbox. Only run QML you wrote or have read. Nimbus never downloads a widget by itself.

## Secrets

`http_json` headers (and `http` actions) may contain `${secret:NAME}`. Store the value with
`{"cmd": "widget_secret", "name": "NAME", "value": "..."}` on the daemon (an empty value removes it); it goes to
`widgets-secrets.json` (chmod 600; on Windows it lives in your own `%APPDATA%` profile folder). A missing secret fails
the request instead of sending a blank header. Secret values are replaced by `***` in error messages and are never put
in events, logs or widget files. Do not paste keys into the spec.

## For people building on this (daemon protocol)

`widgets.py` is GUI-free. nimbusd.py owns one `widgets.Engine` and forwards every `{"cmd": "widget_*"}` line to it.

Commands: `widget_list`, `widget_reload`, `widget_show|hide|toggle {id}`, `widget_move {id, x, y, screen}`,
`widget_resize {id, w, h}`, `widget_action {id, action, args}`, `widget_answer {token, ok}`, `widget_delete {id}` (asks),
`widget_create {template | spec, qml?, id?, replace?}`, `widget_secret {name, value}`.

Events (the same JSON lines as the rest of the daemon: `{"ev": ..., "data": ...}`):

| ev | data |
|---|---|
| `widgets` | `{widgets: [{id name kind layer visible broken errors x y w h min_w min_h screen draggable resizable ...}], templates: [...]}` |
| `widget_frame` | `{id, frame: {v, style, root}}` the resolved picture of a spec widget; sent only when it changed |
| `widget_qml` | `{id, source, style}` a QML widget's checked text; `widget_data` `{id, data, vars}` its live data |
| `widget_confirm` | `{token, id, kind: action\|host\|delete\|closed, prompt}`; answer with `widget_answer` |
| `widget_run` | `{id, text}` the UI sends `text` as if typed |
| `widget_error` | `{id, error}` |

To add a data source: write a function `fn(params, ctx) -> dict` in `widget_sources.py`, add it to `SOURCES`, `SOURCE_TYPES`
and `EVERY`, and document its fields above. To add a node type: add it to `NODE_PROPS` in `widgets.py`, resolve it in
`_render_node` if it needs computed fields, and draw it in `shell/WidgetNode.qml`. A spec/QML widget made by an AI goes
through `widget_create`, which validates everything the same way as a file.

Platform code: Linux draws widgets in `shell/WidgetLayer.qml` (one Quickshell `PanelWindow` per widget on the bottom or
overlay layer); Windows in `windows/widgets_win.py` (one frameless Qt window each, `StaysOnBottom` or `StaysOnTop`,
never takes focus). Both draw with `shell/WidgetView.qml`. On other systems, sources degrade to what `psutil` and the
standard library give and the Qt host in `windows/widgets_win.py` runs unchanged.

## Tests

`python3 -m unittest discover -s tests` runs the widget tests: `tests/test_widgets.py` (language, validation, sources,
engine, actions, secrets), `tests/test_widget_render.py` (draws every template offscreen with the shared QML; set
`NIMBUS_RENDER_OUT=dir` to keep the pictures) and `tests/test_widgets_win.py` (the Windows windows with the cursor and
mouse button replaced). The QML files pass `qmllint` apart from the Quickshell-only types shown in the existing bar.
