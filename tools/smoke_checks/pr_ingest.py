"""Live checks for editing/ingest.py (Premiere). Run through tools/editing_smoke.py on the machine with Premiere open.

Everything happens in a scratch bin "Nimbus Smoke ingest" and a temp folder; the bin is removed at the end and no media
file outside the temp folder is touched. UNVERIFIED calls this exercises on the real app: importFiles(paths, true, bin,
false), createBin return value, ProjectItem.name write, setColorLabel, attachProxy/hasProxy/canProxy, changeMediaPath
return code and read back, isOffline, getOutPoint, deleteBin."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

APP = "premiere"
BIN = "Nimbus Smoke ingest"
_S = {}


def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found")
    return exe


def _make_clips(root):
    os.makedirs(root, exist_ok=True)
    paths = []
    for i in range(5):
        p = os.path.join(root, f"C{i + 1:04d}.mp4")
        subprocess.run([_ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x{i * 40:02x}4080:s=320x180:r=25:d=1",
                        "-f", "lavfi", "-i", "sine=f=440:d=1", "-shortest", "-pix_fmt", "yuv420p", "-movflags", "use_metadata_tags",
                        "-metadata", "make=Nimbus", "-metadata", "model=SmokeCam", "-metadata", "creation_time=2026-12-01T10:00:00Z", p],
                       check=True, timeout=60, creationflags=0x08000000 if os.name == "nt" else 0)
        paths.append(p)
    return paths


def _plan(root):
    from editing import ingest
    tpl = ingest.get_template(None, {})[0]
    tpl["footage"] = BIN + "/Footage/{camera}"
    for k in ("audio", "music", "graphics", "stills", "sequences", "exports"):
        tpl[k] = BIN + "/" + tpl[k]
    scan = ingest.scan_folder(root)
    return ingest.host_plan(ingest.build_plan(scan, tpl, rename="{camera}_{date}_{n}", proxies=False, root=root)), scan


def check_caps(call):
    r = call("nimbusIngestCaps")
    need = ["importFiles", "createBin"]
    missing = [k for k in need if not r.get(k)]
    if missing:
        raise AssertionError("Premiere lacks " + ", ".join(missing))
    odd = [k for k, v in r.items() if v is False]
    return "caps: " + json.dumps(r) + (" (missing: " + ", ".join(odd) + ")" if odd else "")


def check_ingest_five(call):
    root = tempfile.mkdtemp(prefix="nimbus-smoke-ingest-")
    _S["root"] = root
    _make_clips(os.path.join(root, "A"))
    plan, scan = _plan(os.path.join(root, "A"))
    _S["plan"], _S["scan"] = plan, scan
    t = time.time()
    r = call("nimbusIngestApply", {"planJson": json.dumps(plan)}, 120)
    ms = (time.time() - t) * 1000
    assert r["imported"] == 5, f"imported {r['imported']} of 5: {r}"
    assert r["errors"] == [], r["errors"]
    sizes = {k: v for k, v in r["counts"].items() if v}
    assert sum(sizes.values()) == 5, f"read back counts {r['counts']}"
    assert r["renamed"] == 5, f"renamed {r['renamed']}"
    return f"5 clips ingested in {ms:.0f} ms ({r['binsCreated']} bins, {r['renamed']} renamed, {r['labeled']} labelled, undoSteps {r['undoSteps']})"


def check_rerun_imports_nothing(call):
    if "plan" not in _S:
        return ("skip", "ingest check did not run")
    t = time.time()
    r = call("nimbusIngestApply", {"planJson": json.dumps(_S["plan"])}, 60)
    ms = (time.time() - t) * 1000
    assert r["imported"] == 0 and r["skippedExisting"] == 5, r
    assert r["binsCreated"] == 0, r
    return f"second run imported 0, skipped 5, {ms:.0f} ms"


def check_scan(call):
    if "plan" not in _S:
        return ("skip", "ingest check did not run")
    t = time.time()
    r = call("nimbusIngestScan", {"optionsJson": "{}"}, 60)
    ms = (time.time() - t) * 1000
    ours = [i for i in r["items"] if i["bin"].startswith(BIN)]
    assert len(ours) == 5, f"{len(ours)} items in the scratch bin"
    assert all(not i["offline"] for i in ours)
    assert any(i["duration"] for i in ours), "getOutPoint/getInPoint gave no duration (UNVERIFIED call)"
    return f"scan: {len(r['items'])} items, {len(ours)} ours, durations {sorted({round(i['duration'], 2) for i in ours})}, {ms:.0f} ms"


def check_relink_copy(call):
    """Copy one clip to a second folder, relink to it by prefix swap with the Python size+duration check, relink back."""
    if "plan" not in _S:
        return ("skip", "ingest check did not run")
    from editing import ingest
    root = _S["root"]
    src = os.path.join(root, "A")
    dst = os.path.join(root, "B")
    os.makedirs(dst, exist_ok=True)
    shutil.copy2(os.path.join(src, "C0001.mp4"), os.path.join(dst, "C0001.mp4"))
    items = call("nimbusIngestScan", {"optionsJson": "{}"}, 60)["items"]
    ours = [i for i in items if i["bin"].startswith(BIN) and os.path.basename(i["path"]) == "C0001.mp4"]
    assert ours, "C0001.mp4 not in the project"
    rows = ingest.plan_remap(ours, src, dst)
    assert rows, f"prefix swap found nothing for {ours[0]['path']}"
    st, detail = ingest.verify_candidate(rows[0], {})
    assert st == "ok", f"{st}: {detail}"
    t = time.time()
    r = call("nimbusIngestRemap", {"planJson": json.dumps({"items": [{"id": rows[0]["id"], "path": rows[0]["new"]}]})}, 60)
    ms = (time.time() - t) * 1000
    assert r["relinked"] == 1, r
    back = call("nimbusIngestRemap", {"planJson": json.dumps({"items": [{"id": rows[0]["id"], "path": rows[0]["old"]}]})}, 60)
    assert back["relinked"] == 1, back
    return f"relink out and back verified by read back ({detail}), {ms:.0f} ms; changeMediaPath result was {r['results'][0].get('verified')}"


def check_proxy_attach(call):
    """Attach a copy of a clip as its proxy (same duration), then see hasProxy() agree."""
    if "plan" not in _S:
        return ("skip", "ingest check did not run")
    items = call("nimbusIngestScan", {"optionsJson": "{}"}, 60)["items"]
    ours = [i for i in items if i["bin"].startswith(BIN) and os.path.basename(i["path"]) == "C0002.mp4"]
    assert ours, "C0002.mp4 not in the project"
    if not ours[0].get("canProxy"):
        return ("skip", "canProxy() is false or missing on this build")
    pdir = os.path.join(_S["root"], "Proxy")
    os.makedirs(pdir, exist_ok=True)
    pp = os.path.join(pdir, "C0002.mp4")
    shutil.copy2(ours[0]["path"], pp)
    t = time.time()
    r = call("nimbusIngestAttach", {"planJson": json.dumps({"items": [{"id": ours[0]["id"], "proxy": pp}]})}, 60)
    ms = (time.time() - t) * 1000
    assert r["attached"] == 1, r
    after = [i for i in call("nimbusIngestScan", {"optionsJson": "{}"}, 60)["items"] if i["id"] == ours[0]["id"]]
    assert after and after[0]["hasProxy"], "hasProxy() is still false after attachProxy"
    return f"proxy attached and confirmed by hasProxy(), {ms:.0f} ms (unverified count {r['unverified']})"


def check_cleanup(call):
    out = []
    try:
        r = call("nimbusIngestDropBin", {"name": BIN}, 60)
        out.append("scratch bin removed" if r.get("removed") else "scratch bin NOT removed (deleteBin UNVERIFIED): delete '" + BIN + "' by hand")
        assert r.get("removed"), out[-1]
    finally:
        if _S.get("root"):
            shutil.rmtree(_S.pop("root"), ignore_errors=True)
    return "; ".join(out) + "; temp folder removed"


CHECKS = [
    ("ingest caps", check_caps, {"mutates": False}),
    ("ingest 5 clips into a scratch bin", check_ingest_five, {"mutates": True}),
    ("ingest rerun imports nothing", check_rerun_imports_nothing, {"mutates": True}),
    ("ingest project scan", check_scan, {"mutates": False}),
    ("ingest relink by prefix swap and back", check_relink_copy, {"mutates": True}),
    ("ingest attach proxy", check_proxy_attach, {"mutates": True}),
    ("ingest scratch bin removed", check_cleanup, {"mutates": True}),
]
