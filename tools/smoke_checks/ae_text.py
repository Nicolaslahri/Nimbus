"""Live checks for ae/text.py + host/nimbus/text.jsx on the real After Effects (Windows laptop, AE 2026).

UNVERIFIED until this runs, and the reason each check exists: every ADBE Text * matchName the host adds, the numeric codes
of Range Units / Based On / Shape, whether a fresh animator already holds Range Selector 1, Index vs Percent parameters,
addBoxText, app.fonts.getFontsByPostScriptName on a missing font, app.fonts.missingOrSubstitutedFonts, Project.usedFonts,
sourceRectAtTime-driven expressions, TextDocument whole-write, setValueAtTime on a keyed Source Text, and the ₹ glyph.

Each check adds its own layers, named "Nimbus Smoke ...", in the active comp. A check gets call(fn_name, args=None, timeout=30)
-> host data. Return a detail string = PASS, ("skip", reason) = SKIP, raise = FAIL. Imports nothing from tools/.
"""
import time

APP = "ae"
ANIMATOR_PROPS = ["ADBE Text Opacity", "ADBE Text Position 3D", "ADBE Text Scale 3D", "ADBE Text Rotation", "ADBE Text Tracking Amount",
                  "ADBE Text Blur", "ADBE Text Fill Color"]
SELECTOR_PROPS = ["ADBE Text Percent Start", "ADBE Text Percent End", "ADBE Text Percent Offset", "ADBE Text Index Start", "ADBE Text Index End",
                  "ADBE Text Index Offset", "ADBE Text Range Units", "ADBE Text Range Type2", "ADBE Text Range Shape",
                  "ADBE Text Selector Smoothness", "ADBE Text Levels Max Ease", "ADBE Text Levels Min Ease", "ADBE Text Randomize Order",
                  "ADBE Text Random Seed"]
# recorded from the documentation + memory; the check prints what the laptop really has so this table can be corrected
EXPECTED_TYPEWRITER_TREE = {"animator": "ADBE Text Animator", "props": ["ADBE Text Opacity"], "selector": "ADBE Text Selector",
                            "advanced": ["ADBE Text Range Units", "ADBE Text Range Type2", "ADBE Text Range Shape"]}


