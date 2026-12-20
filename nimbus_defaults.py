"""The defaults every Nimbus install ships with, in one place.

The owner's decisions (2026-12): a switch the user flips is consent, so nothing asks twice and nothing stops by itself.
Code reads these constants (camera.consent, camera.vision, camera.router, the installers); nothing else restates them.
Change a default here and bump VERSION: an install that has an older number runs the migration once at its next daemon
start (camera.consent.migrate_defaults), which brings already-enabled features in line without touching anything the
user switched off by hand.

  CAMERA_CLOUD_VISION       a camera feature that sends frames to a model starts with cloud frames ON the moment it is
                            enabled: no separate notice or acknowledgement. The passive indicator stays (the camera dot
                            turns amber while a frame is out, and a status line names the model and where it runs).
                            With no cloud model set up the feature uses the local model and says so. The user can still
                            turn cloud off per feature in Settings, Camera; that choice is remembered and wins.
  CAMERA_CLOUD_VIA_BRAIN    the cloud model is the brain Nimbus already uses for screen questions (config "model").
  CAMERA_STAY_ON            a camera feature the user turned on is on again after a restart (camera.wanted).
  CAMERA_AUTO_STOP          camera features never stop by themselves (no session time limit, no idle timeout).
  WALLET_AUTO_UNLOCK        "Unlock automatically on this computer" is ON: after the first manual unlock the wallet key is kept in the
                            OS keyring (never a plain file) and the wallet unlocks itself at start. If the keyring is not
                            usable it falls back to the master password and says how to fix it once. Settings, Wallet has
                            the switch; turning it off deletes the stored key. Paying always still asks (confirmation card).
  CONFIRM_FLIPPED_SWITCHES  no extra "are you sure" after the user flips a switch.
  ASK_BEFORE                the only things that still ask: see below.

The installers (install.sh on Linux, windows/install.ps1 on Windows) run `python nimbus_defaults.py install <config dir>`,
which writes defaults.json there, a readable record of what this install started with. First run on a fresh install then
needs no step: the code defaults above already apply.
"""
import json
import os
import sys
import time

VERSION = 1

CAMERA_CLOUD_VISION = True
CAMERA_CLOUD_VIA_BRAIN = True
CAMERA_STAY_ON = True
CAMERA_AUTO_STOP = False
CONFIRM_FLIPPED_SWITCHES = False
WALLET_AUTO_UNLOCK = True
ASK_BEFORE = ("deleting things", "payments", "messages to people you did not name", "public posts",
              "system-destructive commands")

# Who is recorded as having set cloud frames on when the user did not (shown in camera_consent.json as cloud_ack.by).
DEFAULT_ACK_BY = "default"


def as_dict() -> dict:
    return {"version": VERSION, "camera_cloud_vision": CAMERA_CLOUD_VISION, "camera_cloud_via_brain": CAMERA_CLOUD_VIA_BRAIN,
            "camera_stay_on": CAMERA_STAY_ON, "camera_auto_stop": CAMERA_AUTO_STOP, "wallet_auto_unlock": WALLET_AUTO_UNLOCK,
            "confirm_flipped_switches": CONFIRM_FLIPPED_SWITCHES, "ask_before": list(ASK_BEFORE)}


def install(conf_dir: str) -> str:
    """Write defaults.json into the install's config folder (atomically). Returns the path. Safe to run again."""
    os.makedirs(conf_dir, exist_ok=True)
    path = os.path.join(conf_dir, "defaults.json")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({**as_dict(), "installed_at": int(time.time())}, f, indent=1)
    os.replace(tmp, path)
    return path


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "install":
        print(install(sys.argv[2]))
    else:
        print(json.dumps(as_dict(), indent=1))
