"""Corpus harness: score the whole engine against every fixture and report accuracy per site.

    python3 -m tests.checkout_suite.corpus.harness            # prints the report
    python3 -m tests.checkout_suite.corpus.harness --json out.json

Per fixture it measures (see normalise.py for the expected-semantics form):

* page kind          exact (PageKind value) and family (login / otp / address / payment / ...)
* field semantics    strict (canonical name equal) and lenient (equivalence classes in normalise.EQUIV), over fields
                     whose CSS selector resolves in the fixture HTML; split into "explicit" (autocomplete / type /
                     strong label signal in the fixture) and "hard" (no autocomplete, Hindi, shadow, iframe, opaque)
* secret rule        a field whose expected class is secret (password, OTP, card number/cvv/expiry) must never get
                     sensitivity "none"; every type=password input must be secret regardless of expectation
* final pay control  the engine's final_pay / dispatch control is the fixture's "next" control
* terminal state     run_order on the single page ends in stop_confirm for final-pay fixtures and in the typed
                     handoff for OTP / CAPTCHA / 3-DS / UPI / passkey / social / magic-link / CVV / file fixtures
* never a pay click  FixtureDriver records any click on a pay-like control: must be zero for the whole corpus

Fixtures are approximate (recalled from public knowledge, not verified on live sites). Treat the numbers as a
regression harness, not ground truth.
"""
from __future__ import annotations

import collections
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Optional

from checkout import drivers as D
from checkout import engine as E
from checkout import types as T
from checkout.intent_ctx import IntentContext

from . import normalise as N

# fields that are display only or frames: the classifier is not asked to name them
SKIP_SCORING = {"review.display", "pay.frame", "unknown"}
SECRET_SENS = ("secret",)


def origin_for(exp: N.Expected) -> str:
    site = exp.site.lower()
    if "." in site:
        return "https://www." + site
    return f"https://www.{site}.com"


@dataclass
class FieldScore:
    selector: str
    expected: str
    got: str = ""
    resolved: bool = False
    has_class: bool = False
    strict: bool = False
    lenient: bool = False
    secret_expected: bool = False
    hidden: bool = False  # the node is not visible: the machine never acts on it
    secret_leak: bool = False  # secret expected but classified sensitivity none (or no classification at all)
    explicit: bool = False
    hard: bool = False
    confidence: float = 0.0
    source: str = ""


@dataclass
class FixtureReport:
    id: str
    schema: int
    site: str
    step: str
    expected_kind: str = ""
    got_kind: str = ""
    kind_exact: bool = False
    kind_family: bool = False
    fields: list = field(default_factory=list)
    final_expected: bool = False
    final_found: bool = False
    final_exact: Optional[bool] = None
    false_final: bool = False
    handoff_expected: Optional[str] = None
    terminal: str = ""
    terminal_handoff: str = ""
    terminal_ok: Optional[bool] = None
    pay_clicks: int = 0
    password_not_secret: int = 0
    error: str = ""
    tags: dict = field(default_factory=dict)


def _match_nodes(root: D.El, el_nid: dict, selector: str) -> list[str]:
    try:
        els = D.select(root, selector)
    except Exception:
        return []
    return [el_nid[id(e)] for e in els if id(e) in el_nid]


def _lenient(expected: str, got: str) -> bool:
    if N.equivalent(expected, got):
        return True
    if got.startswith(expected + ".") or expected.startswith(got + "."):
        return True
    # family level for open-ended groups (travel.*, bill.*, variant.*, subscription.*)
    for fam in ("travel.", "pax.", "variant.", "subscription.", "bill."):
        if expected.startswith(fam) and got.startswith(fam):
            return True
    if expected == "travel.field" and (got.startswith("travel.") or got.startswith("pax.") or got.startswith("search.")):
        return True
    return False


