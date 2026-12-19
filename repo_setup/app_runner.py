"""Standalone starter copied next to every installed app (stdlib only, runs without Nimbus).

    python app_runner.py run [args...]   start the app (servers/GUI/compose: in the background, then open the page)
    python app_runner.py stop
    python app_runner.py status

It reads launch.json beside it, loads <clone>/.env at run time (secrets never live in launch.json), puts the
app's own venv first on PATH and keeps the same run.json Nimbus's Supervisor uses, so "stop <name>" works
whether the app was started from the menu entry or from Nimbus."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
WIN = sys.platform.startswith("win")


def load_spec():
    with open(os.path.join(HERE, "launch.json"), encoding="utf-8") as f:
        return json.load(f)


def read_dotenv(clone):
    out = {}
    try:
        with open(os.path.join(clone, ".env"), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if k.startswith("export "):
                    k = k[7:].strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                if k:
                    out[k] = v
    except OSError:
        pass
    return out


import re

# names of things the user's shell holds for themselves (tokens, keys, agents): an app Nimbus installed never inherits them
_SECRET_NAME = re.compile(r"(?i)(token|secret|passw|credential|api[_-]?key|private[_-]?key|access[_-]?key|^aws_|^azure_|^gcp_|^google_application|"
                          r"^github|^gh_|^gitlab|^npm_|^ssh_|^gpg|^kube|^docker_(?:host|config|auth)|^cargo_registr|^pypi|^twine|^hf_|^openai|^anthropic)")
_KEEP = {"XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"}


def clean_environ(environ):
    return {k: v for k, v in environ.items() if k in _KEEP or not _SECRET_NAME.search(k)}


def build_env(spec, cwd):
    env = clean_environ(os.environ)
    for base in (cwd, spec["clone"]):
        vb = os.path.join(base, ".venv", "Scripts" if WIN else "bin")
        if os.path.isdir(vb):
            env["VIRTUAL_ENV"] = os.path.dirname(vb)
            env["PATH"] = vb + os.pathsep + env.get("PATH", "")
            break
    env.update({str(k): str(v) for k, v in (spec.get("env") or {}).items()})
    env.update(read_dotenv(spec["clone"]))
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def pid_alive(pid):
    if pid <= 0:
        return False
    if WIN:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def port_open(port, host="127.0.0.1"):
    if not port:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=1):
            return True
    except OSError:
        return False


def run_json(spec):
    return os.path.join(spec["data"], "run.json")


def running_info(spec):
    try:
        with open(run_json(spec), encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    return info if pid_alive(int(info.get("pid", 0))) else None


def open_page(url):
    if url:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - a missing browser must not break the start
            pass


def cmd_run(spec, extra):
    cwd = os.path.normpath(os.path.join(spec["clone"], spec.get("cwd") or "."))
    env = build_env(spec, cwd)
    argv = list(spec["argv"])
    kind = spec.get("kind", "cli")
    url, port = spec.get("url", ""), spec.get("port", 0)
    if kind == "cli":
        return subprocess.call(argv + extra, cwd=cwd, env=env)
    info = running_info(spec)
    if info:
        print("%s is already running." % spec["name"])
        open_page(info.get("url") or url)
        return 0
    os.makedirs(os.path.join(spec["data"], "logs"), exist_ok=True)
    if kind == "compose":
        rc = subprocess.call(argv, cwd=cwd, env=env)
        if rc == 0 and url:
            wait_port(port, 60)
            open_page(url)
        return rc
    kw = {"cwd": cwd, "env": env, "stdin": subprocess.DEVNULL}
    if WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        kw["start_new_session"] = True
    with open(os.path.join(spec["data"], "logs", "run.log"), "ab") as log:
        proc = subprocess.Popen(argv + extra, stdout=log, stderr=subprocess.STDOUT, **kw)
    with open(run_json(spec), "w", encoding="utf-8") as f:
        json.dump({"pid": proc.pid, "port": port, "url": url, "started": time.time()}, f)
    if kind == "server" and port:
        if not wait_port(port, 90, proc):
            print("%s did not open port %s. See %s" % (spec["name"], port, os.path.join(spec["data"], "logs", "run.log")))
            return 1
        open_page(url)
    return 0


def wait_port(port, seconds, proc=None):
    end = time.time() + seconds
    while time.time() < end:
        if port_open(port):
            return True
        if proc is not None and proc.poll() is not None:
            return port_open(port)
        time.sleep(0.5)
    return False


def cmd_stop(spec):
    info = running_info(spec)
    try:
        os.unlink(run_json(spec))
    except OSError:
        pass
    if not info:
        print("%s is not running." % spec["name"])
        return 0
    pid = int(info["pid"])
    if WIN:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
            for _ in range(40):
                if not pid_alive(pid):
                    break
                time.sleep(0.1)
            else:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    print("Stopped %s." % spec["name"])
    return 0


def main(argv):
    spec = load_spec()
    what = argv[1] if len(argv) > 1 else "run"
    if what == "run":
        return cmd_run(spec, argv[2:])
    if what == "stop":
        return cmd_stop(spec)
    if what == "status":
        info = running_info(spec)
        print("running" if info else "stopped")
        return 0 if info else 1
    print("usage: app_runner.py run|stop|status")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