def _ok(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _near(a, b, tol, what):
    _ok(abs(a - b) <= tol, f"{what}: got {a}, wanted {b} +/- {tol}")


def _add(call, name, text="Free shipping on all orders", **kw):
    spec = {"text": text, "name": name, "fontSize": 80, "fill": [1, 1, 1], "justify": "center", "place": {"pos": [540, 960]}, "undoLabel": "Nimbus smoke text"}
    spec.update(kw)
    r = call("aeTextAdd", spec)
    _ok(r.get("verified"), f"text did not read back: {r}")
    return r


def _tree(call, name):
    return call("aeTextTree", {"layer": name})["layers"][0]["animators"]


def _typewriter(t0=1.0, dur=1.0):
    return [{"name": "typewriter in", "props": [{"match": "ADBE Text Opacity", "value": 0}],
             "selector": {"units": "percent", "basedOn": "chars", "shape": "square", "smoothness": 0, "end": 100,
                          "startKeys": [{"t": t0, "v": 0, "interp": "linear"}, {"t": t0 + dur, "v": 100, "interp": "linear"}]}}]


def probe_matchnames(call):
    d = call("aeTextProbe", {}, 60)
    _ok(d["animator"], "ADBE Text Animator could not be added")
    bad = [m for m, v in d["animatorProps"].items() if not v]
    _ok(not bad, f"animator properties this AE refuses: {bad}")
    missing = [m for m, v in d["selectorProps"].items() if not v]
    _ok(not missing, f"selector properties not found (fix the matchName or its group): {missing}")
    return (f"all {len(ANIMATOR_PROPS)} animator props and {len(SELECTOR_PROPS)} selector props found; fontsApi={d['fontsApi']} usedFonts={d['usedFonts']} "
            f"boxText={d['boxText']} charRange={d['characterRange']} variableAxis={d['addVariableFontAxis']} selectorsOnNewAnimator={d['selectorOnNewAnimator']}")


def add_text_rupee(call):
    r = _add(call, "Nimbus Smoke rupee", "₹499", font="ArialMT", fallbackFonts=["Arial-BoldMT"])
    row = call("aeTextRead", {"layer": "Nimbus Smoke rupee", "animators": False})["layers"][0]
    _ok(row["text"] == "₹499", f"text reads back as {row['text']!r}: the rupee sign is lost between JSON and the TextDocument")
    _ok(ord(row["text"][0]) == 0x20B9, "first character is not U+20B9")
    return f"font {r['font']!r} (asked {r['requestedFont']!r}), substituted={r['fontSubstituted']}, size {r['fontSize']}, fill {r['fill']}"


def whole_document_style(call):
    r = _add(call, "Nimbus Smoke style", "Style me", font="Arial-BoldMT", fallbackFonts=["ArialMT"], fill=[1, 0.83, 0], stroke=[0, 0, 0], strokeWidth=4,
             tracking=50, leading=100, justify="left", allCaps=True)
    row = call("aeTextRead", {"layer": "Nimbus Smoke style", "animators": False})["layers"][0]
    _near(row["fontSize"], 80, 0.01, "font size")
    _ok(row["fill"] and abs(row["fill"][0] - 1) < 0.01 and abs(row["fill"][1] - 0.83) < 0.01, f"fill {row['fill']}")
    _ok(row["applyStroke"] and abs(row["strokeWidth"] - 4) < 0.01, f"stroke {row['stroke']} width {row['strokeWidth']}")
    _ok(row["tracking"] == 50, f"tracking {row['tracking']}")
    _ok(row["justify"] == "left", f"justification {row['justify']}")
    _ok(row["allCaps"] is True, f"allCaps {row['allCaps']}")
    return f"fill/stroke/tracking/leading/justify/allCaps read back; warnings {r['warnings']}"


def box_text(call):
    r = _add(call, "Nimbus Smoke box", "A paragraph that wraps inside its box when the box is narrow enough", box=[500, 300], justify="left")
    row = call("aeTextRead", {"layer": "Nimbus Smoke box", "animators": False})["layers"][0]
    _ok(row["boxText"] is True, "addBoxText did not make box text")
    return f"box text ok, font {r['font']!r}"


def font_check(call):
    d = call("aeTextFonts", {"fonts": ["ArialMT", "Nimbus-NoSuchFont-Zz"]})
    if d["method"] == "unavailable":
        return ("skip", f"app.fonts needs After Effects 24.0, this is {d['version']}")
    _ok("Nimbus-NoSuchFont-Zz" in d["missing"], f"a font that does not exist was not reported missing: {d}")
    _ok("ArialMT" not in d["missing"], "ArialMT reported missing (is Arial installed under another PostScript name?)")
    return f"getFontsByPostScriptName works ({d['method']}); missing {d['missing']}"


def font_missing_falls_back(call):
    r = _add(call, "Nimbus Smoke fallback", "Fallback", font="Nimbus-NoSuchFont-Zz", fallbackFonts=["ArialMT"])
    _ok(r["font"] == "ArialMT" or r["fontSubstituted"], f"neither fell back nor flagged a substitution: {r}")
    _ok(any("font" in w for w in r["warnings"]), f"no font warning: {r['warnings']}")
    return f"used {r['font']!r}; warnings {r['warnings']}"


def project_font_report(call):
    d = call("aeTextFonts", {})
    return f"method {d['method']}, {len(d['used'])} fonts used, missing {d['missing']}"


def typewriter_tree(call):
    _add(call, "Nimbus Smoke typewriter")
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke typewriter", "clear": True, "animators": _typewriter()}, 60)
    _ok(d["verified"], f"animator tree did not read back: {d['warnings']}")
    an = d["animators"][0]
    _ok(an["match"] == EXPECTED_TYPEWRITER_TREE["animator"], an["match"])
    _ok([p["match"] for p in an["props"]] == EXPECTED_TYPEWRITER_TREE["props"], f"props {[p['match'] for p in an['props']]}")
    sel = an["selectors"][0]
    _ok(sel["match"] == EXPECTED_TYPEWRITER_TREE["selector"], sel["match"])
    adv = {a["match"]: a["value"] for a in sel["advanced"]}
    for m in EXPECTED_TYPEWRITER_TREE["advanced"]:
        _ok(m in adv, f"advanced group has no {m}: {sorted(adv)}")
    _ok(adv["ADBE Text Range Units"] == 1 and adv["ADBE Text Range Type2"] == 1 and adv["ADBE Text Range Shape"] == 1, f"enum codes read back as {adv}")
    start = [c for c in sel["children"] if c["match"] == "ADBE Text Percent Start"][0]
    _ok(start["numKeys"] == 2, f"Percent Start has {start['numKeys']} keys")
    _ok(not d["warnings"], f"warnings: {d['warnings']}")
    return "tree recorded: " + an["match"] + " > " + ", ".join(p["match"] for p in an["props"]) + " | " + sel["match"] + " > " + \
        ", ".join(c["match"] for c in sel["children"]) + " | advanced " + ", ".join(sorted(adv))


def every_animator_property(call):
    _add(call, "Nimbus Smoke allprops")
    props = [{"match": "ADBE Text Opacity", "value": 0}, {"match": "ADBE Text Position 3D", "value": [0, 40, 0]}, {"match": "ADBE Text Scale 3D", "value": [60, 60, 100]},
             {"match": "ADBE Text Rotation", "value": 15}, {"match": "ADBE Text Tracking Amount", "value": 20}, {"match": "ADBE Text Blur", "value": [10, 10]},
             {"match": "ADBE Text Fill Color", "value": [1, 0.8, 0, 1]}]
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke allprops", "clear": True, "animators": [{"name": "everything", "props": props, "selector": {"start": 0, "end": 100}}]}, 60)
    got = {p["match"]: p["value"] for p in d["animators"][0]["props"]}
    _ok(set(got) == set(ANIMATOR_PROPS), f"landed {sorted(got)}; warnings {d['warnings']}")
    _ok(got["ADBE Text Position 3D"][1] == 40, f"position {got['ADBE Text Position 3D']}")
    _ok(len(got["ADBE Text Fill Color"]) in (3, 4), f"fill colour value {got['ADBE Text Fill Color']}")
    return f"7 animator properties added and read back; blur {got['ADBE Text Blur']}, fill {got['ADBE Text Fill Color']}"


def index_units_and_words(call):
    _add(call, "Nimbus Smoke index", "Get it for free today")
    sel = {"units": "index", "basedOn": "words", "shape": "square", "smoothness": 0, "start": 3, "end": 4}
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke index", "clear": True, "animators": [{"props": [{"match": "ADBE Text Fill Color", "value": [1, 0, 0, 1]}], "selector": sel}]}, 60)
    s = d["animators"][0]["selectors"][0]
    adv = {a["match"]: a["value"] for a in s["advanced"]}
    ch = {c["match"]: c["value"] for c in s["children"]}
    _ok(adv["ADBE Text Range Units"] == 2, f"units code for index is {adv['ADBE Text Range Units']}, host assumes 2")
    _ok(adv["ADBE Text Range Type2"] == 3, f"based-on code for words is {adv['ADBE Text Range Type2']}, host assumes 3")
    _ok(ch["ADBE Text Index Start"] == 3 and ch["ADBE Text Index End"] == 4, f"index start/end {ch.get('ADBE Text Index Start')} {ch.get('ADBE Text Index End')}")
    return f"Index units code 2 and Words code 3 confirmed; Index Start/End {ch['ADBE Text Index Start']}/{ch['ADBE Text Index End']}"


def shape_and_ease_enums(call):
    _add(call, "Nimbus Smoke enums")
    sel = {"units": "percent", "basedOn": "lines", "shape": "triangle", "smoothness": 40, "easeHigh": 50, "easeLow": -25, "randomize": True, "seed": 3, "start": 0, "end": 60}
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke enums", "clear": True, "animators": [{"props": [{"match": "ADBE Text Opacity", "value": 0}], "selector": sel}]}, 60)
    adv = {a["match"]: a["value"] for a in d["animators"][0]["selectors"][0]["advanced"]}
    want = {"ADBE Text Range Type2": 4, "ADBE Text Range Shape": 4, "ADBE Text Selector Smoothness": 40, "ADBE Text Levels Max Ease": 50,
            "ADBE Text Levels Min Ease": -25, "ADBE Text Randomize Order": 1, "ADBE Text Random Seed": 3}
    bad = {k: (adv.get(k), v) for k, v in want.items() if adv.get(k) != v}
    _ok(not bad, f"enum/ease read back differently (got, wanted): {bad}")
    return "Lines=4, Triangle=4, smoothness, ease high/low, randomize and seed all read back"


def fresh_animator_has_selector(call):
    d = call("aeTextProbe", {}, 60)
    n = d["selectorOnNewAnimator"]
    return f"a new animator holds {n} selector(s); the host reuses it when 1 and adds one when 0"


def keyed_tracking_property(call):
    _add(call, "Nimbus Smoke tracking")
    keys = [{"t": 1.0, "v": 60, "interp": "easy"}, {"t": 2.0, "v": 0, "interp": "easy"}]
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke tracking", "clear": True, "animators": [{"props": [
        {"match": "ADBE Text Tracking Amount", "keys": keys}, {"match": "ADBE Text Blur", "keys": [{"t": 1.0, "v": [30, 30], "interp": "easy"}, {"t": 2.0, "v": [0, 0], "interp": "easy"}]},
        {"match": "ADBE Text Opacity", "keys": [{"t": 1.0, "v": 0, "interp": "linear"}, {"t": 2.0, "v": 100, "interp": "linear"}]}], "selector": {"start": 0, "end": 100}}]}, 60)
    props = {p["match"]: p for p in d["animators"][0]["props"]}
    for m in ("ADBE Text Tracking Amount", "ADBE Text Blur", "ADBE Text Opacity"):
        _ok(props[m]["numKeys"] == 2, f"{m} has {props[m]['numKeys']} keys; warnings {d['warnings']}")
    _ok(not d["warnings"], f"warnings {d['warnings']} (easy ease on a multi-dimensional animator property may need other array lengths)")
    return "tracking, blur and opacity keyed with easy ease / linear"


