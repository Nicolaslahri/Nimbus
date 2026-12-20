"""After Effects setup: install the panel, check that everything Nimbus needs is switched on, say what to fix.

  "connect to after effects" / "check after effects setup" / "after effects status"; tool ae_setup for the AI.

The answer is a plain checklist (one line each): installed, panel installed, panel open, scripting-write preference
(with the exact menu path), version, expression engine, aerender, output templates.
"""
from __future__ import annotations

import aftereffects

from .core import SkillError, command, tool

PREF_PATH = ("Edit > Settings > Scripting & Expressions > Allow Scripts to Write Files and Access Network "
             "(older versions: Edit > Preferences; on a Mac: After Effects > Settings)")


def _line(ok, text: str) -> str:
    return ("OK: " if ok is True else "TODO: " if ok is False else "?: ") + text


def _probe(ctx) -> dict | None:
    try:
        r = ctx.ae("aeSetupProbe", {}, timeout=20)
    except SkillError:
        return None
    return r if isinstance(r, dict) else None


def checklist(ctx, st: dict | None = None, probe: dict | None = None) -> list[str]:
    """The setup lines. st is aftereffects.state(); probe is the host's aeSetupProbe result (fetched when connected)."""
    st = aftereffects.state() if st is None else st
    remote = aftereffects.is_remote()
    rows: list[str] = []
    if not st.get("ae"):
        if remote:
            return [_line(False, st.get("ae_note") or f"After Effects panel at {aftereffects.address()} did not answer")]
        return [_line(False, "Adobe After Effects is not installed on this PC (Windows or macOS only)")]
    where = f" on {aftereffects.HOST}" if remote else ""
    rows.append(_line(True, "After Effects is installed" + where + ("" if remote else f" ({aftereffects.app_path()})")))
    rows.append(_line(bool(st.get("ae_panel")), "the Nimbus panel is installed" if st.get("ae_panel") else
                      "the Nimbus panel is not installed: say 'connect to after effects', then restart After Effects"))
    connected = bool(st.get("ae_connected"))
    if connected:
        rows.append(_line(True, "the panel is open and answering"))
    elif st.get("ae_panel"):
        rows.append(_line(False, ("After Effects is running but the panel did not answer: restart After Effects once, or open "
                                  "Window > Extensions > Nimbus for After Effects") if st.get("ae_running") else
                         "After Effects is not running: open it"))
    if connected and probe is None:
        probe = _probe(ctx)
    if not probe:
        if connected:
            rows.append(_line(None, "could not read the setup details from After Effects"))
        return rows
    if probe.get("scriptingFileNetworkKnown", True):
        on = bool(probe.get("scriptingFileNetwork"))
        rows.append(_line(on, "scripts may write files" if on else "scripts may not write files yet: turn on " + PREF_PATH +
                          ". Needed for project copies and exports"))
    else:
        rows.append(_line(None, "could not read the scripting-write preference: check " + PREF_PATH))
    rows.append(_line(True, f"version {probe.get('version')}" + (f", {str(probe.get('build')).strip()}" if str(probe.get("build") or "").strip() else "")))
    engine = str(probe.get("expressionEngine") or "")
    rows.append(_line(bool(engine), f"expression engine: {engine}" if engine else "expression engine unknown (open a project)"))
    ar = str(probe.get("aerender") or "")
    if not ar and not aftereffects.is_remote():
        ar = aftereffects.aerender_path()
    rows.append(_line(bool(ar), f"aerender found ({ar})" if ar else "aerender not found next to After Effects (background renders need it)"))
    t = probe.get("templates") or {}
    missing = list(t.get("missing") or [])
    if t:
        rows.append(_line(not missing, "the Nimbus output templates are installed" if not missing else
                          "output templates missing: " + ", ".join(missing) + " (Edit > Templates > Output Module)"))
    return rows


def connect(ctx) -> str:
    result = aftereffects.install()
    if result == "installed":
        return ("Installed the Nimbus panel in After Effects. Restart After Effects once, then open Window > Extensions > "
                "Nimbus for After Effects if it did not open by itself.")
    if result != "current":
        return result
    if aftereffects.ping():
        return "Connected: the panel is answering."
    return "The panel is installed. " + "\n".join(checklist(ctx))


@command("ae_connect", r"connect to after effects", r"connect after effects", r"set ?up after effects",
         examples=["connect to after effects"])
def connect_command(ctx):
    return connect(ctx)


@command("ae_setup_check", r"check after effects setup", r"check my after effects setup", r"after effects setup check",
         r"after effects status", r"is after effects connected", r"is after effects set up", examples=["check after effects setup",
                                                                                                    "after effects status"])
def check_command(ctx):
    return "\n".join(checklist(ctx))


@tool("ae_setup", "Install the After Effects panel or check the setup (installed, panel, scripting-write preference, "
      "version, expression engine, aerender, output templates).", {"action": "check | connect"},
      keywords=["setup", "connect", "install", "panel", "status", "preferences", "aerender", "templates"])
def setup_tool(ctx, action: str = "check"):
    if str(action).lower() in ("connect", "install"):
        return connect(ctx)
    return "\n".join(checklist(ctx))
