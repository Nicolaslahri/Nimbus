"""A tiny stand-in for aerender used by tests/test_ae_render.py. Prints the documented PROGRESS lines and writes the output.

FAKE_AERENDER = ok (default) | error | slow | nofile | exit1 | notime     FAKE_AERENDER_LOG = file to append argv (json) to
FAKE_FRAMES (default 5), FAKE_FPS (default 25). `-help` prints help.txt (comment lines dropped)."""
import json
import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
log = os.environ.get("FAKE_AERENDER_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\n")


def say(s):
    print(s, flush=True)


if "-help" in argv:
    with open(os.path.join(here, os.environ.get("FAKE_HELP", "help.txt")), encoding="utf-8") as f:
        sys.stdout.write("".join(l for l in f if not l.startswith("#")))
    sys.exit(0)

mode = os.environ.get("FAKE_AERENDER", "ok")
opt = {}
for i, a in enumerate(argv):
    if a.startswith("-") and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
        opt[a] = argv[i + 1]
out = opt.get("-output", "")
fps = int(os.environ.get("FAKE_FPS", "25"))
s = int(opt.get("-s", "0"))
n = int(os.environ.get("FAKE_FRAMES", "5"))
e = int(opt["-e"]) if "-e" in opt else s + n - 1
frames = e - s + 1
say("PROGRESS:  Launching After Effects...")
if mode == "error":
    say("aerender ERROR: No comp was found with the given name.")
    sys.exit(1)
if mode == "slow":
    frames = 400
say(f"PROGRESS:  Rendering Composition {opt.get('-comp', '')}...")
for k in range(frames):
    f = s + k
    say(f"PROGRESS:  {f // fps // 3600}:{f // fps // 60 % 60:02d}:{f // fps % 60:02d}:{f % fps:02d} ({f + 1}): 0 Seconds")
    if mode == "slow":
        time.sleep(0.05)
if mode != "nofile":
    if "[#####]" in out:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        for k in range(frames):
            with open(out.replace("[#####]", f"{s + k:05d}"), "wb") as fh:
                fh.write(b"x" * 1000)
    else:
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "wb") as fh:
            fh.write(b"x" * 5000)
if mode != "notime":
    say("PROGRESS:  Total Time Elapsed: 2 Seconds")
    say(f"PROGRESS:  Output To: {out}")
sys.exit(1 if mode == "exit1" else 0)
