# SPDX-License-Identifier: MIT
"""Fake `bw`, `keepassxc-cli` and `op` programs for tests. Each is a tiny Python script with a JSON state file next
to it that logs every call (argv, selected environment, stdin) so tests can assert where secrets did and did not go.
Nothing here talks to a real vault, server or account."""
import json
import os
import stat
import sys
import tempfile

WATCH_ENV = ["BW_SESSION", "NIMBUS_BW_PW", "BW_CLIENTID", "BW_CLIENTSECRET", "BITWARDENCLI_APPDATA_DIR",
             "NODE_EXTRA_CA_CERTS", "NODE_TLS_REJECT_UNAUTHORIZED", "OP_SERVICE_ACCOUNT_TOKEN", "CANARY_PARENT_ENV",
             "BW_NOINTERACTION"]

_PROLOGUE = r'''
import sys, os, json, base64, time
D = os.path.dirname(os.path.abspath(__file__))
SP = os.path.join(D, NAME + ".state.json")
LP = os.path.join(D, NAME + ".log.jsonl")
WATCH = %(watch)r
st = json.load(open(SP))
args = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
with open(LP, "a") as f:
    f.write(json.dumps({"argv": args, "env": {k: os.environ[k] for k in WATCH if k in os.environ},
                        "env_keys": sorted(os.environ), "stdin": stdin, "cwd": os.getcwd()}) + "\n")
def save():
    json.dump(st, open(SP, "w"))
def out(o, raw=False):
    sys.stdout.write(o if raw else json.dumps(o)); sys.exit(0)
def err(m, rc=1):
    sys.stderr.write(m + "\n"); sys.exit(rc)
if st.get("sleep"):
    time.sleep(st["sleep"])
'''

BW = r'''
NAME = "bw"
''' + _PROLOGUE % {"watch": WATCH_ENV} + r'''
args = [a for a in args if a != "--nointeraction"]
cmd = args[0]
def need_session():
    if os.environ.get("BW_SESSION") != st["session"]:
        err("Vault is locked.")
def opt(name):
    return args[args.index(name) + 1] if name in args else None
if cmd == "status":
    out({"serverUrl": st.get("server"), "status": st["status"], "userEmail": st.get("email")})
if cmd == "config":
    if st["status"] != "unauthenticated":
        err("Logout required before server config update.")
    st["server"] = args[2]; save(); out("Saved setting `config`.", raw=True)
if cmd == "login":
    if "--apikey" in args:
        if os.environ.get("BW_CLIENTID") != st["client_id"] or os.environ.get("BW_CLIENTSECRET") != st["client_secret"]:
            err("client_id or client_secret is incorrect. Try again.")
        st["status"] = "locked"; save(); out("You are logged in!", raw=True)
    if st.get("twofactor"):
        err("Two-step login code required")
    if os.environ.get(opt("--passwordenv")) != st["master"]:
        err("Username or password is incorrect. Try again.")
    st["status"] = "locked"; save(); out(st["session"], raw=True)
if cmd == "unlock":
    if os.environ.get(opt("--passwordenv")) != st["master"]:
        err("Invalid master password.")
    out(st["session"], raw=True)
if cmd == "lock":
    out("Your vault is locked.", raw=True)
if cmd == "logout":
    st["status"] = "unauthenticated"; save(); out("You have logged out.", raw=True)
need_session()
if cmd == "sync":
    out("Syncing complete.", raw=True)
if cmd == "list" and args[1] == "collections":
    s = (opt("--search") or "").lower()
    out([c for c in st["collections"] if s in c["name"].lower()])
if cmd == "list" and args[1] == "items":
    cid, oid = opt("--collectionid"), opt("--organizationid")
    out([i for i in st["items"] if cid in (i.get("collectionIds") or []) and i.get("organizationId") == oid])
if cmd == "get" and args[1] == "item":
    for i in st["items"]:
        if i["id"] == args[2]:
            out(i)
    err("Not found.")
if cmd == "get" and args[1] == "totp":
    out(st.get("totp", "123456"), raw=True)
if cmd in ("create", "edit"):
    item = json.loads(base64.b64decode(stdin.strip()))
    if cmd == "create":
        item["id"] = "00000000-0000-4000-8000-%%012d" %% (len(st["items"]) + 1)
        st["items"].append(item)
    else:
        item["id"] = args[2]
        st["items"] = [item if i["id"] == args[2] else i for i in st["items"]]
    save(); out(item)
if cmd == "delete":
    st["items"] = [i for i in st["items"] if i["id"] != args[2]]; save(); out("", raw=True)
err("unknown command")
'''.replace("%%", "%")

