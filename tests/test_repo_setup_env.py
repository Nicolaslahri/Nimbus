import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from repo_setup import Registry, Services, Settings, envfile, pipeline
from repo_setup.interact import Interact
from repo_setup.model import EnvKey, Plan, RepoRef, Stage, Step
from repo_setup.safety import Redactor
from tests.winpaths import assert_mode  # noqa: E402

TEMPLATE = """# Server
PORT=8080
HOST=localhost
DEBUG=true

# OpenAI key. Optional, leave blank to skip
OPENAI_API_KEY=
# Required
STRIPE_SECRET_KEY=sk_test_xxx
SECRET_KEY=changeme
JWT_SECRET=
APP_KEY=
POSTGRES_PASSWORD=
SMTP_PASSWORD=your_password
SITE_DOMAIN=your-domain.com
DATABASE_URL=postgres://user:pw@localhost:5432/db
ACCESS_TOKEN_EXPIRE_MINUTES=30
GOOGLE_CLIENT_ID=
# DEBUG_EXTRA=1
"""


class FakeCtx:
    def __init__(self, tmp, answers=None):
        self.answers = answers or {}
        self.asked, self.events, self.steps = [], [], []
        self.redactor = Redactor()
        self.cancel = threading.Event()
        self.app_dir = Path(tmp) / "app"
        outer = self

        class I:
            def ask(self, ev, payload, timeout=600, cancel=None):
                outer.asked.append((ev, dict(payload)))
                a = outer.answers.get(payload["key"])
                return a(payload) if callable(a) else a
        self.interact = I()

    def step(self, **kw):
        self.steps.append(kw)

    def check_cancel(self):
        if self.cancel.is_set():
            raise RuntimeError("cancelled")


def mkclone(root, files, git=True):
    root = Path(root) / "clone"
    root.mkdir()
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    if git:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def plan(keys=None):
    return Plan(repo=RepoRef(owner="o", name="tool"), env_keys=keys or [])


class ParseTests(unittest.TestCase):
    def test_parse_hints_quotes_and_comments(self):
        items = {i.name: i for i in envfile.parse(TEMPLATE)}
        self.assertEqual(items["PORT"].value, "8080")
        self.assertIn("Optional", items["OPENAI_API_KEY"].hint)
        self.assertNotIn("DEBUG_EXTRA", items)
        got = envfile.parse('export A="x y"\nB=\'q # r\'\nC=val # note\nD="a\\"b"\n')
        self.assertEqual([i.value for i in got], ["x y", "q # r", "val", 'a"b'])
        self.assertEqual(got[2].hint, "note")

    def test_format_value_round_trips(self):
        for v in ["plain", "has space", "q'uote", 'dq"x', "a$b", "line\nbreak", "p#w", ""]:
            back = envfile.parse(f"K={envfile.format_value(v)}\n")[0].value
            self.assertEqual(back, v)


class ClassifyTests(unittest.TestCase):
    def kinds(self):
        return {k.name: k for k in map(envfile.classify, envfile.parse(TEMPLATE))}

    def test_kinds(self):
        k = self.kinds()
        self.assertEqual(k["PORT"].kind, "default")
        self.assertEqual(k["DEBUG"].kind, "default")
        self.assertEqual(k["DATABASE_URL"].kind, "default")
        self.assertEqual(k["ACCESS_TOKEN_EXPIRE_MINUTES"].kind, "default")
        for n in ("SECRET_KEY", "JWT_SECRET", "APP_KEY", "POSTGRES_PASSWORD"):
            self.assertEqual(k[n].kind, "generated", n)
        self.assertEqual(k["OPENAI_API_KEY"].kind, "secret")
        self.assertFalse(k["OPENAI_API_KEY"].required)  # empty + "Optional" hint
        self.assertEqual(k["STRIPE_SECRET_KEY"].kind, "secret")
        self.assertTrue(k["STRIPE_SECRET_KEY"].required)  # placeholder value
        self.assertEqual(k["SMTP_PASSWORD"].kind, "secret")
        self.assertEqual(k["SITE_DOMAIN"].kind, "ask")
        self.assertEqual(k["GOOGLE_CLIENT_ID"].kind, "ask")
        self.assertFalse(k["GOOGLE_CLIENT_ID"].required)

    def test_weak_default_secret_is_regenerated(self):
        self.assertEqual(envfile.classify(envfile.Item("JWT_SECRET", "secret")).kind, "generated")
        self.assertEqual(envfile.classify(envfile.Item("SECRET_KEY", "django-insecure-abc")).kind, "generated")
        self.assertEqual(envfile.classify(envfile.Item("SECRET_KEY", "k8Gx9d2f7c1b")).kind, "default")

    def test_vendor_secret_not_generated(self):
        self.assertEqual(envfile.classify(envfile.Item("GITHUB_TOKEN")).kind, "secret")
        self.assertEqual(envfile.classify(envfile.Item("ADMIN_PASSWORD")).kind, "secret")

    def test_generators(self):
        self.assertTrue(envfile.make_value("laravel").startswith("base64:"))
        self.assertEqual(len(envfile.make_value("hex")), 64)
        self.assertNotEqual(envfile.make_value("urlsafe"), envfile.make_value("urlsafe"))


