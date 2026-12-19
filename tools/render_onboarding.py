#!/usr/bin/env python3
"""Render the onboarding wizard offscreen to PNG: every step, every state, Windows and Linux, dark only.

  python tools/render_onboarding.py                       # everything -> docs/img/onboarding/
  python tools/render_onboarding.py --steps welcome,brain --states todo,error --os linux
  python tools/render_onboarding.py --scenes kit-buttons,wizard-confirm --scale 1.5
  python tools/render_onboarding.py --strict              # a step file that is missing is a failure

Fixtures: tests/fixtures/onboarding/*.json. wizard.json is the base:
  {ob, setup, live, scale, os: {windows|linux: ob patch}, steps: {<stepId>: {<state>: {ob?, setup?, live?}}}}
Every other file adds `steps.<stepId>.<state>` entries (merged on top). States: todo, checking, ok, error, skipped;
the step's own status in `ob.steps` is set from the state (error = fail, skipped = skip) before the patch is applied.
Extra scenes some parts ship are rendered too (switch off with --no-extras), as <step>-<scenario>.png:
  ui.<scenario> = {osName, live, setup?, ob?, props?}      and      states = [{name, osName, live, setup?, props?}]
`props` are set on the step item after it loads. The step comes from the file's `step`/`_note`/`doc` text (StepXxx) or its `steps` key.

Scenes besides steps: kit-buttons, kit-frame, kit-frame-long, kit-frame-devanagari, wizard-confirm, wizard-nudge,
wizard-nudge-text, wizard-missing-step. Fails (exit 1) on any QML warning or binding loop.
QT_QPA_PLATFORM is forced to offscreen in code: no window ever opens on the desktop.
"""
import argparse
import copy
import json
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"      # never a real window on the user's desktop
os.environ["QT_QUICK_BACKEND"] = "software"
os.environ.setdefault("QT_SCALE_FACTOR", "1")
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from PySide6.QtCore import QEventLoop, QTimer, QUrl, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QFontDatabase, QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
UI = REPO / "shell" / "ui"
WIZ = UI / "OnboardingWizard"
FIXTURES = REPO / "tests" / "fixtures" / "onboarding"
STEPS = ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"]
STEP_FILES = {"welcome": "StepWelcome", "brain": "StepBrain", "mic": "StepMic", "hotkey": "StepHotkey",
              "voicereply": "StepVoiceReply", "connect": "StepConnect", "try": "StepTry"}
STATES = ["todo", "checking", "ok", "error", "skipped"]
STATE_STATUS = {"todo": "todo", "checking": "checking", "ok": "ok", "error": "fail", "skipped": "skip"}
OSES = ["windows", "linux"]
SCENES = ["kit-buttons", "kit-frame", "kit-frame-long", "kit-frame-devanagari",
          "wizard-confirm", "wizard-nudge", "wizard-nudge-text", "wizard-missing-step"]
MARGIN = 20
# Warnings that come from the platform, not from our QML.
IGNORED = [re.compile(p) for p in (r"QStandardPaths", r"propagateSizeHints", r"This plugin does not support", r"QFontDatabase")]

HOST = """
import QtQuick
import "%(wiz)s"
Item {
    id: host
    property int loaderStatus: loader.status
    property real cw: loader.item ? loader.item.implicitWidth : 0
    property real ch: loader.item ? loader.item.implicitHeight : 0
    Rectangle { anchors.fill: parent; color: Look.canvas }
    Component.onCompleted: {
        Look.reducedMotion = true
        Look.textScale = scene.scale
        if (scene.sans !== "") Look.sans = scene.sans
    }
    Loader {
        id: loader
        x: %(margin)d; y: %(margin)d; width: 640
        source: "%(src)s"
        onLoaded: {
            var s = scene
            var it = item
            function put(k, v) { if (k in it) it[k] = v }
            put("ob", s.ob); put("setup", s.setup); put("live", s.live); put("osName", s.osName); put("busy", false)
            put("maxCardHeight", s.maxCardHeight)
            if (s.props) for (var k in s.props) { try { put(k, s.props[k]) } catch (e) { console.log("render: cannot set " + k) } }
            %(after)s
        }
    }
}
"""