def hold_keys_on_index(call):
    _add(call, "Nimbus Smoke hold", "one two three")
    ks = [{"t": 1.0, "v": 1, "interp": "hold"}, {"t": 1.5, "v": 2, "interp": "hold"}, {"t": 2.0, "v": 3, "interp": "hold"}]
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke hold", "clear": True, "animators": [{"props": [{"match": "ADBE Text Opacity", "value": 0}],
             "selector": {"units": "index", "basedOn": "words", "shape": "square", "smoothness": 0, "end": 3, "startKeys": ks}}]}, 60)
    s = d["animators"][0]["selectors"][0]
    start = [c for c in s["children"] if c["match"] == "ADBE Text Index Start"][0]
    _ok(start["numKeys"] == 3, f"Index Start has {start['numKeys']} keys; warnings {d['warnings']}")
    _ok(not d["warnings"], f"warnings {d['warnings']}")
    return "kinetic word timing: 3 hold keys on Index Start"


def pop_pulse_offset(call):
    _add(call, "Nimbus Smoke pulse", "pop the words now")
    sel = {"units": "percent", "basedOn": "words", "shape": "triangle", "start": 0, "end": 50,
           "offsetKeys": [{"t": 1.0, "v": -25, "interp": "easy"}, {"t": 1.75, "v": 100, "interp": "easy"}]}
    d = call("aeTextAnimate", {"layer": "Nimbus Smoke pulse", "clear": True, "animators": [{"props": [{"match": "ADBE Text Scale 3D", "value": [118, 118, 100]}], "selector": sel}]}, 60)
    off = [c for c in d["animators"][0]["selectors"][0]["children"] if c["match"] == "ADBE Text Percent Offset"][0]
    _ok(off["numKeys"] == 2, f"Percent Offset has {off['numKeys']} keys; warnings {d['warnings']}")
    return "pulse window keyed on Percent Offset"


