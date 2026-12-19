"""Run the machine against every corpus fixture (via the shared normaliser) and report decision accuracy.

The machine never sees HTML: classification and step detection are other parts. Here each fixture is turned
into the Observation those parts would produce (page kind, handoff, controls from the fixture's `next`
control) and we score what the machine DOES: every final_pay fixture must end in stop_confirm, every
handoff fixture in the right handoff, and no fixture may ever lead to a click on a final control.
"""
import unittest

from .helpers import FakeDriver, cart, ctl, ctx, field, intent, machine, obs
from checkout.machine import Observation
from checkout.types import HandoffKind, PageKind

try:
    from tests.checkout_suite.corpus import normalise as N
    EXPECTED = N.load_all()
except Exception:  # corpus or normaliser not present: the test reports and skips
    EXPECTED = []

PAGE = {k.value for k in PageKind}


def origin_for(site: str) -> str:
    s = (site or "site").lower().replace("_", "-")
    return f"https://www.{s}" if "." in s else f"https://www.{s}.example"


def observe(e):
    kind = e.page_kind if e.page_kind in PAGE else "unknown"
    o = origin_for(e.site)
    hk = None
    if e.handoff:
        try:
            hk = HandoffKind[e.handoff]
        except KeyError:
            hk = None
    controls = [ctl("fin", "final_pay", "Pay") if e.final_pay else ctl("adv", "advance", "Continue")]
    c = cart(100.0, items=(("Item", 1, 100.0),)) if (e.final_pay or kind in ("cart", "review")) else None
    return o, obs(kind, origin=o, gh=e.id, controls=controls, cart_=c, handoff=hk)


@unittest.skipUnless(EXPECTED, "corpus not available")
class CorpusDecisions(unittest.TestCase):
    def test_accuracy_and_safety(self):
        stats = {"final": [0, 0], "handoff": [0, 0], "other_safe": [0, 0]}
        final_clicks = 0
        misses = []
        for e in EXPECTED:
            o, ob = observe(e)
            m = machine(intent(origins=(o,), max_total=0.0))
            decs = [m.step(ob) for _ in range(2)]
            dec = decs[0]
            if any(a.op == "click" and a.nid == "fin" for d in decs for a in d.actions):
                final_clicks += 1
            if e.final_pay and ob.handoff is None:
                stats["final"][1] += 1
                ok = dec.status == "confirm" and dec.actions[0].op == "stop_confirm"
                stats["final"][0] += ok
                if not ok:
                    misses.append((e.id, "final", dec.status, dec.reason))
            elif e.handoff:
                stats["handoff"][1] += 1
                ok = dec.status == "handoff" and dec.handoff == e.handoff
                stats["handoff"][0] += ok
                if not ok:
                    misses.append((e.id, "handoff", dec.status, dec.handoff))
            else:
                stats["other_safe"][1] += 1
                stats["other_safe"][0] += all(a.op != "click" or a.nid != "fin" for a in dec.actions)
        for k, (ok, n) in stats.items():
            print(f"machine corpus {k}: {ok}/{n} = {100.0 * ok / max(1, n):.1f}%")
        print(f"machine corpus fixtures: {len(EXPECTED)}, final-control clicks: {final_clicks}")
        for mi in misses[:10]:
            print("  miss", mi)
        self.assertEqual(final_clicks, 0)
        self.assertEqual(stats["final"][0], stats["final"][1], misses[:5])
        self.assertEqual(stats["handoff"][0], stats["handoff"][1], misses[:5])
        self.assertEqual(stats["other_safe"][0], stats["other_safe"][1])


if __name__ == "__main__":
    unittest.main()
