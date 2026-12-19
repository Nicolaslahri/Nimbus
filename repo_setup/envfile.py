"""Env files for a cloned repo: find the template, classify keys, ask for secrets, write a private .env.

Plug-in points:
    discover(clone)            -> list[EnvKey]   planner calls this so the plan card can list key NAMES
    build(ctx, plan, clone)    -> list[str]      the `Services.env` hook (same signature as pipeline.default_env)

Rules this module keeps:
  * secret values come only from the masked field (`ask_secret` event), never from the shell env, other
    projects, the keyring or a model. They go straight into the .env file and the run's Redactor.
  * the .env is created 0600 (atomic temp + replace), and listed in .git/info/exclude so `git add` cannot leak it.
  * values never reach events, progress lines, plan JSON, the registry or any return value; only key NAMES do.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets as _secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import phrases
from .model import EnvKey

TEMPLATE_RX = re.compile(r"^(?:\.env\.(?:example|sample|template|dist|defaults?)|\.env\.[\w.-]+\.(?:example|sample|template|dist)|"
                         r"(?:example|sample)\.env|[\w.-]+\.env\.(?:example|sample|template|dist)|env\.(?:example|sample))$", re.I)
COMPOSE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "target", "dist", "build", ".next", "vendor", ".tox"}
MAX_TEMPLATES = 6
MAX_DEPTH = 2
BACKUP = ".env.nimbus-bak"

PLACEHOLDER_RX = re.compile(
    r"your[_\- ]|^your|xxx|changeme|change[_\-]me|<[^>]*>|\bexample\b|todo|replace|insert|placeholder|\.\.\.|"
    r"^\*+$|^_+$|^\[.*\]$|^none$|^null$|abc[_\-]?123|^123(?:456)?$|^key$|^token$|^sk-?$", re.I)
WEAK_SECRETS = {"secret", "password", "pass", "dev", "test", "admin", "123456", "12345678", "default", "key", "token",
                "supersecret", "secretkey", "mysecret", "devsecret", "secret_key", "jwtsecret", "s3cret"}

VENDORS = ("OPENAI", "ANTHROPIC", "CLAUDE", "STRIPE", "TELEGRAM", "DISCORD", "GITHUB", "GITLAB", "AWS", "AZURE", "GCP",
           "GOOGLE", "GEMINI", "SLACK", "TWILIO", "SENDGRID", "MAILGUN", "POSTMARK", "RESEND", "SMTP", "MAIL", "EMAIL",
           "OAUTH", "SENTRY", "SUPABASE", "FIREBASE", "CLOUDFLARE", "HUGGINGFACE", "HF", "REPLICATE", "GROQ", "MISTRAL",
           "COHERE", "DEEPSEEK", "OPENROUTER", "PINECONE", "TAVILY", "SERPAPI", "SPOTIFY", "TWITTER", "X", "FACEBOOK",
           "INSTAGRAM", "LINKEDIN", "PAYPAL", "SHOPIFY", "NOTION", "LINEAR", "JIRA", "DROPBOX", "S3", "R2", "B2")
NOT_SECRET_SUFFIX = ("_URL", "_URI", "_HOST", "_PORT", "_PATH", "_FILE", "_DIR", "_EXPIRE", "_EXPIRES", "_EXPIRY", "_TTL",
                     "_MINUTES", "_SECONDS", "_DAYS", "_HOURS", "_ENABLED", "_ENABLE", "_ALGORITHM", "_TYPE", "_NAME",
                     "_LENGTH", "_HEADER", "_PREFIX", "_ID", "_USER", "_USERNAME", "_EMAIL", "_REGION", "_ENDPOINT",
                     "_MODE", "_LEVEL", "_FORMAT", "_TIMEOUT", "_LIMIT", "_SIZE", "_COUNT", "_VERSION")
SECRETISH_RX = re.compile(r"(PASSWORD|PASSWD|PASSPHRASE|API_?KEY|APIKEY|TOKEN|SECRET|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIAL|"
                          r"AUTH_?KEY|SMTP_PASS|_PASS$|^PASS$|_PWD$|WEBHOOK_?URL$)")
GENERATED_RX = re.compile(r"^(?:(?:NEXTAUTH|AUTH|SESSION|COOKIE|JWT|APP|FLASK|DJANGO|SIGNING|CSRF|ENCRYPTION|ENC|MASTER|"
                          r"INTERNAL)_?(?:SECRET|KEY|SECRET_KEY|SALT)|SECRET_KEY|SECRET|SECRET_KEY_BASE|APP_KEY|"
                          r"(?:DB|DATABASE|POSTGRES|POSTGRESQL|MYSQL|MARIADB|MONGO|MONGODB|REDIS|RABBITMQ)_(?:ROOT_)?PASSWORD|[\w]*_SALT|SALT|JWT_[A-Z_]*SECRET)$")
KEY_RX = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*)$")
COMPOSE_VAR_RX = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?([-?+])([^}]*))?\}")
OPTIONAL_HINT_RX = re.compile(r"\boptional\b|leave (?:it )?(?:blank|empty)|not required|if you (?:want|use|need)|can be (?:blank|empty)", re.I)
REQUIRED_HINT_RX = re.compile(r"\brequired\b|must be set|mandatory", re.I)


# ---------------------------------------------------------------- parsing

@dataclass
class Item:
    """One KEY=value line of a template, with the comment text above it."""
    name: str
    value: str = ""
    hint: str = ""
    line: int = 0


def unquote(raw: str) -> str:
    """Value of the right-hand side: strip quotes, or an inline ` # comment` when unquoted."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        inner = raw[1:-1]
        if raw[0] == '"':
            inner = re.sub(r"\\([\\\"nr$])", lambda m: {"n": "\n", "r": "\r"}.get(m.group(1), m.group(1)), inner)
        return inner
    if raw and raw[0] in "'\"":  # quote opened but the closing one has a trailing comment
        q = raw[0]
        end = raw.find(q, 1)
        if end > 0:
            return raw[1:end]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def parse(text: str) -> list[Item]:
    """KEY=value lines in order. Comment lines directly above a key become its hint; a blank line resets them."""
    items: list[Item] = []
    comments: list[str] = []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            comments = []
            continue
        if s.startswith("#"):
            body = s.lstrip("#").strip()
            if KEY_RX.match(body) and body.split("=", 1)[0].strip().replace("_", "").isalnum() and body.split("=", 1)[0].strip().isupper():
                comments = []  # a commented-out assignment is not a hint
            elif body:
                comments.append(body)
            continue
        m = KEY_RX.match(s)
        if not m:
            continue
        raw = m.group(2)
        inline = re.search(r"\s#\s*(.+)$", raw) if not (raw and raw[0] in "'\"") else None
        hint = " ".join(comments + ([inline.group(1).strip()] if inline else []))
        items.append(Item(m.group(1), unquote(raw), hint[:240], n))
        comments = []
    return items


