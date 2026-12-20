"""The optional parts of Nimbus: Python packages (and one program) that some features import but that the installers
treat as options, so a machine can be missing them. This module knows what each option needs, says what is missing
without importing any of it (find_spec only, nothing is loaded or opened), and installs one option on request.

Options (the same names the installers show): Natural voice, Wake word, Offline translation, Screen text reading,
Extra integrations, and on Linux the desktop parts (accessibility bindings). Settings > System > "Install missing
parts" lists them and has one Install button per option; the daemon commands are in nimbus_onboarding/cmd_parts.py.

Where a package must live matters on Linux, because two Pythons are involved:
  "daemon"  the Python that runs nimbusd.py (the system python3 on Linux; the one venv on Windows)
  "voice"   the voice venv (<data>/venv) that runs voice/listen.py, the wake word and the talk-back worker.
On Windows both are the same venv. kokoro supports Python up to 3.12 only: on a Linux whose python3 is newer, its
venv (<data>/venv-tts, found by voice/talkback/engines.py) is made with uv or a python3.12 when the machine has one.

Installing runs only on an explicit command from the local Settings page, in a background thread, with pip into the
right environment. Nothing is installed by looking. pip output is never shown raw: a failure is reduced to its last
lines, and no secret ever passes through here (nothing here reads or writes credentials).

Keep the package lists in step with windows/requirements-*.txt (tests/test_optional_parts.py checks that).
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

WIN = sys.platform == "win32"
PIP_TIMEOUT_S = 2400
TORCH_CPU_INDEX = "https://download.pytorch.org/whl/cpu"
PYPI_INDEX = "https://pypi.org/simple"
WINGET_TESSERACT = "UB-Mannheim.TesseractOCR"
KOKORO_MAX_PY = (3, 12)          # kokoro and misaki declare python < 3.13


@dataclass(frozen=True)
class Item:
    """One thing an option needs. `pip` is the requirement given to pip, `module` the import name checked with find_spec."""
    pip: str
    module: str
    where: str = "daemon"        # daemon | voice  (see the module docstring)
    torch: bool = False          # pulls PyTorch: Linux without an NVIDIA card takes the CPU build (hundreds of MB, not GBs)
    nodeps_linux: bool = False   # its own dependencies include something with no wheel for new Pythons on Linux: install it alone
    py_max: tuple | None = None  # newest Python it supports (kokoro: 3.12): on a newer venv it goes to its own older one


@dataclass(frozen=True)
class Group:
    id: str
    title: str                   # the installers' option name
    detail: str                  # one plain sentence about what it gives the user
    items: tuple = ()
    program: str = ""            # a program the group also needs: "tesseract"
    linux_only: bool = False
    system_modules: tuple = ()   # (module, label) the system package manager must give: shown with a hint, no Install button
    manual: str = ""             # the package names to show for those


GROUPS = (
    Group("natural_voice", "Natural voice",
          "A natural talk-back voice (Kokoro and Pocket TTS on this PC, Edge voices online). Without it replies use the basic system voice.",
          (Item("kokoro>=0.9.4,<1", "kokoro", "voice", torch=True, py_max=KOKORO_MAX_PY),
           Item("torch>=2.5", "torch", "voice", torch=True, py_max=KOKORO_MAX_PY),
           Item("edge-tts>=7.0", "edge_tts", "daemon"),
           Item("pocket-tts>=4.0", "pocket_tts", "daemon", torch=True))),
    Group("wake_word", "Wake word",
          "Say the wake word instead of pressing a key. Without it only the key and the typed bar start Nimbus.",
          (Item("openwakeword>=0.6", "openwakeword", "voice", nodeps_linux=True),
           Item("onnxruntime>=1.17", "onnxruntime", "voice"),
           Item("scipy>=1.10", "scipy", "voice"),
           Item("scikit-learn>=1.3", "sklearn", "voice"),
           Item("tqdm>=4", "tqdm", "voice"),
           Item("requests>=2.31", "requests", "voice"))),
    Group("translate", "Offline translation",
          "Translate with no internet. The language pair is downloaded the first time you translate, not now.",
          (Item("argostranslate>=1.9", "argostranslate", "daemon", torch=True),)),
    Group("ocr", "Screen text reading",
          "Read text from the screen, photos and the camera. Needs the Tesseract program as well as its Python package.",
          (Item("pytesseract>=0.3.10", "pytesseract", "daemon"),), program="tesseract"),
    Group("extras", "Extra integrations",
          "YouTube Music search, your own Telegram account, and searching meeting notes by meaning.",
          (Item("ytmusicapi>=1.7", "ytmusicapi", "daemon"),
           Item("telethon>=1.36", "telethon", "daemon"),
           Item("fastembed>=0.3", "fastembed", "daemon"))),
    Group("desktop", "Desktop reading (Linux)",
          "Lets Nimbus read what is on screen by name (click by voice, error help). Install with your package manager.",
          (Item("dateparser>=1.2", "dateparser", "daemon"),), linux_only=True,
          system_modules=(("gi", "PyGObject"),),
          manual="python-gobject at-spi2-core (Arch), python3-gi gir1.2-atspi-2.0 (Debian, Ubuntu), python3-gobject at-spi2-core (Fedora)"),
)
BY_ID = {g.id: g for g in GROUPS}

_lock = threading.Lock()
_st: dict = {"installing": "", "errors": {}, "done_at": 0.0}     # installing: the group id running now ("" = none)
_notify = None


# ---------------------------------------------------------------- plumbing (replaced in tests)

def _run(cmd: list, timeout: int = PIP_TIMEOUT_S) -> tuple:
    """(returncode, output) of a command, no window, no stdin. Never raises for a missing program."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=flags, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    return r.returncode, ((r.stderr or "") + (r.stdout or "")).strip()


