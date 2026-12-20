"""Live checks for the layer/property resolver (A03). Run on the laptop with After Effects open and the Nimbus panel.

Mutating checks work on a scratch solid named "Nimbus Resolve Scratch" in the active comp (the runner opens the scratch
comp "Nimbus Smoke"); the solid is removed again, also when a check fails. aeResolveScratch refuses to remove any other
layer. Each check is fn(call) with call(fn_name, args=None, timeout=30) -> result; a returned string is a PASS detail,
("skip", reason) a SKIP, raising a FAIL. Imports nothing from tools/ or the app.
"""
APP = "ae"

TG = "ADBE Transform Group"
FIVE = [[TG, "ADBE Position"], [TG, "ADBE Scale"], [TG, "ADBE Rotate Z"], [TG, "ADBE Opacity"], [TG, "ADBE Anchor Point"]]
NEEDS = ["open_project"]


class _Scratch:
    """with _Scratch(call) as layer_index: ...  Always removes the solid."""

    def __init__(self, call, separate=False):
        self.call, self.separate, self.index = call, separate, None

    def __enter__(self):
        r = self.call("aeResolveScratch", {"action": "make", "separate": self.separate})
        self.index = r["index"]
        return self.index

    def __exit__(self, *exc):
        if self.index is not None:
            try:
                self.call("aeResolveScratch", {"action": "remove", "layerIndex": self.index})
            except Exception:  # noqa: BLE001  the original failure matters more than cleanup noise
                pass
        return False


def check_caps(call):
    r = call("aeResolveCaps")
    caps = r.get("caps", {})
    if r.get("layers", 0) == 0:
        return ("skip", "the comp has no layers to probe; add one or run the other checks first")
    missing = [k for k, v in sorted(caps.items()) if not v]
    if missing:
        raise AssertionError("this After Effects lacks: " + ", ".join(missing))
    return "all present: " + ", ".join(sorted(caps))


def check_five_transform_paths(call):
    with _Scratch(call) as i:
        r = call("aeResolveCheck", {"layerIndex": i, "pathJson": FIVE})
        bad = [x["path"][-1] + ": " + x.get("reason", "?") for x in r["results"] if not x["exists"]]
        if bad:
            raise AssertionError("missing: " + "; ".join(bad))
        notexpr = [x["matchName"] for x in r["results"] if not x["canSetExpression"]]
        if notexpr:
            raise AssertionError("canSetExpression false for " + ", ".join(notexpr))
        keyed = [x["matchName"] for x in r["results"] if x["numKeys"]]
        if keyed:
            raise AssertionError("fresh solid already has keys on " + ", ".join(keyed))
        types = {x["matchName"].replace("ADBE ", ""): x["propertyValueType"] for x in r["results"]}
        return "5/5 exist, value types " + ", ".join(f"{k}={v}" for k, v in types.items())


def check_index_guards(call):
    for bad, what in ((0, "0"), (99999, "99999")):
        try:
            call("aeResolveCheck", {"layerIndex": bad, "pathJson": FIVE[0]})
        except Exception as e:  # noqa: BLE001
            if "does not exist" not in str(e):
                raise AssertionError(f"layer {what}: unexpected error {e}")
        else:
            raise AssertionError(f"layer {what} was accepted: comp.layer() is 1-based")
    return "layer 0 and an out-of-range layer are refused"


def check_separated_dimensions(call):
    with _Scratch(call) as i:
        before = call("aeResolveCheck", {"layerIndex": i, "pathJson": [[TG, "ADBE Position_0"]]})
        # VERIFY ON LAPTOP: whether AE exposes hidden Position_0 before separation is undocumented, so report it, do not fail
        exposed = before["results"][0]["exists"]
    with _Scratch(call, separate=True) as i:
        r = call("aeResolveCheck", {"layerIndex": i, "pathJson": [[TG, "ADBE Position_0"], [TG, "ADBE Position_1"], [TG, "ADBE Position"]]})
        bad = [x["path"][-1] for x in r["results"] if not x["exists"]]
        if bad:
            raise AssertionError("after separating, missing " + ", ".join(bad))
        if not r["results"][0]["dimensionsSeparated"]:
            raise AssertionError("dimensionsSeparated reads false after separating")
        return "X/Y exist after dimensionsSeparated = true (before it: " + ("also present, hidden" if exposed else "absent") + ")"


def check_alias_survives_rename(call):
    with _Scratch(call) as i:
        m = call("aeAliasMark", {"layerIndex": i, "alias": "nimbus smoke logo"})
        if not m.get("verified"):
            raise AssertionError("the alias was not read back from layer.comment")
        r = call("aeResolveScratch", {"action": "rename", "layerIndex": i, "newName": "Nimbus Resolve Scratch renamed"})
        f = call("aeAliasFind", {"alias": "nimbus smoke logo"})
        if not f or f["index"] != i or f["name"] != r["name"]:
            raise AssertionError(f"alias lost after rename: {f!r}")
        call("aeAliasMark", {"layerIndex": i, "alias": "nimbus smoke logo", "remove": True})
        if call("aeAliasFind", {"alias": "nimbus smoke logo"}) is not None:
            raise AssertionError("alias still found after removing it")
        return "alias in layer.comment survives a rename and can be removed"


def check_select_layer(call):
    with _Scratch(call) as i:
        r = call("aeResolveSelect", {"indices": [i]})
        if not r.get("verified") or r.get("selected") != [i]:
            raise AssertionError(f"selection did not take: {r!r}")
        s = call("aeSnapshot", {"optionsJson": "{}"}, timeout=20)
        picked = [l["index"] for l in s.get("layers", []) if l.get("selected")]
        if picked != [i]:
            raise AssertionError(f"snapshot says {picked}, expected [{i}]: 1-based vs 0-based mixup?")
        return f"layer {i} selected, snapshot agrees (1-based)"


CHECKS = [
    ("resolver: capability probe", check_caps, {"mutates": False, "needs": ["open_project"]}),
    ("resolver: five transform paths on a scratch solid", check_five_transform_paths, {"mutates": True, "needs": NEEDS}),
    ("resolver: layer index guards (1-based)", check_index_guards, {"mutates": False, "needs": NEEDS}),
    ("resolver: separated dimensions X/Y paths", check_separated_dimensions, {"mutates": True, "needs": NEEDS}),
    ("resolver: alias survives a rename (layer comment)", check_alias_survives_rename, {"mutates": True, "needs": NEEDS}),
    ("resolver: select a layer, snapshot agrees", check_select_layer, {"mutates": True, "needs": NEEDS}),
]