class DiscoverTests(unittest.TestCase):
    def test_targets_and_nested_templates(self):
        with tempfile.TemporaryDirectory() as t:
            root = mkclone(t, {".env.example": "A=1\n", "backend/.env.sample": "B=2\n", "web/.env.local.example": "C=3\n",
                               "node_modules/x/.env.example": "NO=1\n", "a/b/c/.env.example": "DEEP=1\n"})
            targets = sorted(os.path.relpath(s.target, root) for s in envfile.sources(root))
            self.assertEqual(targets, [".env", "backend/.env", "web/.env.local"])
            self.assertEqual(sorted(k.name for k in envfile.discover(root)), ["A", "B", "C"])

    def test_compose_vars_without_defaults(self):
        with tempfile.TemporaryDirectory() as t:
            root = mkclone(t, {"docker-compose.yml": "services:\n a:\n  environment:\n   - X=${TOKEN_X:?set it}\n"
                                                     "   - Y=${HAS_DEFAULT:-1}\n   - Z=${PLAIN}\n"})
            names = {k.name: k for k in envfile.discover(root)}
            self.assertEqual(set(names), {"TOKEN_X", "PLAIN"})
            self.assertEqual(names["TOKEN_X"].kind, "secret")

    def test_planner_keys_override(self):
        found = [EnvKey("A", "default", "1"), EnvKey("B", "ask")]
        out = {k.name: k for k in envfile.merge_keys(found, [EnvKey("A", "secret", "", True, "from README"), EnvKey("C", "secret")])}
        self.assertEqual((out["A"].kind, out["A"].hint, out["C"].kind), ("secret", "from README", "secret"))
        self.assertEqual(out["B"].kind, "ask")


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clone = mkclone(self.tmp.name, {".env.example": TEMPLATE})

    def tearDown(self):
        self.tmp.cleanup()

    def answers(self, **kw):
        base = {"OPENAI_API_KEY": "sk-live-ABCDEF123456", "STRIPE_SECRET_KEY": "sk_test_REALVALUE99",
                "SMTP_PASSWORD": "hunter2-hunter2", "SITE_DOMAIN": "my.example.org", "GOOGLE_CLIENT_ID": None}
        base.update(kw)
        return base

    def test_writes_private_env_with_values(self):
        ctx = FakeCtx(self.tmp.name, self.answers())
        written = envfile.build(ctx, plan(), self.clone)
        self.assertEqual(written, [".env"])
        env = self.clone / ".env"
        assert_mode(self, env, 0o600)
        vals = {i.name: i.value for i in envfile.parse(env.read_text(encoding="utf-8"))}
        self.assertEqual(vals["OPENAI_API_KEY"], "sk-live-ABCDEF123456")
        self.assertEqual(vals["SITE_DOMAIN"], "my.example.org")
        self.assertEqual(vals["PORT"], "8080")
        self.assertEqual(vals["GOOGLE_CLIENT_ID"], "")  # optional + skipped
        self.assertTrue(vals["APP_KEY"].startswith("base64:"))
        self.assertGreaterEqual(len(vals["JWT_SECRET"]), 32)
        self.assertNotIn("changeme", env.read_text(encoding="utf-8"))
        self.assertIn("# Server", env.read_text(encoding="utf-8"))  # template comments kept
        self.assertEqual((self.clone / ".env.example").read_text(encoding="utf-8"), TEMPLATE)  # original untouched

    def test_secret_never_leaks(self):
        ctx = FakeCtx(self.tmp.name, self.answers())
        envfile.build(ctx, plan(), self.clone)
        secrets_ = ["sk-live-ABCDEF123456", "sk_test_REALVALUE99", "hunter2-hunter2"]
        blob = json.dumps([ctx.asked, ctx.steps], default=str) + json.dumps(Plan(repo=RepoRef(owner="o", name="t"), env_keys=envfile.discover(self.clone)).to_card())
        meta = (ctx.app_dir / "env_files.json").read_text(encoding="utf-8")
        for s in secrets_:
            self.assertNotIn(s, blob)
            self.assertNotIn(s, meta)
            self.assertEqual(ctx.redactor("token " + s), "token ***")
        got = {i.name: i.value for i in envfile.parse((self.clone / ".env").read_text(encoding="utf-8"))}
        for n in ("SECRET_KEY", "JWT_SECRET", "APP_KEY", "POSTGRES_PASSWORD"):
            self.assertEqual(ctx.redactor(got[n]), "***")  # generated values are masked too
        ask = [p for e, p in ctx.asked if p["key"] == "OPENAI_API_KEY"][0]
        self.assertTrue(ask["secret"] and ask["optional"])
        self.assertNotIn("default", ask)
        site = [p for e, p in ctx.asked if p["key"] == "SITE_DOMAIN"][0]
        self.assertFalse(site["secret"])
        self.assertEqual({p["key"] for e, p in ctx.asked}, {"OPENAI_API_KEY", "STRIPE_SECRET_KEY", "SMTP_PASSWORD", "SITE_DOMAIN", "GOOGLE_CLIENT_ID"})

    def test_generated_not_asked_and_git_excluded(self):
        ctx = FakeCtx(self.tmp.name, self.answers())
        envfile.build(ctx, plan(), self.clone)
        self.assertFalse({"SECRET_KEY", "JWT_SECRET", "APP_KEY", "POSTGRES_PASSWORD"} & {p["key"] for e, p in ctx.asked})
        out = subprocess.run(["git", "-C", str(self.clone), "status", "--porcelain", "--ignored"], capture_output=True, text=True).stdout
        self.assertIn("!! .env", out)
        subprocess.run(["git", "-C", str(self.clone), "add", "-A"], check=True)
        staged = subprocess.run(["git", "-C", str(self.clone), "diff", "--cached", "--name-only"], capture_output=True, text=True).stdout
        self.assertNotIn(".env\n", staged)
        self.assertIn(".env.example", staged)

    def test_rerun_keeps_values_asks_nothing_and_backs_up(self):
        envfile.build(FakeCtx(self.tmp.name, self.answers()), plan(), self.clone)
        first = (self.clone / ".env").read_text(encoding="utf-8")
        ctx2 = FakeCtx(self.tmp.name, {})
        envfile.build(ctx2, plan(), self.clone)
        self.assertEqual(ctx2.asked, [])
        self.assertEqual({i.name: i.value for i in envfile.parse((self.clone / ".env").read_text(encoding="utf-8"))}["JWT_SECRET"],
                         {i.name: i.value for i in envfile.parse(first)}["JWT_SECRET"])
        bak = self.clone / envfile.BACKUP
        if bak.exists():
            assert_mode(self, bak, 0o600)

    def test_missing_required_secret_stops(self):
        from repo_setup.pipeline import Stop
        ctx = FakeCtx(self.tmp.name, self.answers(STRIPE_SECRET_KEY=None))
        with self.assertRaises(Stop) as cm:
            envfile.build(ctx, plan(), self.clone)
        self.assertIn("STRIPE_SECRET_KEY", cm.exception.result.summary if hasattr(cm.exception.result, "summary") else str(cm.exception.result))
        self.assertFalse((self.clone / ".env").exists())  # nothing half-written

    def test_cancel_during_question(self):
        ctx = FakeCtx(self.tmp.name, {"OPENAI_API_KEY": lambda p: ctx.cancel.set()})
        with self.assertRaises(RuntimeError):
            envfile.build(ctx, plan(), self.clone)
        self.assertFalse((self.clone / ".env").exists())

    def test_same_key_in_two_files_asked_once(self):
        root = mkclone(tempfile.mkdtemp(dir=self.tmp.name),
                       {".env.example": "OPENAI_API_KEY=\nJWT_SECRET=\n", "web/.env.example": "OPENAI_API_KEY=\nJWT_SECRET=\n"})
        ctx = FakeCtx(self.tmp.name, {"OPENAI_API_KEY": "sk-shared-value-1"})
        envfile.build(ctx, plan(), root)
        self.assertEqual([p["key"] for e, p in ctx.asked], ["OPENAI_API_KEY"])
        a = {i.name: i.value for i in envfile.parse((root / ".env").read_text(encoding="utf-8"))}
        b = {i.name: i.value for i in envfile.parse((root / "web" / ".env").read_text(encoding="utf-8"))}
        self.assertEqual(a, b)

    def test_no_template_no_keys_does_nothing(self):
        root = mkclone(tempfile.mkdtemp(dir=self.tmp.name), {"README.md": "x"})
        self.assertEqual(envfile.build(FakeCtx(self.tmp.name), plan(), root), [])
        self.assertFalse((root / ".env").exists())

    def test_planner_only_keys_go_to_root_env(self):
        root = mkclone(tempfile.mkdtemp(dir=self.tmp.name), {"README.md": "x"})
        ctx = FakeCtx(self.tmp.name, {"TG_BOT_TOKEN": "123456:ABCdefGhI"})
        envfile.build(ctx, plan([EnvKey("TG_BOT_TOKEN", "secret", "", True, "from BotFather")]), root)
        self.assertEqual(envfile.parse((root / ".env").read_text(encoding="utf-8"))[0].value, "123456:ABCdefGhI")
        assert_mode(self, (root / ".env"), 0o600)