def set_notifier(fn) -> None:
    """fn() is called whenever the install state changes (the daemon re-sends parts_state)."""
    global _notify
    _notify = fn


def _poke() -> None:
    fn = _notify
    if fn is not None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass


def _have_nvidia() -> bool:
    return bool(shutil.which("nvidia-smi"))


def _in_venv(py: str | None = None) -> bool:
    if py and py != sys.executable:
        return True          # a venv's own python (made by the installer)
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix) or bool(os.environ.get("VIRTUAL_ENV"))


def _data_dir() -> str:
    if os.environ.get("NIMBUS_DATA"):
        return os.environ["NIMBUS_DATA"]
    if WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nimbus")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "nimbus")


def _venv_python_of(venv: str) -> str:
    p = os.path.join(venv, "Scripts", "python.exe") if WIN else os.path.join(venv, "bin", "python")
    return p if os.path.exists(p) else ""


def voice_python() -> str:
    """The Python of the voice venv. Windows: the one venv Nimbus runs in. Linux: the installer's venv (NIMBUS_VENV first)."""
    if WIN:
        return sys.executable
    for v in (os.environ.get("NIMBUS_VENV", ""), os.path.join(_data_dir(), "venv"), os.path.expanduser("~/AI/caller/.venv")):
        p = _venv_python_of(v) if v else ""
        if p:
            return p
    return ""