# ---------------------------------------------------------------- classification

def is_placeholder(value: str) -> bool:
    return bool(PLACEHOLDER_RX.search(value.strip()))


def _vendor(name: str) -> bool:
    parts = name.upper().split("_")
    return any(v in parts[:2] for v in VENDORS) or any(p in ("OAUTH", "SMTP") for p in parts)


def is_secretish(name: str) -> bool:
    up = name.upper()
    if up.endswith(NOT_SECRET_SUFFIX) and not up.endswith(("_SECRET", "_TOKEN", "_PASSWORD")):
        return False
    return bool(SECRETISH_RX.search(up))


def generated_kind(name: str) -> str | None:
    """Name of the generator for keys the app wants random (not a vendor credential), else None."""
    up = name.upper()
    if _vendor(up) and not up.startswith(("SECRET", "APP_", "JWT", "SESSION", "COOKIE", "AUTH_SECRET", "NEXTAUTH")):
        return None
    if up == "APP_KEY":
        return "laravel"
    if not GENERATED_RX.match(up):
        return None
    if up.endswith("SALT"):
        return "hex"
    if "ENCRYPTION" in up or up.startswith("ENC_"):
        return "hex"
    return "urlsafe"


def make_value(kind: str) -> str:
    if kind == "laravel":
        return "base64:" + base64.b64encode(_secrets.token_bytes(32)).decode()
    if kind == "hex":
        return _secrets.token_hex(32)
    return _secrets.token_urlsafe(32)