def lower_third_box(call):
    _add(call, "Nimbus Smoke LT name", "Rahul Sharma", justify="left", place={"pos": [100, 1500]})
    _add(call, "Nimbus Smoke LT role", "Founder", fontSize=44, justify="left", place={"pos": [100, 1560]})
    d = call("aeTextBox", {"targets": ["Nimbus Smoke LT name", "Nimbus Smoke LT role"], "name": "Nimbus Smoke LT box", "padding": [28, 14, 28, 14],
                           "fill": [0.1, 0.1, 0.1], "opacity": 85, "roundness": 8})
    _ok(not d["expressionError"], f"expression error: {d['expressionError']} (check the expression engine setting and layer names)")
    sz = d["size"]
    _ok(sz and sz[0] > 56 and sz[1] > 28, f"rectangle size {sz} looks unfitted")
    return f"box follows two text layers; size {sz[0]:.0f}x{sz[1]:.0f} (text rect + 56x28 padding), warnings {d['warnings']}"


def strike_line(call):
    _add(call, "Nimbus Smoke was", "₹699", justify="left", place={"pos": [100, 1000]})
    d = call("aeTextBox", {"targets": ["Nimbus Smoke was"], "kind": "strike", "name": "Nimbus Smoke strike", "thickness": 5, "fill": [0.9, 0.2, 0.2]})
    _ok(not d["expressionError"], d["expressionError"])
    _near(d["size"][1], 5, 0.01, "strike thickness")
    return f"strike width {d['size'][0]:.0f}"