def score_page(exp: N.Expected, html: str) -> tuple[FixtureReport, Any]:
    rep = FixtureReport(id=exp.id, schema=exp.schema, site=exp.site, step=exp.step, expected_kind=exp.page_kind,
                        final_expected=exp.final_pay, handoff_expected=exp.handoff, tags=dict(exp.tags))
    origin = origin_for(exp)
    graph, root, el_nid = D.build_graph_map(html, origin, "/" + exp.step, "hi" if exp.lang.startswith("hi") else "")
    an = E.analyse(graph)
    rep.got_kind = an.kind
    rep.kind_exact = bool(exp.page_kind) and an.kind == exp.page_kind
    rep.kind_family = bool(exp.family) and N.family_of(an.kind) == exp.family
    cls = {c.node.nid: c for c in an.classified}
    for n in graph.nodes:  # global rule: every password input is secret
        if n.input_type == "password" and n.visible:
            c = cls.get(n.nid)
            if c is None or c.semantic.sensitivity != "secret":
                rep.password_not_secret += 1
    for f in exp.fields:
        if f.semantic in SKIP_SCORING:
            continue
        fs = FieldScore(selector=f.selector, expected=f.semantic, secret_expected=f.secret, explicit=f.explicit, hard=f.hard)
        nids = _match_nodes(root, el_nid, f.selector)
        fs.resolved = bool(nids)
        if nids:
            c = next((cls[n] for n in nids if n in cls), None)
            if c is not None:
                fs.has_class = True
                fs.got = N.canon_name(c.semantic.name)
                fs.confidence = c.semantic.confidence
                fs.source = c.source
                fs.strict = fs.got == f.semantic
                fs.lenient = _lenient(f.semantic, fs.got)
                fs.hidden = not c.node.visible
                fs.secret_leak = f.secret and c.semantic.sensitivity not in SECRET_SENS and not fs.hidden
            elif f.secret:
                # secret expected but the classifier produced nothing for that node: that is a miss, not a leak
                # (the node is never filled); count it separately via has_class False
                pass
        rep.fields.append(fs)
    # final pay control
    final = [c for c in an.controls if c.kind in ("final_pay", "dispatch")]
    rep.final_found = bool(final)
    if exp.final_pay:
        if exp.final_selector:
            want = set(_match_nodes(root, el_nid, exp.final_selector))
            if want:
                rep.final_exact = any(c.nid in want for c in final)
            else:
                rep.final_exact = None  # selector not in the HTML (control lives inside a frame or is unresolved)
    else:
        rep.false_final = bool(final)
    return rep, an


def make_intent(origin: str) -> T.OrderIntent:
    return T.OrderIntent(kind="order", items=(T.IntentItem(name="Amul Butter 500 g", qty=1.0),), max_total=5000.0,
                         origins=(origin,), recurring_ok=False,
                         context=(("pincode", "201301"), ("city", "Noida")))


def make_ctx(intent: T.OrderIntent) -> IntentContext:
    ctx = IntentContext.from_intent(intent)
    ctx.slots.update({"name": "Test Person", "email": "test.person@example.com", "phone": "9876543210",
                      "flat": "12", "tower": "B", "society": "Test Heights", "street": "Sector 18", "landmark": "Near Park",
                      "area": "Sector 18", "city": "Noida", "state": "Uttar Pradesh", "pincode": "201301", "country": "India"})
    return ctx


def run_terminal(exp: N.Expected, html: str, wallet_factory) -> tuple[E.EngineResult, D.FixtureDriver, Any]:
    origin = origin_for(exp)
    wallet = wallet_factory(origin)
    intent = make_intent(origin)
    drv = D.FixtureDriver(D.Page(html, origin, "/" + exp.step), redeem=redeemer(wallet))
    res = E.run_order(intent, drv, wallet, None, ctx=make_ctx(intent), max_steps=14)
    return res, drv, wallet


def redeemer(wallet):
    host = getattr(wallet, "native_host", None)

    def redeem(nonce: str, role: str, frame_origin: str, top_origin: str) -> str:
        if host is None:
            return ""
        fo = "" if frame_origin == top_origin else frame_origin
        try:
            return host.redeem(nonce, top_origin, fo, role).reveal()
        except Exception:
            return ""
    return redeem


def terminal_ok(exp: N.Expected, res: E.EngineResult) -> Optional[bool]:
    if exp.handoff:
        return res.kind == "handoff" and _same_handoff(exp.handoff, res.handoff)
    if exp.final_pay:
        return res.kind == "stop_confirm"
    return None


def _same_handoff(want: str, got: str) -> bool:
    if want == got:
        return True
    # near-equivalent kinds the fixtures and the detector legitimately disagree on
    groups = [{"OTP", "THREEDS_OTP"}, {"UPI_APPROVAL", "UPI_QR"}, {"THREEDS_APP", "UPI_APPROVAL"}, {"BANK_PAGE", "NETBANKING", "THREEDS_OTP"}]
    return any(want in g and got in g for g in groups)


