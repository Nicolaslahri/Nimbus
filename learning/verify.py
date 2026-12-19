"""verify: deterministic postconditions and step expectations. The model is never a judge.

An expectation is a small dict {"kind": ..., ...}. check() answers it using only Host callbacks:

  window_title_re   {"pattern"}                      host.focused_window() -> (app, title)
  url_re            {"pattern"}                      host.web_url()
  file_exists       {"path"}                         host.file_stat(path) -> None | {"mtime","size"}
  file_changed      {"path", "before": {"mtime","size"}}   (take `before` with snapshot())
  exit_code         {"equals": 0}  value from context["exit_code"] / step result, else host.last_exit_code()
  process_running   {"name"}                         host.process_running(name) -> bool
  page_text         {"pattern"} or {"contains"}      host.page_text() -> str
  element_present   {"selector"}                     host.element_present(selector) -> bool
  clipboard_changed {"before": <fingerprint>}        host.clipboard() -> str (fingerprint via snapshot())
Any kind accepts {"negate": true}. An optional host probe that is missing, or that raises, gives ok=None
(unknown), never a guess. Evidence is short, redacted text; clipboard and page contents are never stored,
only lengths and hashes. Patterns are length-capped and screened for catastrophic backtracking.

Service API (L.service("verify")): check, step_expect, snapshot, suggest_postcondition, combine, feedback.
Optional Host methods this module reads (not in the core Protocol): file_stat, process_running, page_text,
element_present, clipboard, last_exit_code.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable

from .core import builtin_secret_scan

KINDS = ("window_title_re", "url_re", "file_exists", "file_changed", "exit_code", "process_running",
         "page_text", "element_present", "clipboard_changed")
MAX_PATTERN = 300
MAX_TEXT = 200_000
EVIDENCE_MAX = 160

# weak signal kinds (anything from core's feedback vocabulary); strengths come from Signal.strength
POSITIVE_SIGNALS = {"thanks", "accept", "confirm_yes", "reuse", "weak_ok", "success"}
NEGATIVE_SIGNALS = {"undo", "stop", "esc", "correction", "retry", "complaint", "confirm_no", "fail"}
WEAK_SUCCESS_AT = 1.0     # weak signals alone need this much net support to claim success
WEAK_FAIL_AT = 0.6        # ... and less to claim failure (cautious: failure is the safer error)


@dataclass(frozen=True)
class VerifyResult:
    ok: bool | None        # True / False, or None when it could not be determined
    evidence: str = ""
    kind: str = ""

    @property
    def known(self) -> bool:
        return self.ok is not None

    def __bool__(self) -> bool:      # only a definite pass is truthy
        return self.ok is True


def _redact(s: Any) -> str:
    s = " ".join(str(s).split())[:EVIDENCE_MAX]
    return "[redacted]" if builtin_secret_scan(s) else s


def _fp(text: str) -> str:
    return f"len={len(text)} sha={hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:16]}"


_NESTED_QUANT = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*[+*{]")
_ALT_QUANT = re.compile(r"\((?:[^()\\]|\\.)*\|(?:[^()\\]|\\.)*\)\s*[+*{]")      # (a|aa)+ style overlap


def safe_regex(pattern: Any) -> re.Pattern | None:
    """Compile a taught pattern, or None if it is too long, invalid, or has nested quantifiers (ReDoS)."""
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATTERN or _NESTED_QUANT.search(pattern) \
            or _ALT_QUANT.search(pattern):
        return None
    try:
        return re.compile(pattern, re.I)
    except re.error:
        return None


def _probe(host: Any, name: str, *args: Any) -> tuple[bool, Any]:
    """(available, value). Missing method or an exception = not available."""
    fn = getattr(host, name, None)
    if not callable(fn):
        return False, None
    try:
        return True, fn(*args)
    except Exception:  # noqa: BLE001
        return False, None


def _res(ok: bool | None, ev: str, kind: str, negate: bool = False) -> VerifyResult:
    if negate and ok is not None:
        ok = not ok
    return VerifyResult(ok, _redact(ev), kind)


def _stat_changed(before: dict, now: dict) -> bool:
    return (before.get("mtime"), before.get("size")) != (now.get("mtime"), now.get("size"))


def _norm_stat(v: Any) -> dict | None:
    if not v:
        return None
    if isinstance(v, dict):
        return {"mtime": v.get("mtime"), "size": v.get("size")}
    return {"mtime": None, "size": None}     # host only said "exists"


def check(expect: dict, host: Any, context: dict | None = None) -> VerifyResult:
    """Evaluate one expectation. Never raises; unknown/invalid -> ok=None."""
    context = context or {}
    try:
        return _check(expect, host, context)
    except Exception as e:  # noqa: BLE001
        return VerifyResult(None, _redact(f"verifier error: {type(e).__name__}"), str((expect or {}).get("kind", "")) if isinstance(expect, dict) else "")


def _check(expect: Any, host: Any, context: dict) -> VerifyResult:
    if not isinstance(expect, dict) or expect.get("kind") not in KINDS:
        return VerifyResult(None, "unknown expectation kind", "")
    kind, neg = expect["kind"], bool(expect.get("negate"))

    if kind in ("window_title_re", "url_re", "page_text"):
        if kind == "page_text" and "contains" in expect and "pattern" not in expect:
            needle = str(expect["contains"])
            if not needle:
                return VerifyResult(None, "empty needle", kind)
            ok_, text = _probe(host, "page_text")
            if not ok_ or text is None:
                return VerifyResult(None, "page text unavailable", kind)
            hit = needle.lower() in str(text)[:MAX_TEXT].lower()
            return _res(hit, f"page {'has' if hit else 'lacks'} text ({len(str(text))} chars)", kind, neg)
        rx = safe_regex(expect.get("pattern"))
        if rx is None:
            return VerifyResult(None, "bad or unsafe pattern", kind)
        if kind == "window_title_re":
            ok_, w = _probe(host, "focused_window")
            app, title = (list(w or ()) + ["", ""])[:2]
            if not ok_ or not str(title).strip():
                return VerifyResult(None, "no focused window", kind)
            hit = bool(rx.search(str(title)[:MAX_TEXT]))
            return _res(hit, f"title {'matches' if hit else 'does not match'}: {title}", kind, neg)
        if kind == "url_re":
            ok_, url = _probe(host, "web_url")
            if not ok_ or not url:
                return VerifyResult(None, "no page url", kind)
            hit = bool(rx.search(str(url)[:MAX_TEXT]))
            return _res(hit, f"url {'matches' if hit else 'does not match'}: {str(url).split('?')[0]}", kind, neg)
        ok_, text = _probe(host, "page_text")
        if not ok_ or text is None:
            return VerifyResult(None, "page text unavailable", kind)
        hit = bool(rx.search(str(text)[:MAX_TEXT]))
        return _res(hit, f"page text {'matches' if hit else 'does not match'} ({len(str(text))} chars)", kind, neg)

    if kind in ("file_exists", "file_changed"):
        path = str(expect.get("path") or "")
        if not path:
            return VerifyResult(None, "no path", kind)
        ok_, st = _probe(host, "file_stat", path)
        if not ok_:
            return VerifyResult(None, "file probe unavailable", kind)
        st = _norm_stat(st)
        if kind == "file_exists":
            return _res(st is not None, f"{path} {'exists' if st else 'missing'}", kind, neg)
        if "before" not in expect:
            return VerifyResult(None, "no baseline for file_changed", kind)
        before = _norm_stat(expect["before"])     # None = file was absent before
        if st is None:
            return _res(before is not None, f"{path} missing", kind, neg)   # deleted counts as changed
        if before is None:
            return _res(True, f"{path} newly created", kind, neg)
        if st["mtime"] is None and before["mtime"] is None:
            return VerifyResult(None, "no mtime from host", kind)
        ch = _stat_changed(before, st)
        return _res(ch, f"{path} {'changed' if ch else 'unchanged'}", kind, neg)

    if kind == "exit_code":
        code = context.get("exit_code")
        if code is None and isinstance(context.get("result"), dict):
            code = context["result"].get("exit_code")
        if code is None:
            ok_, code = _probe(host, "last_exit_code")
            if not ok_:
                code = None
        if code is None:
            return VerifyResult(None, "no exit code", kind)
        try:
            code = int(code)
        except (TypeError, ValueError):
            return VerifyResult(None, "exit code not a number", kind)
        want = expect.get("equals", 0)
        if isinstance(want, (list, tuple)):
            hit = code in [int(x) for x in want]
        else:
            hit = code == int(want)
        return _res(hit, f"exit code {code} (want {want})", kind, neg)

    if kind == "process_running":
        name = str(expect.get("name") or "")
        if not name:
            return VerifyResult(None, "no process name", kind)
        ok_, v = _probe(host, "process_running", name)
        if not ok_ or v is None:
            return VerifyResult(None, "process probe unavailable", kind)
        return _res(bool(v), f"{name} {'running' if v else 'not running'}", kind, neg)

    if kind == "element_present":
        sel = str(expect.get("selector") or "")
        if not sel:
            return VerifyResult(None, "no selector", kind)
        ok_, v = _probe(host, "element_present", sel)
        if not ok_ or v is None:
            return VerifyResult(None, "element probe unavailable", kind)
        return _res(bool(v), f"element {sel[:60]} {'present' if v else 'absent'}", kind, neg)

    # clipboard_changed
    ok_, text = _probe(host, "clipboard")
    if not ok_ or text is None:
        return VerifyResult(None, "clipboard unavailable", kind)
    before = expect.get("before")
    if before is None:
        return VerifyResult(None, "no baseline for clipboard_changed", kind)
    now = _fp(str(text))
    ch = now != before
    return _res(ch, f"clipboard {'changed' if ch else 'unchanged'} ({now.split(' ')[0]})", kind, neg)


def snapshot(expect: dict, host: Any) -> dict:
    """Copy of `expect` with the `before` baseline filled in (file_changed, clipboard_changed). Call before acting."""
    out = dict(expect)
    try:
        if expect.get("kind") == "file_changed":
            ok_, st = _probe(host, "file_stat", str(expect.get("path") or ""))
            if ok_:
                out["before"] = _norm_stat(st)      # None = file absent now; file_changed then means "appeared"
        elif expect.get("kind") == "clipboard_changed":
            ok_, t = _probe(host, "clipboard")
            if ok_ and t is not None:
                out["before"] = _fp(str(t))
    except Exception:  # noqa: BLE001
        pass
    return out


def step_expect(step: dict, host: Any, context: dict | None = None) -> VerifyResult:
    """Check step["expect"] (one dict or a list). All must pass; a definite failure wins; none = unknown."""
    ex = step.get("expect") if isinstance(step, dict) else None
    if not ex:
        return VerifyResult(None, "no expectation", "")
    ctx = dict(context or {})
    if isinstance(step.get("result"), dict):
        ctx.setdefault("result", step["result"])
    if "exit_code" in step:
        ctx.setdefault("exit_code", step["exit_code"])
    items = ex if isinstance(ex, (list, tuple)) else [ex]
    rs = [check(e, host, ctx) for e in items[:8]]
    bad = next((r for r in rs if r.ok is False), None)
    if bad is not None:
        return bad
    unk = next((r for r in rs if r.ok is None), None)
    if unk is not None:
        return unk
    return VerifyResult(True, "; ".join(r.evidence for r in rs)[:EVIDENCE_MAX], "+".join(r.kind for r in rs))


def _args(step: dict) -> dict:
    a = step.get("args")
    return a if isinstance(a, dict) else {k: v for k, v in step.items() if k not in ("do", "ok", "result")}


_OK_OUTCOMES = {"ok", "success", "succeeded", "done", "completed"}


def suggest_postcondition(episode: Any, maybe_episode: Any = None) -> dict | None:
    """Propose a checkable postcondition from a finished, successful, untainted episode; None when unsure.

    Call as (episode) or, the way induce does, as (steps, episode) so that slotted steps can be used. Looks at the
    last step that leaves a verifiable trace. Tainted episodes never get one: text from a page or screen must not
    decide what counts as success. Values that still hold a {slot} are skipped (they are not concrete)."""
    if maybe_episode is not None:
        raw_steps, episode = episode, maybe_episode
    else:
        raw_steps = getattr(episode, "steps", None) if episode is not None else None
    if episode is None or getattr(episode, "tainted", False) or (getattr(episode, "meta", None) or {}).get("taint") \
            or str(getattr(episode, "outcome", "")).lower() not in _OK_OUTCOMES:
        return None
    steps = [s for s in (raw_steps or []) if isinstance(s, dict)]
    if any(s.get("tainted") for s in steps):
        return None
    for s in reversed(steps):
        if s.get("ok") is False or s.get("tainted"):
            continue
        do, a = str(s.get("do", "")), _args(s)
        if any("{" in str(v) for v in a.values() if isinstance(v, str)):
            continue
        if do in ("open", "launch", "open_app", "focus"):
            tgt = str(a.get("target") or a.get("app") or a.get("name") or "").strip()
            if re.match(r"(?i)https?://", tgt):
                m = re.match(r"(?i)https?://([^/\s?#]+)", tgt)
                if m:
                    return {"kind": "url_re", "pattern": re.escape(m.group(1))}
            elif tgt and len(tgt) <= 60 and not builtin_secret_scan(tgt):
                return {"kind": "window_title_re", "pattern": re.escape(tgt)}
        elif do in ("save", "write", "download", "screenshot", "export"):
            p = str(a.get("path") or a.get("file") or a.get("to") or "")
            if p and not builtin_secret_scan(p):
                return {"kind": "file_exists", "path": p}
        elif do in ("run", "shell"):
            if "exit_code" in s or "exit_code" in a:
                return {"kind": "exit_code", "equals": 0}
        elif do in ("copy", "clipboard_set"):
            return {"kind": "clipboard_changed"}
    return None


def _as_result(v: Any) -> bool | None:
    if isinstance(v, VerifyResult):
        return v.ok
    if isinstance(v, dict):
        return v.get("ok") if isinstance(v.get("ok"), bool) else None
    return v if isinstance(v, bool) else None


def combine(verifiers: Iterable[Any] | None, signals: Iterable[Any] | None = None) -> str:
    """'success' | 'fail' | 'unknown'. A hard verifier result always beats weak signals.

    Any definite verifier failure -> fail. Else any definite pass -> success. Only with no hard verdict do
    weak signals (core Signal objects) vote: net positive strength >= WEAK_SUCCESS_AT, net negative
    <= -WEAK_FAIL_AT; anything in between is unknown."""
    hard = [_as_result(v) for v in (verifiers or [])]
    if any(h is False for h in hard):
        return "fail"
    if any(h is True for h in hard):
        return "success"
    net = 0.0
    for s in signals or []:
        k = str(getattr(s, "kind", s.get("kind") if isinstance(s, dict) else s))
        w = getattr(s, "strength", s.get("strength", 1.0) if isinstance(s, dict) else 1.0)
        try:
            w = max(0.0, min(float(w), 2.0))
        except (TypeError, ValueError):
            w = 1.0
        net += w if k in POSITIVE_SIGNALS else -w if k in NEGATIVE_SIGNALS else 0.0
    if net >= WEAK_SUCCESS_AT:
        return "success"
    if net <= -WEAK_FAIL_AT:
        return "fail"
    return "unknown"


def feedback(L: Any, ctx: Any, results: Iterable[VerifyResult], signals: Iterable[Any] | None = None) -> str:
    """Combine and report to core as verifier_ok / verifier_fail. Unknown reports nothing."""
    verdict = combine(list(results), signals)
    if verdict != "unknown":
        L.feedback(ctx, "verifier_ok" if verdict == "success" else "verifier_fail")
    return verdict


class Verify:
    """Service object registered as L.service("verify")."""
    KINDS = KINDS

    def __init__(self, learner: Any) -> None:
        self.L = learner

    def check(self, expect, host=None, context=None):
        return check(expect, host or self.L.host, context)

    def step_expect(self, step, host=None, context=None):
        return step_expect(step, host or self.L.host, context)

    def snapshot(self, expect, host=None):
        return snapshot(expect, host or self.L.host)

    suggest_postcondition = staticmethod(suggest_postcondition)
    combine = staticmethod(combine)

    def feedback(self, ctx, results, signals=None):
        return feedback(self.L, ctx, results, signals)


def register(L: Any) -> None:
    L.register_service("verify", Verify(L))