KIT_BUTTONS = """
import QtQuick
import "%(wiz)s"
Item {
    id: kit
    implicitWidth: 640; implicitHeight: 190
    Column {
        spacing: 22
        Row { spacing: 10
            Btn { text: "Quiet"; iconName: "bolt" }
            Btn { text: "Selected"; iconName: "bolt"; selected: true }
            Btn { text: "Primary"; primary: true }
            Btn { text: "Danger"; danger: true; selected: true }
            Btn { text: "Hover"; iconName: "tune"; hoverEnabled: false }
            Btn { iconName: "tune"; hint: "Tune" }
        }
        Row { spacing: 10
            Btn { text: "Get started"; primary: true; implicitHeight: 38 }
            Btn { text: "Working"; primary: true; busy: true }
            Btn { text: "Skip setup" }
            Btn { text: "Back"; iconName: "arrow_back" }
            Btn { text: "Allow microphone"; primary: true; iconName: "mic" }
        }
        Row { spacing: 14
            ProgressDots { ob: ({steps: [{id: "welcome", status: "ok"}, {id: "brain", status: "ok"}, {id: "mic", status: "todo"}, {id: "try", status: "todo"}]}); current: "mic" }
            ProgressDots { ob: ({steps: [{id: "welcome", status: "ok"}, {id: "brain", status: "skip"}, {id: "mic", status: "todo"}, {id: "hotkey", status: "todo"}, {id: "try", status: "todo"}]}); current: "welcome" }
        }
    }
}
"""

KIT_FRAME = """
import QtQuick
import QtQuick.Layouts
import "%(wiz)s"
StepFrame {
    ob: ({steps: [{id: "welcome", status: "ok"}, {id: "brain", status: "ok"}, {id: "mic", status: "todo"}, {id: "hotkey", status: "todo"}, {id: "try", status: "todo"}]})
    stepId: "mic"
    title: "%(title)s"
    lead: "%(lead)s"
    primaryText: "%(primary)s"
    skipText: "%(skip)s"
    maxCardHeight: %(max)d
    %(body)s
}
"""

BODY_ROWS = """
    InfoRow { iconName: "mic"; title: "%(a)s"; detail: "%(b)s"; tone: "ok" }
    InfoRow { iconName: "keyboard"; title: "%(a)s"; detail: "%(b)s"; boxed: true }
    InfoRow { iconName: "warning"; title: "%(a)s"; detail: "%(b)s"; tone: "caution"; boxed: true }
    InfoRow { iconName: "sync"; title: "%(a)s"; detail: "%(b)s"; tone: "busy"; boxed: true }
    InfoRow { iconName: "error"; title: "%(a)s"; detail: "%(b)s"; tone: "danger"; boxed: true }
"""


class Capture:
    def __init__(self):
        self.lines = []

    def handler(self, mode, ctx, msg):
        if any(p.search(msg) for p in IGNORED):
            return
        # Qt emits QML problems as warnings with a file:line prefix, plus "Binding loop detected".
        if ".qml" in msg or "Binding loop" in msg or "qml:" in msg.lower() or "is not a type" in msg:
            self.lines.append(msg)
        print("QT:", msg, file=sys.stderr)


def deep_merge(a, b):
    """Return a with b merged in: dicts merge, everything else (lists included) is replaced."""
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def step_of(d, stem):
    """Which step a fixture file is about: `step`, a StepXxx word in `_note`/`doc`, a single `steps` key, or the file name."""
    inv = {v: k for k, v in STEP_FILES.items()}
    for text in (d.get("step"), d.get("_note"), d.get("doc")):
        m = re.search(r"\b(Step[A-Z]\w+)\b", text or "")
        if m and m.group(1) in inv:
            return inv[m.group(1)]
    st = d.get("steps")
    if isinstance(st, dict) and len(st) == 1 and next(iter(st)) in STEPS:
        return next(iter(st))
    return stem if stem in STEPS else None


def load_fixtures(root: Path):
    """Base fixture plus every other file's `steps` entries; extras = [(step, scenario, spec)] from `ui` / `states`."""
    base = json.loads((root / "wizard.json").read_text("utf-8"))
    base["extras"] = []
    for f in sorted(root.glob("*.json")):
        if f.name == "wizard.json":
            continue
        try:
            extra = json.loads(f.read_text("utf-8"))
        except ValueError:
            continue
        if not isinstance(extra, dict):
            continue
        st = extra.get("steps")
        if isinstance(st, dict):
            base["steps"] = deep_merge(base.get("steps", {}), {k: v for k, v in st.items() if isinstance(v, dict)})
        step = step_of(extra, f.stem)
        if step is None:
            continue
        ui = extra.get("ui")
        if isinstance(ui, dict):
            for name, spec in ui.items():
                if isinstance(spec, dict) and ("live" in spec or "osName" in spec):
                    base["extras"].append((step, name, spec))
        states = extra.get("states")
        if isinstance(states, list):
            for spec in states:
                if isinstance(spec, dict) and "name" in spec and ("live" in spec or "osName" in spec):
                    base["extras"].append((step, spec["name"], spec))
    return base