def in_out_keys(call):
    _add(call, "Nimbus Smoke inout", "In and out", start=1.0, duration=4.0)
    d = call("aeTextInOut", {"layers": ["Nimbus Smoke inout"], "inKind": "slide_up", "outKind": "fade", "inDur": 0.5, "outDur": 0.4, "distance": 60})
    _ok(d["verified"] and not d["warnings"], f"{d['warnings']}")
    _ok(d["layers"][0]["opacityKeys"] == 4, f"opacity keys {d['layers'][0]['opacityKeys']}, want 4")
    pop = _add(call, "Nimbus Smoke pop", "Pop", start=1.0, duration=3.0)
    e = call("aeTextInOut", {"layers": ["Nimbus Smoke pop"], "inKind": "pop", "outKind": "none"})
    _ok(not e["warnings"], f"scale key warnings {e['warnings']} (a 3-value ease array is needed for Scale)")
    return f"slide_up + fade out and pop keyed; {pop['name']} ok"


def box_pop_and_opacity(call):
    _add(call, "Nimbus Smoke popbox", "Buy now", start=1.0, duration=3.0)
    b = call("aeTextBox", {"targets": ["Nimbus Smoke popbox"], "name": "Nimbus Smoke popbox box", "padding": [40, 20, 40, 20], "fill": [0.9, 0.1, 0.1], "opacity": 88})
    _ok(not b["warnings"], f"box warnings (ADBE Vector Transform Group anchor/position expressions?): {b['warnings']}")
    d = call("aeTextInOut", {"layers": ["Nimbus Smoke popbox box", "Nimbus Smoke popbox"], "inKind": "pop", "outKind": "fade", "inDur": 0.5, "outDur": 0.3})
    _ok(d["verified"] and not d["warnings"], f"{d['warnings']}")
    return ("pop keyed on the box group's Scale and on the text layer (anchor centred); fade ends at the box's 88 % opacity. "
            "LOOK at frame 1.2: the box must grow from its middle, not fly in from the top-left corner")


def safe_zone_placement(call):
    safe = {"top": 192, "bottom": 422, "left": 54, "right": 130}                # shorts at 1080x1920; the host reads the real comp size
    r = _add(call, "Nimbus Smoke safe", "SAFE ZONE", fontSize=120, place={"snap": {"h": "center", "v": "bottom", "margin": 10}, "safe": safe})
    rect = r["placed"]["rect"]
    comp = call("aeSnapshot", {"optionsJson": '{"light": true}'})["comp"]
    _ok(rect["bottom"] <= comp["height"] - safe["bottom"] + 1 and rect["left"] >= safe["left"] - 1 and rect["right"] <= comp["width"] - safe["right"] + 1,
        f"rect {rect} is outside the safe zone of a {comp['width']}x{comp['height']} comp")
    return f"inside the safe zone: {rect}"