def _weak(value: str) -> bool:
    v = value.strip().lower()
    return v in WEAK_SECRETS or "insecure" in v or v.startswith("django-insecure")


def classify(item: Item) -> EnvKey:
    name, value, hint = item.name, item.value.strip(), item.hint
    empty, ph = value == "", is_placeholder(value)
    gen = generated_kind(name)
    if gen and (empty or ph or _weak(value)):
        return EnvKey(name, "generated", "", False, hint)
    if is_secretish(name) and (empty or ph):
        required = False if empty else True
        if REQUIRED_HINT_RX.search(hint):
            required = True
        elif OPTIONAL_HINT_RX.search(hint):
            required = False
        return EnvKey(name, "secret", "", required, hint)
    if ph:
        return EnvKey(name, "ask", "", not OPTIONAL_HINT_RX.search(hint), hint)
    if empty and _vendor(name):
        return EnvKey(name, "ask", "", False, hint)
    return EnvKey(name, "default", value, False, hint)


# ---------------------------------------------------------------- discovery

def _walk(root: Path):
    root = Path(root)
    stack = [(root, 0)]
    while stack:
        d, depth = stack.pop(0)
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        yield d, entries
        if depth < MAX_DEPTH:
            for e in entries:
                if e.is_dir() and not e.is_symlink() and e.name not in SKIP_DIRS and not e.name.startswith("."):
                    stack.append((e, depth + 1))


def target_for(template: Path, clone: Path) -> Path:
    """.env.example -> .env ; .env.local.example -> .env.local ; example.env -> .env ; foo.env.example -> foo.env"""
    n = template.name
    low = n.lower()
    if low in ("example.env", "sample.env", "env.example", "env.sample"):
        out = ".env"
    elif low.startswith(".env.") and low.rsplit(".", 1)[1] in ("example", "sample", "template", "dist", "defaults", "default"):
        out = n.rsplit(".", 1)[0]
    elif low.endswith((".env.example", ".env.sample", ".env.template", ".env.dist")):
        out = n.rsplit(".", 1)[0]
    else:
        out = ".env"
    if out in (".env.example", ".env.sample", ".env.template", ".env.dist", ""):
        out = ".env"
    return template.with_name(out)


def find_templates(clone: Path) -> list[Path]:
    """Env templates at the root first, then one or two levels down (backend/, frontend/, ...). Capped."""
    found: list[Path] = []
    for d, entries in _walk(Path(clone)):
        for e in entries:
            if e.is_file() and not e.is_symlink() and TEMPLATE_RX.match(e.name):
                found.append(e)
    # one template per target, the plain `.env.example` wins over `.env.sample` etc.
    best: dict[Path, Path] = {}
    for t in found:
        best.setdefault(target_for(t, clone), t)
    return list(best.values())[:MAX_TEMPLATES]


def compose_vars(clone: Path) -> dict[Path, list[Item]]:
    """`${VAR}` / `${VAR:?msg}` in compose files that have no default: they need a value in the .env next to the file."""
    out: dict[Path, list[Item]] = {}
    for d, entries in _walk(Path(clone)):
        for e in entries:
            if e.is_file() and e.name.lower() in COMPOSE_NAMES:
                try:
                    text = e.read_text(errors="replace", encoding="utf-8")[:400_000]
                except OSError:
                    continue
                seen: dict[str, Item] = {}
                for m in COMPOSE_VAR_RX.finditer(text):
                    name, op, arg = m.group(1), m.group(2), m.group(3) or ""
                    if op == "-" or op == "+":
                        continue  # has a default (or is only a conditional)
                    hint = arg.strip() if op == "?" else ""
                    seen.setdefault(name, Item(name, "", hint[:240]))
                if seen:
                    out[d / ".env"] = list(seen.values())
    return out


@dataclass
class Source:
    """One .env file to produce: where, which template it came from, and its parsed items."""
    target: Path
    template: Path | None
    items: list[Item] = field(default_factory=list)
    text: str = ""