def build_scene(fx, step, state, os_name, scale):
    ob = copy.deepcopy(fx["ob"])
    ob = deep_merge(ob, fx.get("os", {}).get(os_name, {}))
    for s in ob["steps"]:
        if s["id"] == step:
            s["status"] = STATE_STATUS[state]
    ob["current"] = step
    patch = fx.get("steps", {}).get(step, {}).get(state, {})
    ob = deep_merge(ob, patch.get("ob", {}))
    return {
        "ob": ob,
        "setup": deep_merge(fx.get("setup", {}), patch.get("setup", {})),
        "live": deep_merge(fx.get("live", {}), patch.get("live", {})),
        "osName": os_name,
        "scale": scale or fx.get("scale", 1.0),
        "sans": "",
        "maxCardHeight": int(os.environ.get("NIMBUS_RENDER_MAXH", "460")),
    }


def build_extra(fx, step, spec, scale):
    os_name = spec.get("osName", "linux")
    scene = build_scene(fx, step, "todo", os_name, scale)
    scene["ob"] = deep_merge(scene["ob"], spec.get("ob", {}))
    scene["setup"] = deep_merge(scene["setup"], spec.get("setup", {}))
    scene["live"] = deep_merge(scene["live"], spec.get("live", {}))
    scene["props"] = spec.get("props", {})
    return scene


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def render(name, qml_text, scene, out, cap, wait=150, forced_size=None):
    """Render one QML document (already a full file) with `scene` as a context property."""
    view = QQuickView()
    ctx = view.rootContext()
    ctx.setContextProperty("scene", scene)
    ok = True

    def on_warn(warnings):
        nonlocal ok
        for w in warnings:
            if any(p.search(w.toString()) for p in IGNORED):
                continue
            print("QML:", w.toString(), file=sys.stderr)
            cap.lines.append(w.toString())

    view.engine().warnings.connect(on_warn)
    with tempfile.NamedTemporaryFile("w", suffix=".qml", delete=False, dir=tempfile.gettempdir()) as f:
        f.write(qml_text)
        host_path = f.name
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(host_path))
    if view.status() != QQuickView.Status.Ready:
        for e in view.errors():
            print("QML error:", e.toString(), file=sys.stderr)
            cap.lines.append(e.toString())
        os.unlink(host_path)
        return False
    root = view.rootObject()
    view.setWidth(680)
    view.setHeight(forced_size[1] if forced_size else 700)
    view.show()
    spin(120)
    if root.property("loaderStatus") != 1:
        print(f"QML error: {name}: target did not load (Loader status {root.property('loaderStatus')})", file=sys.stderr)
        ok = False
    ch = root.property("ch") or 0
    h = forced_size[1] if forced_size else int(ch) + MARGIN * 2
    view.resize(680, max(80, h))
    spin(120)
    spin(wait)
    img = view.grabWindow()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out))
    print(f"wrote {out} ({img.width()}x{img.height()})")
    view.close()
    os.unlink(host_path)
    return ok


def host_for(src_url, after=""):
    return HOST % {"wiz": WIZ.as_uri(), "src": src_url, "after": after, "margin": MARGIN}


def kit_host(inner_qml):
    """Wrap a standalone item (kit scene) in the host so it gets the canvas, margins and Look settings."""
    path = Path(tempfile.mkdtemp(prefix="nimbus-kit-")) / "Kit.qml"
    path.write_text(inner_qml, "utf-8")
    return host_for(path.as_uri()), path


def kit_scene(name):
    wiz = WIZ.as_uri()
    if name == "kit-buttons":
        return KIT_BUTTONS % {"wiz": wiz}
    long_a = "Nimbus listens only while you hold the key"
    long_b = "A longer line of detail that has to wrap onto a second and a third row when the text size is large."
    if name == "kit-frame":
        return KIT_FRAME % {"wiz": wiz, "title": "Let Nimbus hear you", "lead": "Nimbus listens only while you hold the key or say its name, so you can talk instead of typing.",
                             "primary": "Allow microphone", "skip": "Use typing only", "max": 460,
                             "body": BODY_ROWS % {"a": "Built-in audio", "b": "Default input"}}
    if name == "kit-frame-long":
        return KIT_FRAME % {"wiz": wiz, "title": "Let Nimbus hear you, whenever you ask for it", "lead": long_b + " " + long_b,
                             "primary": "Allow microphone", "skip": "Use typing only", "max": 380,
                             "body": (BODY_ROWS * 3) % {"a": long_a, "b": long_b}}
    if name == "kit-frame-devanagari":
        a = "निम्बस आपकी आवाज़ सुनता है"
        b = "जब आप की दबाते हैं तभी सुनता है, इसलिए आप टाइप करने की जगह बोल सकते हैं।"
        return KIT_FRAME % {"wiz": wiz, "title": a, "lead": b, "primary": "माइक्रोफ़ोन चालू करें",
                             "skip": "केवल टाइपिंग", "max": 460,
                             "body": BODY_ROWS % {"a": a, "b": b}}
    raise KeyError(name)