def _py_version(py: str) -> tuple:
    if py == sys.executable:
        return sys.version_info[:2]
    rc, out = _run([py, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"], 20)
    try:
        a, b = out.strip().split(".")[:2]
        return int(a), int(b)
    except ValueError:
        return (0, 0)


def tts_venv() -> str:
    return (os.environ.get("NIMBUS_VENV") or os.path.join(_data_dir(), "venv")) + "-tts"


def python_for(item: Item) -> str:
    """The interpreter an item belongs to ("" when there is none yet, e.g. no voice venv)."""
    if item.where == "daemon":
        return sys.executable
    py = voice_python()
    if item.py_max and py and _py_version(py) > item.py_max:
        return _venv_python_of(tts_venv())       # kokoro lives in its own venv when the main one is too new for it
    return py


_seen: dict = {}      # (python, module) -> (when, found): another interpreter is asked at most every few seconds


def has_module(py: str, mod: str) -> bool:
    """find_spec in that interpreter; nothing is imported there. False when there is no such interpreter."""
    if not py:
        return False
    if py == sys.executable:
        try:
            return importlib.util.find_spec(mod) is not None
        except (ImportError, ValueError):
            return False
    hit = _seen.get((py, mod))
    if hit and time.monotonic() - hit[0] < 4.0:
        return hit[1]
    rc, out = _run([py, "-c", "import importlib.util as u,sys;sys.exit(0 if u.find_spec(sys.argv[1]) else 1)", mod], 30)
    _seen[(py, mod)] = (time.monotonic(), rc == 0)
    return rc == 0


def find_tesseract() -> str:
    exe = shutil.which("tesseract")
    if exe:
        return exe
    if WIN:
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            p = os.path.join(base, "Tesseract-OCR", "tesseract.exe")
            if os.path.exists(p):
                return p
    return ""


def _applies(g: Group) -> bool:
    return not g.linux_only or sys.platform.startswith("linux")


# ---------------------------------------------------------------- looking

def missing_items(g: Group) -> list:
    """The Items of this group that are not importable where they belong."""
    return [it for it in g.items if not has_module(python_for(it), it.module)]


def group_state(g: Group) -> dict:
    miss = missing_items(g)
    names = [m.module.replace("_", "-") for m in miss]
    if g.program == "tesseract" and not find_tesseract():
        names.append("tesseract program")
    sysmiss = [label for mod, label in g.system_modules if not has_module(sys.executable, mod)]
    names += sysmiss
    with _lock:
        installing, err = _st["installing"] == g.id, _st["errors"].get(g.id, "")
    voice_missing = any(m.where == "voice" for m in miss) and not voice_python()
    state = "installing" if installing else ("failed" if err and names else ("ok" if not names else "missing"))
    hint = ""
    can = bool(miss or (g.program == "tesseract" and not find_tesseract() and WIN)) and not installing
    if voice_missing:
        hint = "The voice environment is not installed: run the Nimbus installer again with voice on."
        can = False
    elif sysmiss and g.manual:
        hint = "Also needs, from your package manager: " + g.manual
    if g.program == "tesseract" and not find_tesseract() and not WIN:
        hint = "Also needs the tesseract program: sudo pacman -S tesseract tesseract-data-eng (Arch), sudo apt install tesseract-ocr (Debian, Ubuntu), sudo dnf install tesseract (Fedora)."
    return {"id": g.id, "title": g.title, "detail": g.detail, "state": state, "missing": names,
            "can_install": can, "hint": hint, "error": err if state == "failed" else ""}


def status() -> dict:
    groups = [group_state(g) for g in GROUPS if _applies(g)]
    with _lock:
        installing = _st["installing"]
    return {"groups": groups, "missing_count": sum(1 for g in groups if g["missing"]), "installing": installing}


# ---------------------------------------------------------------- installing

def _pip_base(py: str) -> list:
    base = [py, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade-strategy", "only-if-needed"]
    if not _in_venv(py):
        base.append("--user")
    return base


def _tail(out: str) -> str:
    lines = [ln for ln in out.splitlines() if ln.strip()][-3:]
    return " ".join(lines)[:400] or "pip failed."


def _pip(py: str, args: list) -> str:
    """pip install into `py`. "" on success, else a short reason."""
    rc, out = _run(_pip_base(py) + args)
    if rc != 0 and "No module named pip" in out:
        _run([py, "-m", "ensurepip", "--upgrade"], 300)
        importlib.invalidate_caches()
        rc, out = _run(_pip_base(py) + args)
    if rc != 0 and "externally-managed" in out.lower():   # a distro Python (PEP 668): the user-site install is the safe fallback
        rc, out = _run(_pip_base(py) + ["--break-system-packages"] + args)
    return "" if rc == 0 else _tail(out)


def _torch_args(items: list) -> list:
    if WIN or not any(i.torch for i in items) or _have_nvidia():
        return []                                  # Windows wheels on PyPI are already CPU builds; an NVIDIA card keeps the default
    return ["--index-url", TORCH_CPU_INDEX, "--extra-index-url", PYPI_INDEX]


def _make_tts_venv() -> str:
    """A Python <= 3.12 venv for kokoro on a Linux whose python3 is newer. "" or a short reason."""
    target = tts_venv()
    if _venv_python_of(target):
        return ""
    uv = shutil.which("uv")
    if uv:
        rc, out = _run([uv, "venv", "--python", "3.12", "--seed", target], 900)
        if rc == 0:
            return ""
    for exe in ("python3.12", "python3.11", "python3.10"):
        path = shutil.which(exe)
        if path:
            rc, out = _run([path, "-m", "venv", target], 300)
            if rc == 0:
                return ""
    return "Kokoro needs Python 3.12 or older and this PC has only a newer one. Install uv (or python3.12), then try again."


def _install_group(g: Group) -> str:
    """Install what is missing from one group. "" on success or a short reason."""
    todo = missing_items(g)
    by_py: dict = {}
    for it in todo:
        if it.py_max and voice_python() and _py_version(voice_python()) > it.py_max and not _venv_python_of(tts_venv()):
            err = _make_tts_venv()
            if err:
                return err
        py = python_for(it)
        if not py:
            return "The voice environment is not installed: run the Nimbus installer again with voice on."
        by_py.setdefault(py, []).append(it)
    for py, items in by_py.items():
        lone = [i for i in items if i.nodeps_linux and not WIN]
        normal = [i for i in items if i not in lone]
        if normal:
            err = _pip(py, _torch_args(normal) + [i.pip for i in normal])
            if err:
                return f"{normal[0].module}: {err}"
        for i in lone:
            err = _pip(py, ["--no-deps", i.pip])
            if err:
                return f"{i.module}: {err}"
    importlib.invalidate_caches()
    if g.program == "tesseract" and not find_tesseract():
        return _install_tesseract()
    return ""


def _install_tesseract() -> str:
    """Windows: the Tesseract program from winget (silent, no admin prompt of ours). Elsewhere the package manager does it."""
    if not WIN:
        return "Install the tesseract program with your package manager (see the hint), then press Install again."
    winget = shutil.which("winget")
    if not winget:
        return "winget is not available. Download the Tesseract installer from https://github.com/UB-Mannheim/tesseract/wiki and run it."
    rc, out = _run([winget, "install", "-e", "--id", WINGET_TESSERACT, "--silent", "--accept-package-agreements",
                    "--accept-source-agreements"], 900)
    if rc != 0 and not find_tesseract():
        return _tail(out)
    return "" if find_tesseract() else "Tesseract installed but was not found. Restart Nimbus."


def _worker(g: Group) -> None:
    err = ""
    try:
        err = _install_group(g)
        if not err and [m for m in missing_items(g)]:
            err = "The packages installed but Python cannot find them. Restart Nimbus."
    except subprocess.TimeoutExpired:
        err = "The install took too long and was stopped."
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"[:300]
    _seen.clear()
    with _lock:
        _st["installing"] = ""
        _st["done_at"] = time.time()
        if err:
            _st["errors"][g.id] = err
        else:
            _st["errors"].pop(g.id, None)
    _poke()


def install(group_id: str) -> str:
    """Start the background install of one option. Returns "" or a sentence (unknown / nothing to do / busy)."""
    g = BY_ID.get(str(group_id))
    if g is None or not _applies(g):
        return "Unknown option."
    with _lock:
        if _st["installing"]:
            return "Another install is running; wait for it to finish."
    if not group_state(g)["can_install"]:
        return f"{g.title} is already installed." if not group_state(g)["missing"] else "Nimbus cannot install this one itself: see the hint."
    with _lock:
        if _st["installing"]:
            return "Another install is running; wait for it to finish."
        _st["installing"] = g.id
        _st["errors"].pop(g.id, None)
    _poke()
    threading.Thread(target=_worker, args=(g,), name="parts-install", daemon=True).start()
    return ""


# ---------------------------------------------------------------- offline translation: the language pair, on first use

_pair_lock = threading.Lock()
_pair_tried: dict = {}
PAIR_RETRY_S = 600


def ensure_argos_pair(src: str, dst: str, *, at=None, pk=None) -> bool:
    """Make sure argostranslate has a model for src -> dst, downloading it (once, from the Argos package index) the first
    time it is needed. A pair with no direct model goes through English. True when a translation can run. A failed
    attempt (offline, no such pair) is not repeated for ten minutes. `at` / `pk` are the argostranslate modules (tests)."""
    key = (src, dst)
    try:
        at = at or importlib.import_module("argostranslate.translate")
        pk = pk or importlib.import_module("argostranslate.package")
    except Exception:  # noqa: BLE001
        return False

    def installed(a: str, b: str) -> bool:
        langs = at.get_installed_languages()
        fa = next((x for x in langs if x.code == a), None)
        fb = next((x for x in langs if x.code == b), None)
        return bool(fa and fb and fa.get_translation(fb))

    def fetch(a: str, b: str) -> bool:
        if installed(a, b):
            return True
        pkg = next((p for p in pk.get_available_packages() if p.from_code == a and p.to_code == b), None)
        if pkg is None:
            return False
        pk.install_from_path(pkg.download())
        return installed(a, b)

    with _pair_lock:
        try:
            if installed(src, dst):
                return True
        except Exception:  # noqa: BLE001
            return False
        if time.monotonic() - _pair_tried.get(key, -PAIR_RETRY_S) < PAIR_RETRY_S:
            return False
        _pair_tried[key] = time.monotonic()
        try:
            pk.update_package_index()
            if fetch(src, dst):
                return True
            if "en" not in (src, dst):
                return fetch(src, "en") and fetch("en", dst)
        except Exception:  # noqa: BLE001  (offline, index changed, disk full: translation then falls back as before)
            return False
    return False