KPX = r'''
NAME = "keepassxc-cli"
''' + _PROLOGUE % {"watch": WATCH_ENV} + r'''
from xml.sax.saxutils import escape
cmd = args[0]
rest = [a for a in args[1:]]
if "--no-password" not in rest:
    if stdin.split("\n")[0] != st["password"]:
        err("Error while reading the database: Invalid credentials were provided, please try again.")
def ent_xml(e):
    s = "".join("<String><Key>%s</Key><Value>%s</Value></String>" % (escape(k), escape(v)) for k, v in e.items())
    return "<Entry>%s<History><Entry><String><Key>Title</Key><Value>OLD</Value></String></Entry></History></Entry>" % s
def grp_xml(g):
    return "<Group><Name>%s</Name>%s%s</Group>" % (escape(g["name"]), "".join(ent_xml(e) for e in g.get("entries", [])),
                                                    "".join(grp_xml(x) for x in g.get("groups", [])))
if cmd == "export":
    out('<?xml version="1.0" encoding="UTF-8"?><KeePassFile><Root>%s</Root></KeePassFile>' % grp_xml(st["root"]), raw=True)
if cmd == "show":
    path = rest[-1]
    def find(g, parts):
        if len(parts) == 1:
            m = [e for e in g.get("entries", []) if e.get("Title") == parts[0]]
            return m[0] if m else None
        for x in g.get("groups", []):
            if x["name"] == parts[0]:
                return find(x, parts[1:])
    e = find(st["root"], path.split("/"))
    if e is None:
        err("Could not find entry with path %s." % path)
    if "-t" in rest:
        out(st.get("totp", "654321") + "\n", raw=True)
    a = rest[rest.index("-a") + 1]
    if a not in e:
        err("ERROR: attribute not found")
    out(e[a] + "\n", raw=True)
err("unknown command")
'''

OP = r'''
NAME = "op"
''' + _PROLOGUE % {"watch": WATCH_ENV} + r'''
args = [a for a in args if a != "--no-color"]
tok = os.environ.get("OP_SERVICE_ACCOUNT_TOKEN")
if tok is not None:
    if tok != st["token"]:
        err("[ERROR] service account token is invalid")
elif not st.get("desktop_ok"):
    err("[ERROR] authorization prompt dismissed")
def opt(name):
    return args[args.index(name) + 1] if name in args else None
if args[0] == "run":
    err("op run must never be used")
if args[:2] == ["vault", "list"]:
    out(st["vaults"])
vid = opt("--vault")
items = [i for i in st["items"] if i["vault"]["id"] == vid]
if args[:2] == ["item", "list"]:
    out([{"id": i["id"], "title": i["title"], "category": i["category"]} for i in items])
if args[:2] == ["item", "get"]:
    if args[2] == "-":
        if st.get("no_bulk"):
            err("[ERROR] unknown stdin form")
        ids = [m["id"] for m in json.loads(stdin)]
        sys.stdout.write("\n".join(json.dumps(i) for i in items if i["id"] in ids)); sys.exit(0)
    for i in items:
        if i["id"] == args[2]:
            if "--otp" in args:
                out("482913\n", raw=True)
            out(i)
    err("[ERROR] \"%s\" isn't an item in the vault" % args[2])
if args[:2] == ["item", "create"]:
    t = json.loads(stdin)
    t["id"] = ("n%025d" % (len(st["items"]) + 1)).replace(" ", "0")[:26]
    t["vault"] = {"id": vid}
    st["items"].append(t); save(); out(t)
if args[:2] == ["item", "delete"]:
    st["items"] = [i for i in st["items"] if i["id"] != args[2]]; save(); out("", raw=True)
if args[:2] == ["item", "edit"]:
    for i in st["items"]:
        if i["id"] == args[2]:
            for a in args[3:]:
                if "[text]=" in a:
                    k, v = a.split("[text]=", 1)
                    for f in i["fields"]:
                        if f.get("label") == k:
                            f["value"] = v
            save(); out(i)
err("unknown command")
'''


class Shim:
    """A fake CLI in its own private directory."""

    def __init__(self, name, script, state):
        self.dir = tempfile.mkdtemp(prefix="nimbus-shim-")
        os.chmod(self.dir, 0o700)   # no-op on Windows (the profile ACL protects it)
        self.name = name
        self.path = os.path.join(self.dir, name)
        if os.name == "nt":
            # Windows cannot run an extensionless #!python file: the program is <name>.cmd, which calls the real script
            self.script_path = self.path + ".py"
            with open(self.script_path, "w") as f:
                f.write(script)
            self.path += ".cmd"
            with open(self.path, "w") as f:
                f.write('@"%s" "%s" %%*\r\n' % (sys.executable, self.script_path))
        else:
            self.script_path = self.path
            with open(self.path, "w") as f:
                f.write("#!%s\n%s" % (sys.executable, script))
            os.chmod(self.path, 0o755)
        self.state_path = os.path.join(self.dir, name + ".state.json")
        self.log_path = os.path.join(self.dir, name + ".log.jsonl")
        self.set_state(state)

    def set_state(self, state):
        with open(self.state_path, "w") as f:
            json.dump(state, f)

    def state(self):
        with open(self.state_path) as f:
            return json.load(f)

    def update(self, **kw):
        s = self.state()
        s.update(kw)
        self.set_state(s)

    def calls(self):
        try:
            with open(self.log_path) as f:
                return [json.loads(x) for x in f if x.strip()]
        except FileNotFoundError:
            return []

    def commands(self):
        return [[a for a in c["argv"] if a not in ("--nointeraction", "--no-color")] for c in self.calls()]

    def cleanup(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)


def is_private(path):
    if os.name == "nt":   # POSIX mode bits mean nothing on NTFS; the per-user profile ACL is the protection
        return True
    return stat.S_IMODE(os.stat(path).st_mode) & 0o077 == 0