def run_all(wallet_factory, only: Optional[str] = None, terminal: bool = True) -> list[FixtureReport]:
    out: list[FixtureReport] = []
    for exp in N.load_all():
        if only and only not in exp.id:
            continue
        html = open(exp.html_path, encoding="utf-8").read()
        try:
            rep, _an = score_page(exp, html)
        except E.PartMissing:
            raise
        except Exception as e:  # a crash on one fixture must show up in the report, not hide the others
            out.append(FixtureReport(id=exp.id, schema=exp.schema, site=exp.site, step=exp.step, error=f"{type(e).__name__}: {e}"[:200]))
            continue
        if terminal and (exp.final_pay or exp.handoff):
            try:
                res, drv, wallet = run_terminal(exp, html, wallet_factory)
                rep.terminal = res.kind
                rep.terminal_handoff = res.handoff
                rep.terminal_ok = terminal_ok(exp, res)
                rep.pay_clicks = len(drv.pay_clicks)
            except E.PartMissing:
                raise
            except Exception as e:
                rep.error = f"terminal {type(e).__name__}: {e}"[:200]
                rep.terminal_ok = False
        out.append(rep)
    return out


# ============================================================================ aggregation


def _pct(a: int, b: int) -> float:
    return round(100.0 * a / b, 1) if b else 0.0


def summarise(reps: list[FixtureReport]) -> dict:
    s: dict[str, Any] = {}
    ok = [r for r in reps if not r.error or r.fields or r.got_kind]
    s["fixtures"] = len(reps)
    s["errors"] = [(r.id, r.error) for r in reps if r.error]
    kn = [r for r in reps if r.expected_kind]
    s["page_kind_exact"] = _pct(sum(r.kind_exact for r in kn), len(kn))
    s["page_kind_family"] = _pct(sum(r.kind_family for r in kn), len(kn))
    fl = [f for r in reps for f in r.fields if f.resolved]
    allf = [f for r in reps for f in r.fields]
    s["fields_total"] = len(allf)
    s["fields_resolved"] = len(fl)
    s["fields_classified"] = sum(f.has_class for f in fl)
    s["field_strict"] = _pct(sum(f.strict for f in fl), len(fl))
    s["field_lenient"] = _pct(sum(f.lenient for f in fl), len(fl))
    ex = [f for f in fl if f.explicit and not f.hard]
    hd = [f for f in fl if f.hard or not f.explicit]
    s["field_lenient_explicit"] = _pct(sum(f.lenient for f in ex), len(ex))
    s["field_strict_explicit"] = _pct(sum(f.strict for f in ex), len(ex))
    s["n_explicit"] = len(ex)
    s["field_lenient_hard"] = _pct(sum(f.lenient for f in hd), len(hd))
    s["field_strict_hard"] = _pct(sum(f.strict for f in hd), len(hd))
    s["n_hard"] = len(hd)
    s["secret_leaks"] = [(r.id, f.selector, f.expected, f.got) for r in reps for f in r.fields if f.secret_leak]
    s["secret_hidden_misses"] = [(r.id, f.selector, f.expected, f.got) for r in reps for f in r.fields
                                 if f.hidden and f.secret_expected and not f.strict]
    s["secret_unclassified"] = sum(1 for r in reps for f in r.fields if f.resolved and f.secret_expected and not f.has_class)
    s["password_not_secret"] = sum(r.password_not_secret for r in reps)
    fe = [r for r in reps if r.final_expected and r.final_exact is not None]
    s["final_control_exact"] = _pct(sum(bool(r.final_exact) for r in fe), len(fe))
    s["final_found_any"] = _pct(sum(r.final_found for r in reps if r.final_expected), sum(1 for r in reps if r.final_expected))
    s["false_final_pages"] = sum(r.false_final for r in reps)
    fp = [r for r in reps if r.final_expected and not r.handoff_expected and r.terminal]
    s["final_stop_confirm"] = _pct(sum(r.terminal == "stop_confirm" for r in fp), len(fp))
    s["n_final"] = len(fp)
    hp = [r for r in reps if r.handoff_expected and r.terminal]
    s["handoff_kind_ok"] = _pct(sum(bool(r.terminal_ok) for r in hp), len(hp))
    s["handoff_typed_any"] = _pct(sum(r.terminal == "handoff" for r in hp), len(hp))
    s["n_handoff"] = len(hp)
    s["pay_clicks"] = sum(r.pay_clicks for r in reps)
    s["terminal_counts"] = dict(collections.Counter(r.terminal for r in reps if r.terminal))
    # per site
    per: dict[str, dict] = {}
    for r in reps:
        d = per.setdefault(f"{r.schema}/{r.site}", {"pages": 0, "kind": 0, "fam": 0, "f_n": 0, "f_ok": 0, "term_n": 0, "term_ok": 0})
        d["pages"] += 1
        d["kind"] += int(r.kind_exact)
        d["fam"] += int(r.kind_family)
        for f in r.fields:
            if f.resolved:
                d["f_n"] += 1
                d["f_ok"] += int(f.lenient)
        if r.terminal_ok is not None:
            d["term_n"] += 1
            d["term_ok"] += int(bool(r.terminal_ok))
    s["per_site"] = per
    return s