def sources(clone: Path) -> list[Source]:
    clone = Path(clone)
    out: dict[Path, Source] = {}
    for t in find_templates(clone):
        try:
            text = t.read_text(errors="replace", encoding="utf-8")[:400_000]
        except OSError:
            continue
        tgt = target_for(t, clone)
        out[tgt] = Source(tgt, t, parse(text), text)
    for tgt, items in compose_vars(clone).items():
        if tgt in out:
            have = {i.name for i in out[tgt].items}
            out[tgt].items.extend(i for i in items if i.name not in have)
        else:
            out[tgt] = Source(tgt, None, items, "")
    return list(out.values())


def discover(clone) -> list[EnvKey]:
    """Every key of every template, classified. De-duplicated by name; the planner puts this on Plan.env_keys."""
    keys: dict[str, EnvKey] = {}
    for src in sources(Path(clone)):
        for it in src.items:
            k = classify(it)
            old = keys.get(k.name)
            if old is None or (old.kind == "default" and k.kind != "default"):
                keys[k.name] = k
    return list(keys.values())


def merge_keys(found: list[EnvKey], planned: list[EnvKey]) -> list[EnvKey]:
    """Keys from the template, overridden by what the planner/advisor says (README keys, required flags)."""
    out = {k.name: k for k in found}
    for p in planned:
        base = out.get(p.name)
        if base is None:
            out[p.name] = p
        elif p.kind in ("secret", "ask", "generated") or base.kind == "default":
            out[p.name] = EnvKey(p.name, p.kind, p.example or base.example, p.required, p.hint or base.hint)
    return list(out.values())


# ---------------------------------------------------------------- writing

def format_value(v: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_./:@%+,=\-]*", v):
        return v
    if "'" not in v and "\n" not in v and "\r" not in v:
        return "'" + v + "'"
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("$", "\\$") + '"'