def wizard_after(scene_name):
    # Lines run inside Loader.onLoaded with `it` = the OnboardingWizard item.
    if scene_name == "wizard-confirm":
        return "it.openWizard({mode: 'full'}); it.askLeave()"
    if scene_name in ("wizard-nudge", "wizard-nudge-text"):
        return "it.barExpanded = true"
    if scene_name == "wizard-missing-step":
        return "it.stepBase = 'file://%s/'; it.openWizard({mode: 'full'})" % tempfile.mkdtemp(prefix="nimbus-nosteps-")
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", type=Path, default=REPO / "docs" / "img" / "onboarding")
    ap.add_argument("--steps", default=",".join(STEPS))
    ap.add_argument("--states", default=",".join(STATES))
    ap.add_argument("--os", dest="oses", default=",".join(OSES))
    ap.add_argument("--scenes", default=",".join(SCENES), help="kit and wizard scenes; '' for none")
    ap.add_argument("--scale", type=float, default=0.0, help="text scale (0.85 .. 1.5); 0 = fixture default")
    ap.add_argument("--fixtures", type=Path, default=FIXTURES)
    ap.add_argument("--no-extras", action="store_true", help="skip the extra scenes parts ship in `ui` / `states`")
    ap.add_argument("--strict", action="store_true", help="a step file that does not exist yet is a failure")
    ap.add_argument("--wait", type=int, default=60)
    args = ap.parse_args()

    fx = load_fixtures(args.fixtures)
    cap = Capture()
    qInstallMessageHandler(cap.handler)
    app = QGuiApplication(sys.argv[:1])
    families = set(QFontDatabase.families())
    sans = next((f for f in ("Google Sans Flex", "Rubik", "Noto Sans") if f in families), "")

    failures = []
    skipped = []
    suffix = "" if not args.scale else f"-x{args.scale:g}"

    def run(name, qml, scene, size=None, allow=()):
        before = len(cap.lines)
        scene["sans"] = sans
        ok = render(name, qml, scene, args.out / f"{name}{suffix}.png", cap, args.wait, size)
        new = [l for l in cap.lines[before:] if not any(re.search(a, l) for a in allow)]
        if not ok or new:
            failures.append(name)

    for step in [s for s in args.steps.split(",") if s]:
        path = WIZ / (STEP_FILES[step] + ".qml")
        if not path.exists():
            skipped.append(step)
            continue
        for os_name in [o for o in args.oses.split(",") if o]:
            for state in [s for s in args.states.split(",") if s]:
                scene = build_scene(fx, step, state, os_name, args.scale)
                run(f"{step}-{state}-{os_name}", host_for(path.as_uri()), scene)

    if not args.no_extras:
        wanted = {x for x in args.steps.split(",") if x}
        for step, name, spec in fx["extras"]:
            path = WIZ / (STEP_FILES[step] + ".qml")
            if step not in wanted or not path.exists():
                continue
            os_tag = spec.get("osName", "linux")
            scene = build_extra(fx, step, spec, args.scale)
            run(f"{step}-{re.sub(r'[^A-Za-z0-9_-]', '-', name)}-{os_tag}", host_for(path.as_uri()), scene)

    for sc in [s for s in args.scenes.split(",") if s]:
        base = build_scene(fx, "welcome", "todo", "linux", args.scale)
        if sc.startswith("kit-"):
            qml, kitpath = kit_host(kit_scene(sc))
            run(sc, qml, base)
        else:
            if sc.startswith("wizard-nudge"):
                for s in base["ob"]["steps"]:
                    if s["id"] in ("welcome", "mic", "hotkey", "voicereply", "connect"):
                        s["status"] = "skip" if s["id"] != "welcome" else "ok"
                base["ob"]["phase"] = "incomplete"
                if sc == "wizard-nudge-text":
                    base["ob"]["nudgeDismissals"] = 3
            qml = host_for((UI / "OnboardingWizard.qml").as_uri(), wizard_after(sc))
            run(sc, qml, base, allow=(r"nimbus-nosteps", r"failed to load") if sc == "wizard-missing-step" else ())

    if skipped:
        print("not present yet (part not merged): " + ", ".join(skipped), file=sys.stderr)
        if args.strict:
            failures.extend("missing:" + s for s in skipped)
    if failures:
        print("FAILED: " + ", ".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