class PipelineHookTests(unittest.TestCase):
    """Services(env=envfile.build) inside the real pipeline, answered through a real Interact."""
    def test_pipeline_end_to_end(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            settings = Settings(projects_dir=root / "Projects", data_dir=root / "apps")
            events = []
            holder = {}

            def emit(ev, data):
                events.append((ev, json.loads(json.dumps(data, default=str))))
                if ev == "ask_secret":
                    threading.Thread(target=lambda: holder["i"].answer(data["id"], "sk-pipeline-SECRET-1"), daemon=True).start()
                elif ev == "repo_plan":
                    threading.Thread(target=lambda: holder["i"].answer(data["id"], "yes"), daemon=True).start()
            interact = holder["i"] = Interact(emit)

            def clone(ref, dest):
                dest.mkdir(parents=True)
                (dest / ".env.example").write_text("OPENAI_API_KEY=\nJWT_SECRET=\n", encoding="utf-8")
                return "abc"

            def make_plan(ref, path, trust, s):
                return Plan(repo=ref, trust=trust, env_keys=envfile.discover(path),
                            steps=[Step(id="a", stage=Stage.INSTALL, title="a", argv=[sys.executable, "-c", "pass"], timeout_s=20)])
            logged = []
            ctx = pipeline.Ctx(req={"text": "acme/tool"}, settings=settings,
                               services=Services(clone=clone, plan=make_plan, env=envfile.build), interact=interact,
                               registry=Registry(settings.data_dir), cancel=threading.Event(),
                               progress=lambda **kw: logged.append(kw))
            pipeline.run(ctx)
            env = settings.projects_dir / "tool" / ".env"
            self.assertTrue(env.exists())
            assert_mode(self, env, 0o600)
            self.assertIn("sk-pipeline-SECRET-1", env.read_text(encoding="utf-8"))
            blob = json.dumps(events, default=str) + json.dumps(logged, default=str)
            self.assertNotIn("sk-pipeline-SECRET-1", blob)


if __name__ == "__main__":
    unittest.main()