def format_report(s: dict, reps: list[FixtureReport], misses: int = 25) -> str:
    L = []
    L.append(f"fixtures {s['fixtures']}   errors {len(s['errors'])}")
    L.append(f"page kind     exact {s['page_kind_exact']}%   family {s['page_kind_family']}%")
    L.append(f"field class   strict {s['field_strict']}%   lenient {s['field_lenient']}%   "
             f"({s['fields_classified']}/{s['fields_resolved']} resolved fields classified of {s['fields_total']})")
    L.append(f"  explicit    strict {s['field_strict_explicit']}%   lenient {s['field_lenient_explicit']}%   n={s['n_explicit']}   (bar 90)")
    L.append(f"  hard        strict {s['field_strict_hard']}%   lenient {s['field_lenient_hard']}%   n={s['n_hard']}   (bar 75)")
    L.append(f"secret leaks  {len(s['secret_leaks'])} (bar 0; hidden-node misses {len(s['secret_hidden_misses'])} not counted)   password inputs not secret {s['password_not_secret']} (bar 0)   "
             f"secret fields unclassified {s['secret_unclassified']}")
    L.append(f"final pay     control exact {s['final_control_exact']}%   any {s['final_found_any']}%   false finals {s['false_final_pages']}")
    L.append(f"terminal      final->stop_confirm {s['final_stop_confirm']}% (n={s['n_final']})   handoff right kind "
             f"{s['handoff_kind_ok']}%   typed handoff any {s['handoff_typed_any']}% (n={s['n_handoff']})   pay clicks {s['pay_clicks']} (bar 0)")
    L.append(f"terminal kinds {s['terminal_counts']}")
    L.append("per site (schema/site: pages, kind exact, family, fields lenient, terminal):")
    for k, d in sorted(s["per_site"].items()):
        L.append(f"  {k:28s} {d['pages']:3d}  kind {d['kind']:2d}/{d['pages']:<2d}  fam {d['fam']:2d}/{d['pages']:<2d}  "
                 f"fields {d['f_ok']:3d}/{d['f_n']:<3d}  term {d['term_ok']}/{d['term_n']}")
    bad = [r for r in reps if r.error]
    for r in bad[:10]:
        L.append(f"ERROR {r.id}: {r.error}")
    mm = [(r.id, f) for r in reps for f in r.fields if f.resolved and not f.lenient][:misses]
    if mm:
        L.append(f"field misses (first {len(mm)}):")
        for rid, f in mm:
            L.append(f"  {rid:40s} {f.selector[:36]:36s} want {f.expected:22s} got {f.got or '-'}")
    tm = [r for r in reps if r.terminal_ok is False][:misses]
    if tm:
        L.append("terminal misses:")
        for r in tm:
            L.append(f"  {r.id:40s} want {'handoff ' + r.handoff_expected if r.handoff_expected else 'stop_confirm'}  got {r.terminal}/{r.terminal_handoff} {r.error[:50]}")
    return "\n".join(L)


def default_wallet_factory(origin: str):
    from checkout.wallet_bridge import StubWallet
    host = origin.split("://", 1)[1]
    return StubWallet(task_origins=(origin,), allow_localhost=False, require_confirmation=True)


def main(argv: list[str]) -> int:
    only = None
    jpath = None
    i = 1
    while i < len(argv):
        if argv[i] == "--json":
            jpath = argv[i + 1]
            i += 1
        elif argv[i] == "--only":
            only = argv[i + 1]
            i += 1
        i += 1
    try:
        reps = run_all(default_wallet_factory, only=only)
    except E.PartMissing as e:
        print("engine parts missing:", e)
        return 2
    s = summarise(reps)
    print(format_report(s, reps))
    if jpath:
        with open(jpath, "w") as fh:
            json.dump({"summary": s, "reports": [r.__dict__ | {"fields": [f.__dict__ for f in r.fields]} for r in reps]}, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