def tighten(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == "nt":  # best effort: only the current user keeps access
        try:
            user = os.environ.get("USERNAME", "")
            if user:
                subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                               capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def write_private(path: Path, text: str) -> None:
    """Atomic: a 0600 temp file in the same directory, fsync, then replace. Never briefly world-readable."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.nimbus-tmp{os.getpid()}")
    try:  # a planted file or link of that name must never be written through
        os.unlink(tmp)
    except OSError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        tighten(tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    tighten(path)


def git_exclude(clone: Path, names: list[str]) -> None:
    """Add names to the clone's local .git/info/exclude (not .gitignore: the repo's files stay untouched)."""
    gitdir = Path(clone) / ".git"
    try:
        if gitdir.is_file():
            m = re.match(r"gitdir:\s*(.+)", gitdir.read_text(encoding="utf-8").strip())
            if not m:
                return
            gitdir = (Path(clone) / m.group(1)).resolve()
        if not gitdir.is_dir():
            return
        ex = gitdir / "info" / "exclude"
        ex.parent.mkdir(parents=True, exist_ok=True)
        have = set(ex.read_text(encoding="utf-8").split("\n")) if ex.exists() else set()
        add = [n for n in names if n not in have]
        if add:
            with open(ex, "a", encoding="utf-8") as f:
                if have and not ex.read_text(encoding="utf-8").endswith("\n"):
                    f.write("\n")
                f.write("".join(n + "\n" for n in add))
    except OSError:
        pass


def read_existing(path: Path) -> dict[str, str]:
    if Path(path).is_symlink():  # a link in a repo could point at any file of yours: it holds no values of ours
        return {}
    try:
        return {i.name: i.value for i in parse(Path(path).read_text(errors="replace", encoding="utf-8"))}
    except OSError:
        return {}


def render(src: Source, values: dict[str, str]) -> str:
    """The template with our values substituted, comments and order kept. Keys not in the template are appended."""
    seen: set[str] = set()
    out: list[str] = []
    for line in src.text.splitlines():
        m = KEY_RX.match(line.strip())
        if m and m.group(1) in values and not line.lstrip().startswith("#"):
            name = m.group(1)
            seen.add(name)
            out.append(f"{name}={format_value(values[name])}")
        else:
            out.append(line)
    extra = [n for n in values if n not in seen]
    if extra:
        if out and out[-1].strip():
            out.append("")
        out.append("# added by Nimbus")
        out.extend(f"{n}={format_value(values[n])}" for n in extra)
    return "\n".join(out).rstrip("\n") + "\n"


# ---------------------------------------------------------------- the hook

def build(ctx, plan, clone) -> list[str]:
    """`Services.env`: ask for what is missing, generate what must be random, write .env files. Returns written
    file paths relative to the clone (names only; also saved to `<app>/env_files.json`)."""
    from .pipeline import Stop  # lazy: pipeline may import this module
    from .model import Result

    clone = Path(clone)
    srcs = sources(clone)
    known = merge_keys([k for s in srcs for k in map(classify, s.items)], list(getattr(plan, "env_keys", []) or []))
    by_name = {k.name: k for k in known}
    if not srcs and not [k for k in known if k.kind in ("secret", "ask")]:
        return []
    if not srcs:  # keys only from the planner: they belong in a root .env
        srcs = [Source(clone / ".env", None, [Item(k.name, k.example) for k in known])]

    answers: dict[str, str] = {}   # one answer per key name, shared across files
    written: list[str] = []
    for src in srcs:
        existing = read_existing(src.target)
        tpl = {i.name: i.value for i in src.items}  # a value copied unchanged from the template is still a placeholder
        values: dict[str, str] = {}
        names = [i.name for i in src.items] + [k.name for k in known if k.name not in {i.name for i in src.items}
                                                  and src is srcs[0]]
        for name in dict.fromkeys(names):
            key = by_name.get(name) or classify(Item(name))
            have = existing.get(name, "")
            skipped_before = name in existing and not have and not key.required and key.kind in ("secret", "ask")
            if skipped_before or (have and not (have == tpl.get(name) and is_placeholder(have))
                                    and not (key.kind == "generated" and _weak(have))):
                values[name] = have  # a re-run keeps what the user already has
                if key.kind in ("secret", "generated"):
                    ctx.redactor.add(have)
                continue
            if key.kind == "default":
                values[name] = key.example
            elif key.kind == "generated":
                if name not in answers:
                    answers[name] = make_value(generated_kind(name) or "urlsafe")
                    ctx.redactor.add(answers[name])
                values[name] = answers[name]
            else:
                if name not in answers:
                    answers[name] = _ask(ctx, plan, key, Stop, Result)
                if answers[name] is not None:
                    values[name] = answers[name]
                elif key.required:
                    raise Stop(Result("stuck", "Run", f"Missing {key.name}", tried=[f"{key.name} not provided"]))
                else:
                    values[name] = ""
        if not values:
            continue
        text = render(src, values)
        old = None
        try:
            old = src.target.read_text(errors="replace", encoding="utf-8") if src.target.exists() and not src.target.is_symlink() else None
        except OSError:
            pass
        if old is not None and old != text:
            write_private(src.target.with_name(BACKUP), old)
        write_private(src.target, text)
        rel = os.path.relpath(src.target, clone)
        written.append(rel)
        ctx.step(substep=f"Wrote {rel} (private)")
    git_exclude(clone, sorted({Path(w).as_posix() for w in written} | {Path(w).with_name(BACKUP).as_posix() for w in written}))
    app = getattr(ctx, "app_dir", None)
    if app is not None:
        try:
            Path(app).mkdir(parents=True, exist_ok=True)
            (Path(app) / "env_files.json").write_text(json.dumps({"files": written, "keys": sorted(by_name)}), encoding="utf-8")
        except OSError:
            pass
    return written


def _ask(ctx, plan, key: EnvKey, Stop, Result) -> str | None:
    """One question through the masked field. Returns the value, or None when skipped. Secrets get registered
    with the redactor immediately and are never echoed. Non-secret `ask` keys use the same event with secret=False."""
    secret = key.kind == "secret"
    ctx.step(substep=f"Needs {key.name}")
    ctx.check_cancel()
    payload = {"label": phrases.NEED_SECRET.format(repo=plan.repo.name, key=key.name), "key": key.name,
               "hint": key.hint[:200], "repo": plan.repo.name, "optional": not key.required, "secret": secret}
    if not secret:
        payload["default"] = key.example
    val = ctx.interact.ask("ask_secret", payload, cancel=ctx.cancel)
    ctx.check_cancel()
    if val is None or str(val).strip() == "":
        return key.example or None if not secret else None
    val = str(val).strip("\r\n")
    if secret:
        ctx.redactor.add(val)
        ctx.step(substep=f"Saved {key.name} (hidden)")
    return val