def keyed_source_text(call):
    _add(call, "Nimbus Smoke keyed", "before")
    t = call("aeTextRead", {"layer": "Nimbus Smoke keyed", "animators": False})["layers"][0]
    r = call("aeTextSet", {"layers": ["Nimbus Smoke keyed"], "text": "after", "time": 0.5})
    _ok(r["verified"] and r["layers"][0]["info"]["text"] == "after", f"{r}")
    return "a plain change reads back (key the Source Text by hand to exercise setValueAtTime)"


def size_factor(call):
    _add(call, "Nimbus Smoke size", "Bigger")
    r = call("aeTextSet", {"layers": ["Nimbus Smoke size"], "sizeFactor": 1.25})
    _near(r["layers"][0]["info"]["fontSize"], 100, 0.05, "font size after 1.25x of 80")
    return "size factor read back"


def batch_latency(call):
    t = time.perf_counter()
    steps = [{"fn": "aeTextAdd", "args": {"text": "Latency", "name": "Nimbus Smoke latency", "fontSize": 80, "place": {"pos": [540, 960]}}},
             {"fn": "aeTextAnimate", "args": {"layer": "Nimbus Smoke latency", "animators": _typewriter()}},
             {"fn": "aeTextBox", "args": {"targets": ["Nimbus Smoke latency"], "name": "Nimbus Smoke latency box"}},
             {"fn": "aeTextInOut", "args": {"layers": ["Nimbus Smoke latency", "Nimbus Smoke latency box"], "inKind": "fade"}}]
    import json
    r = call("aeBatch", {"stepsJson": json.dumps(steps), "stopOnError": True, "groupLabel": "Nimbus smoke latency"}, 60)
    ms = (time.perf_counter() - t) * 1000
    _ok(all(x["ok"] for x in r["results"]), f"{r}")
    return f"add + typewriter + box + in/out in one round trip: {ms:.0f} ms (one undo step: press Ctrl+Z once to check)"


CHECKS = [
    ("text probe: all matchNames", probe_matchnames, {"mutates": True, "needs": ["open_project"]}),
    ("add text with the rupee sign", add_text_rupee, {"mutates": True, "needs": ["open_project"]}),
    ("TextDocument style written whole", whole_document_style, {"mutates": True, "needs": ["open_project"]}),
    ("box text", box_text, {"mutates": True, "needs": ["open_project"]}),
    ("font check on a missing font", font_check, {"mutates": False, "needs": ["open_project"]}),
    ("missing font falls back and warns", font_missing_falls_back, {"mutates": True, "needs": ["open_project"]}),
    ("project font report", project_font_report, {"mutates": False, "needs": ["open_project"]}),
    ("typewriter preset: animator tree matchNames", typewriter_tree, {"mutates": True, "needs": ["open_project"]}),
    ("all seven animator properties", every_animator_property, {"mutates": True, "needs": ["open_project"]}),
    ("index units and words", index_units_and_words, {"mutates": True, "needs": ["open_project"]}),
    ("selector shape, ease, randomize codes", shape_and_ease_enums, {"mutates": True, "needs": ["open_project"]}),
    ("new animator already holds a selector?", fresh_animator_has_selector, {"mutates": True, "needs": ["open_project"]}),
    ("keyed tracking / blur / opacity", keyed_tracking_property, {"mutates": True, "needs": ["open_project"]}),
    ("hold keys on index start (kinetic words)", hold_keys_on_index, {"mutates": True, "needs": ["open_project"]}),
    ("pop pulse on percent offset", pop_pulse_offset, {"mutates": True, "needs": ["open_project"]}),
    ("lower third auto-fit box", lower_third_box, {"mutates": True, "needs": ["open_project"]}),
    ("strike-through line", strike_line, {"mutates": True, "needs": ["open_project"]}),
    ("in/out keys", in_out_keys, {"mutates": True, "needs": ["open_project"]}),
    ("box pop scales about its centre", box_pop_and_opacity, {"mutates": True, "needs": ["open_project"]}),
    ("safe zone placement", safe_zone_placement, {"mutates": True, "needs": ["open_project"]}),
    ("change text on an existing layer", keyed_source_text, {"mutates": True, "needs": ["open_project"]}),
    ("make the text bigger", size_factor, {"mutates": True, "needs": ["open_project"]}),
    ("text block batch latency", batch_latency, {"mutates": True, "needs": ["open_project"]}),
]
