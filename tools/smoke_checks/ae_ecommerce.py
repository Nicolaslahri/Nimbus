"""Real-app smoke for the product-video template loop (ae/ecommerce.py, host/nimbus/ecommerce.jsx). Run on the machine with After
Effects open and the Nimbus panel loaded. Mutating checks build a scratch template "Nimbus Smoke Template" (a {image} solid, a box-text
{title}, {price}, {compare}, {cta} and a nested precomp "Nimbus Smoke Badge" holding {discount}), build products from it, and remove
every comp they made (the product comps are named "Nimbus Smoke Template - smoke-N").
UNVERIFIED until run (the probe lists each): TextDocument read-modify-write keeping the font, TextDocument.boxTextSize,
sourceRectAtTime for shrink-to-fit, CompItem.duplicate() returning the copy, Item.comment, layer.replaceSource on a footage placeholder
and on a precomp layer, the Essential Properties group (ADBE Layer Overrides), CompItem.renderer values (Cinema 4D), app.fonts /
Project.usedFonts for missing fonts, expressionError after a read, importFile of png/jpg, and how long one aeEcomBuild takes."""
import os
import struct
import time
import zlib

APP = "ae"
HANDLE = "smoke-1"


def _png(path, w=96, h=64):
    """A small valid RGB PNG, stdlib only."""
    raw = b"".join(b"\x00" + b"".join(bytes((x * 255 // w, y * 255 // h, 128)) for x in range(w)) for y in range(h))
    def chunk(kind, data):
        c = struct.pack(">I", len(data)) + kind + data
        return c + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _image():
    return _png(os.path.join(os.path.expanduser("~"), ".nimbus", "smoke", "ecom_smoke.png"))


def _row(handle=HANDLE, image=None, compare="Rs 1,999"):
    return {"handle": handle, "n": 1, "text": {"title": "Blue Cotton Shirt With A Very Long Name That Needs To Shrink", "price": "Rs 1,299",
            "compare": compare, "discount": "35% OFF" if compare else None, "cta": None}, "media": {"image": image or _image(), "video": None}}


def _opts(**kw):
    return dict({"template": "Nimbus Smoke Template", "folder": "Products", "shrink": True, "open": False}, **kw)


def _scratch(fn):
    def run(call):
        try:
            return fn(call)
        finally:
            try:
                ids = call("aeEcomList", {"optionsJson": {"folder": "Products"}}, 30)["comps"]
                mine = [c["id"] for c in ids if c["handle"].startswith("smoke-")]
                if mine:
                    call("aeEcomDelete", {"optionsJson": {"folder": "Products", "ids": mine}}, 30)
                call("aeEcomSmokeClean", {}, 30)
            except Exception:  # noqa: BLE001
                pass
    run.__name__ = fn.__name__
    return run


def probe(call):
    r = call("aeEcomProbe", {"optionsJson": {"image": _image()}}, 60)
    bad = {k: v.get("error") for k, v in r.items() if not v.get("ok")}
    false = [k for k, v in r.items() if v.get("ok") and v.get("value") is False]
    assert not bad and not false, f"unverified calls failed: errors {bad}, returned false {false}"
    return "all verified: " + ", ".join(sorted(r)) + f"; renderer {r['renderer']['value']}"


@_scratch
def slots_listing(call):
    call("aeEcomSmokeTemplate", {}, 60)
    r = call("aeEcomSlots", {"optionsJson": {"template": "Nimbus Smoke Template", "check": True}}, 30)
    got = sorted({s["slot"] for s in r["slots"]})
    assert got == ["compare", "cta", "discount", "image", "price", "title"], got
    assert any(s["slot"] == "discount" and s["comp"] == "Nimbus Smoke Badge" for s in r["slots"]), "the slot inside the nested precomp was not found"
    assert r["renderer"] == "ok", r["renderer"]
    return f"{len(r['slots'])} slots incl. nested: {got}"


@_scratch
def one_row_build(call):
    call("aeEcomSmokeTemplate", {}, 60)
    snap = call("aeEcomSnapshot", {"label": "smoke"}, 90)
    t = time.perf_counter()
    r = call("aeEcomBuild", {"rowJson": _row(), "optionsJson": _opts()}, 60)
    ms = (time.perf_counter() - t) * 1000
    assert not r.get("failed"), r.get("problems")
    assert r["comp"]["name"] == "Nimbus Smoke Template - smoke-1", r["comp"]
    assert r["nested"] == 1 and len(r["created"]) == 2, "the nested precomp must be duplicated, not shared: " + str(r["created"])
    assert r["verified"], "read-back differs: " + str(r.get("unverified"))
    filled = {f["slot"] for f in r["filled"]}
    assert {"title", "price", "image", "compare", "discount"} <= filled, filled
    assert [h["slot"] for h in r["hidden"]] == [], r["hidden"]
    img = [f for f in r["filled"] if f["slot"] == "image"][0]
    assert img["fit"] == "cover" and img["verified"], img
    return f"{ms:.0f} ms, shrunk {len(r['shrunk'])}, warnings {r['warnings']}, project copy {os.path.basename(snap['path'])}"


@_scratch
def hides_compare_and_discount(call):
    call("aeEcomSmokeTemplate", {}, 60)
    r = call("aeEcomBuild", {"rowJson": _row(compare=None), "optionsJson": _opts()}, 60)
    assert not r.get("failed"), r.get("problems")
    slots = sorted(h["slot"] for h in r["hidden"])
    assert slots == ["compare", "discount"], slots
    return "compare and discount layers hidden when the row has none"


@_scratch
def two_products_do_not_share_text(call):
    call("aeEcomSmokeTemplate", {}, 60)
    a = call("aeEcomBuild", {"rowJson": _row("smoke-1"), "optionsJson": _opts()}, 60)
    b = call("aeEcomBuild", {"rowJson": dict(_row("smoke-2"), text=dict(_row()["text"], discount="10% OFF")), "optionsJson": _opts()}, 60)
    names = [c["name"] for c in a["created"] + b["created"]]
    assert len(set(names)) == 4, names
    return "two products: " + ", ".join(names)


@_scratch
def expression_error_fails_fast(call):
    call("aeEcomSmokeTemplate", {"expr": True}, 60)
    r = call("aeEcomBuild", {"rowJson": _row(), "optionsJson": _opts()}, 60)
    assert r.get("failed") and any("expression error" in p for p in r["problems"]), r
    left = [c for c in call("aeEcomList", {"optionsJson": {"folder": "Products"}}, 30)["comps"] if c["handle"].startswith("smoke-")]
    assert not left, "the failed product's comps must be removed again"
    return r["problems"][0]


@_scratch
def missing_font_fails_fast(call):
    call("aeEcomSmokeTemplate", {"badFont": True}, 60)
    r = call("aeEcomBuild", {"rowJson": _row(), "optionsJson": _opts()}, 60)
    assert r.get("failed") and any("font" in p for p in r["problems"]), \
        "a font that is not installed was NOT detected (app.fonts.missingOrSubstitutedFonts / Project.usedFonts / doc.font): " + str(r.get("problems") or r.get("warnings"))
    return r["problems"][0]


@_scratch
def delete_only_ours(call):
    call("aeEcomSmokeTemplate", {}, 60)
    call("aeEcomBuild", {"rowJson": _row(), "optionsJson": _opts()}, 60)
    mine = [c for c in call("aeEcomList", {"optionsJson": {"folder": "Products"}}, 30)["comps"] if c["handle"].startswith("smoke-")]
    assert len(mine) == 2, mine
    d = call("aeEcomDelete", {"optionsJson": {"folder": "Products", "ids": [c["id"] for c in mine]}}, 30)
    assert d["removed"] == 2, d
    tpl = call("aeEcomSlots", {"optionsJson": {"template": "Nimbus Smoke Template"}}, 30)
    assert tpl["slots"], "the template itself must stay"
    return "removed 2 comps (product + its nested copy), template kept"


@_scratch
def build_latency(call):
    call("aeEcomSmokeTemplate", {}, 60)
    ts = []
    for i in range(3):
        t = time.perf_counter()
        r = call("aeEcomBuild", {"rowJson": _row(f"smoke-{i + 1}"), "optionsJson": _opts()}, 60)
        ts.append((time.perf_counter() - t) * 1000)
        assert not r.get("failed"), r.get("problems")
    ts.sort()
    assert ts[1] < 8000, f"one aeEcomBuild takes {ts[1]:.0f} ms (median); 100 products would take {ts[1] * 100 / 60000:.1f} min"
    return f"aeEcomBuild median {ts[1]:.0f} ms, max {ts[-1]:.0f} ms"


CHECKS = [
    ("ecommerce: unverified-call capability probe", probe, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: template slots incl. nested precomp", slots_listing, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: one-row build on a scratch template", one_row_build, {"mutates": True, "needs": ["open_project", "saved_project", "scripting_write"]}),
    ("ecommerce: compare/discount hidden when empty", hides_compare_and_discount, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: products do not share nested text", two_products_do_not_share_text, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: expression error stops the build", expression_error_fails_fast, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: missing font stops the build", missing_font_fails_fast, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: delete removes only Nimbus comps", delete_only_ours, {"mutates": True, "needs": ["open_project"]}),
    ("ecommerce: build latency", build_latency, {"mutates": True, "needs": ["open_project"]}),
]
