"""Real-app smoke checks for the e-commerce batch (editing/ecommerce.py, host/nimbus/ecommerce.jsx). Run on the Windows laptop
through tools/editing_smoke.py.

The runner's scratch sequence "Nimbus Smoke" has no MOGRT or placeholder clips, so by itself these only prove the plumbing (clone, rename,
unique name, the probe). To exercise the real slots build a small template once in the project:
  - a sequence called "Product Template" (or any name, then set NIMBUS_SMOKE_TEMPLATE=<name>)
  - one MOGRT whose text fields are named {title} {price} {compare} {discount} {cta} in the Essential Graphics panel
  - a clip named {image} (any still) on a video track
and the checks below fill it with a made-up product and report filled/verified per slot.
UNVERIFIED until run: MOGRT text set by field name (non-AE-authored templates), TrackItem.projectItem assignment, remove + overwriteClip
placement, project item pixel size from XMP metadata, Motion "Scale" write, Media Encoder queue then one startBatch.
Env: NIMBUS_SMOKE_TEMPLATE (template sequence name), NIMBUS_SMOKE_PRESET (path of an .epr to queue one real AME export).
The build check leaves the cloned sequence "<template> - smoke-1" in the project (delete it by hand; Nimbus deletes nothing).
"""
import json
import os
import struct
import tempfile
import zlib

APP = "premiere"


def _template():
    return os.environ.get("NIMBUS_SMOKE_TEMPLATE") or "@active"


def _png(path, w=64, h=64):
    """A valid solid-colour PNG (no Pillow needed)."""
    raw = b"".join(b"\x00" + b"\xd0\x30\x30" * w for _ in range(h))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def probe(call):
    """Every call the batch depends on and cannot confirm from Adobe's docs, asked of the live app. Changes nothing."""
    r = call("nimbusEcomProbe", {"templateName": "" if _template() == "@active" else _template()})
    assert r.get("seqClone"), "Sequence.clone() is missing: the batch cannot clone the template"
    assert r.get("trackOverwrite"), "Track.overwriteClip() is missing"
    keys = ("seqImportMGT", "getMGTComponent", "projectItemAssignable", "metadataXmp", "mediaSize", "motionScale", "importFiles",
            "encoder", "startBatch")
    return ", ".join(f"{k}={r.get(k)}" for k in keys) + f"; slots seen: {r.get('textFields')}" + (f"; notes: {r['notes']}" if r.get("notes") else "")


def slot_listing(call):
    r = call("nimbusEcomSlots", {"template": _template()})
    slots = r["slots"]
    line = f"{r['name']} {r['width']}x{r['height']} @ {r['fps']}: " + (", ".join(f"{{{s['field']}}}({s['kind']}) V{s['track'] + 1}" for s in slots) or "no slots")
    if _template() == "@active" and not slots:
        return line + " (scratch has none: listing itself works; set NIMBUS_SMOKE_TEMPLATE for a real template)"
    assert slots, "the template has no slots named {title} {price} {compare} {discount} {cta} {image} {video}"
    return line


def one_row_build(call):
    tpl = _template()
    info = call("nimbusEcomSlots", {"template": tpl})
    img = _png(os.path.join(tempfile.gettempdir(), "nimbus-smoke-product.png"))
    row = {"handle": "smoke-1", "texts": {"title": "Smoke Test Shoe", "price": "₹499", "compare": "₹999", "discount": "50% OFF", "cta": "Shop Now"},
           "media": {"image": img}, "mediaSize": {"image": [64, 64]}}
    opts = {"template": info["name"], "templateId": info["sequenceId"], "fit": "fit", "bin": "Nimbus Products",
            "swapOrder": ["projectitem", "remove_overwrite"], "textOrder": ["json", "plain"]}
    r = call("nimbusEcomBuild", {"rowJson": json.dumps(row), "optionsJson": json.dumps(opts)}, timeout=120)
    assert r["name"].startswith(info["name"] + " - smoke-1"), "clone is named " + r["name"]
    slots = r["slots"]
    if not slots:
        return f"cloned and renamed to '{r['name']}' (the template has no slots, so nothing to fill)"
    bad = [s for s in slots if not s.get("ok")]
    unver = [s for s in slots if s.get("ok") and not s.get("verified")]
    line = "; ".join(f"{{{s['field']}}} {'OK' if s.get('ok') else 'NO'} via {s.get('method') or '-'}{' (' + s['note'] + ')' if s.get('note') else ''}" for s in slots)
    assert not bad, "unfilled: " + line
    assert not unver, "set but not read back: " + line
    return f"'{r['name']}': {line}"


def queue_one_export(call):
    preset = os.environ.get("NIMBUS_SMOKE_PRESET")
    if not preset:
        return ("skip", "set NIMBUS_SMOKE_PRESET to an .epr path to queue one real Media Encoder job (it starts rendering)")
    info = call("nimbusEcomSlots", {"template": _template()})
    out = os.path.join(tempfile.gettempdir(), "nimbus-smoke-ecom.mp4")
    r = call("nimbusEcomExport", {"jobsJson": json.dumps([{"sequenceId": info["sequenceId"], "outputPath": out}]),
                                  "presetPath": preset, "removeOnDone": True}, timeout=60)
    assert r["queued"] and not r["failed"], json.dumps(r)
    assert r["started"], "queued but startBatch did not report success"
    return f"queued job {r['queued'][0]['jobID']} -> {out}, queue started once"


CHECKS = [
    ("ecommerce probe", probe, {"mutates": False, "needs": ["open_sequence"]}),
    ("ecommerce template slots", slot_listing, {"mutates": False, "needs": ["open_sequence"]}),
    ("ecommerce one-row build", one_row_build, {"mutates": True, "needs": ["open_sequence"]}),
    ("ecommerce AME queue + one startBatch", queue_one_export, {"mutates": True, "needs": ["open_sequence"]}),
]
